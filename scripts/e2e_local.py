"""End-to-end acceptance against a running Flask + worker.

Covers: create -> generate -> modify -> restore old version -> modify from that
old version -> download -> cross-visitor isolation.
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

import requests

BASE = "http://127.0.0.1:5000"
ROOT = Path(__file__).resolve().parent.parent
TIMEOUT = 600


def get_detail(sess: requests.Session, pid: str) -> dict:
    """GET project detail, tolerating a transient DB blip."""
    for _ in range(8):
        try:
            r = sess.get(f"{BASE}/api/projects/{pid}", timeout=20)
            if "application/json" in r.headers.get("content-type", ""):
                return r.json()
        except requests.RequestException:
            pass
        time.sleep(2)
    raise RuntimeError("project detail unavailable")


def wait_job(sess: requests.Session, pid: str) -> tuple[dict, dict]:
    t0 = time.time()
    last = None
    while time.time() - t0 < TIMEOUT:
        d = get_detail(sess, pid)
        j = d["jobs"][0] if d.get("jobs") else None
        if j:
            key = (j["id"], j["status"])
            if key != last:
                print(f"    job {j['id']} -> {j['status']}", flush=True)
                last = key
            if j["status"] in ("succeeded", "failed"):
                return d, j
        time.sleep(2)
    raise TimeoutError(f"job did not finish in {TIMEOUT}s")


def html_of(sess, pid, vid):
    r = sess.get(f"{BASE}/api/projects/{pid}/versions/{vid}", timeout=20)
    r.raise_for_status()
    return r.json()["version"]["html"]


def title_of(html):
    m = re.search(r"<title>(.*?)</title>", html, re.S)
    return (m.group(1).strip() if m else None)


def main() -> int:
    sess = requests.Session()
    sess.get(f"{BASE}/api/me", timeout=10)

    print("[1] 新建应用 + 首次生成")
    r = sess.post(f"{BASE}/api/projects", json={
        "title": "摩旅费用计算器",
        "prompt": "做一个适合手机使用的摩旅费用计算器：输入总里程（公里）、"
                  "百公里油耗（升）、油价（元/升）、过路费（元），"
                  "实时计算总油费、总费用和每公里成本。空输入或非法输入要有提示。",
    })
    assert r.status_code == 202, (r.status_code, r.text[:300])
    pid = r.json()["project"]["id"]
    job_id = r.json()["job_id"]
    print(f"    project={pid} job={job_id}")
    d, j = wait_job(sess, pid)
    assert j["status"] == "succeeded", j
    v1 = d["versions"][0]
    v1_html = html_of(sess, pid, v1["id"])
    print(f"    v{v1['version_no']} {v1['size_bytes']}B title={title_of(v1_html)}")
    assert d["project"]["current_version_no"] == v1["version_no"]

    print("[2] 修改：增加住宿费")
    r = sess.post(f"{BASE}/api/projects/{pid}/jobs", json={
        "prompt": "增加一个可选的「住宿费（元）」输入，计入总费用；"
                  "保留原有的里程、油耗、油价、过路费计算。"
    })
    assert r.status_code == 202, (r.status_code, r.text[:300])
    d, j = wait_job(sess, pid)
    assert j["status"] == "succeeded", j
    v2 = d["versions"][0]
    v2_html = html_of(sess, pid, v2["id"])
    assert v2["version_no"] == 2, v2
    assert "住宿" in v2_html, "修改后的版本里没有出现「住宿」"
    print(f"    v2 {v2['size_bytes']}B current={d['project']['current_version_no']}")

    print("[3] 回滚到 v1")
    r = sess.post(f"{BASE}/api/projects/{pid}/versions/{v1['id']}/restore", timeout=15)
    assert r.status_code == 200, r.text[:300]
    d = get_detail(sess, pid)
    assert d["project"]["current_version_id"] == v1["id"]
    print(f"    current -> v{d['project']['current_version_no']}")

    print("[4] 基于 v1 继续修改（应挂载 v1 基线，不带入 v2 的住宿费）")
    r = sess.post(f"{BASE}/api/projects/{pid}/jobs", json={
        "prompt": "把页面主标题改成「摩旅费用计算器 · 回滚验证」，其余功能和界面保持不变。",
        "base_version_id": v1["id"],
    })
    assert r.status_code == 202, (r.status_code, r.text[:300])
    d, j = wait_job(sess, pid)
    assert j["status"] == "succeeded", j
    v3 = d["versions"][0]
    v3_html = html_of(sess, pid, v3["id"])
    t3 = title_of(v3_html)
    h3 = re.search(r"<h1[^>]*>(.*?)</h1>", v3_html, re.S)
    h3 = re.sub(r"<[^>]+>", "", h3.group(1)).strip() if h3 else None
    print(f"    v3 {v3['size_bytes']}B title={t3} h1={h3}")
    assert v3["version_no"] == 3
    assert "回滚验证" in v3_html, "v3 里没有「回滚验证」"
    assert "住宿" not in v3_html, "v3 仍然带着 v2 的住宿费，基线挂载可能失效"
    assert d["project"]["current_version_no"] == 3

    print("[5] 下载 v3")
    r = sess.get(f"{BASE}/api/projects/{pid}/versions/{v3['id']}/download", timeout=20)
    assert r.status_code == 200
    assert "attachment" in r.headers.get("Content-Disposition", "")
    out = ROOT / "downloads" / "e2e-v3.html"
    out.write_bytes(r.content)
    assert r.text == v3_html
    print(f"    saved {out} ({len(r.content)} B)")

    print("[6] 另一个访客不能读写这个项目")
    other = requests.Session()
    other.get(f"{BASE}/api/me", timeout=10)
    assert other.get(f"{BASE}/api/projects/{pid}", timeout=15).status_code == 404
    assert other.get(
        f"{BASE}/api/projects/{pid}/versions/{v1['id']}/raw", timeout=15
    ).status_code == 404
    print("    404 as expected")

    evidence = {
        "project": pid,
        "versions": [v["version_no"] for v in d["versions"]],
        "v1_bytes": v1["size_bytes"],
        "v2_bytes": v2["size_bytes"],
        "v3_bytes": v3["size_bytes"],
        "v3_title": t3,
        "v2_has_lodging": True,
        "v3_has_lodging": False,
        "download": str(out),
        "isolation": "pass",
    }
    (ROOT / "logs" / "e2e-local.json").write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("RESULT: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
