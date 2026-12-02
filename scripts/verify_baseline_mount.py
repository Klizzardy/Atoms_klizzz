"""Real round-trip: upload a baseline, create a session that mounts it, edit,
download and verify. This is the path used when restoring an older version."""

from __future__ import annotations

import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bailian_client as bc  # noqa: E402

NEW_TITLE = "摩旅费用计算器 · 挂载基线验证"
BASELINE = bc.PROJECT_ROOT / "downloads" / "index.api-roundtrip.html"
OUT = bc.PROJECT_ROOT / "downloads" / "index.mount-check.html"


def main() -> int:
    bc.load_env()
    client = bc.Client()
    html = BASELINE.read_text(encoding="utf-8")

    up = client.upload_file(BASELINE, filename="index.html")
    print("uploaded:", up["id"], "status:", up.get("status"))
    client.wait_file_available(up["id"])
    print("file available")

    session = client.create_session(
        title="baseline-mount-check",
        resources=[{"type": "file", "file_id": up["id"],
                    "mount_path": "/uploads/baseline/index.html"}],
    )
    sid = session["id"]
    print("session:", sid)
    print("resources:", session.get("resources"))

    prompt = (
        "当前版本源码在 /mnt/session/uploads/baseline/index.html。"
        "请先读取它作为基线，把完整内容写入 /mnt/session/outputs/index.html"
        "（已存在则覆盖），然后只把页面标题改成「" + NEW_TITLE + "」，"
        "其余计算逻辑和界面保持不变。完成后用 mark_artifacts 标记 "
        "/mnt/session/outputs/index.html。"
    )
    resp = client.send_message(sid, prompt)
    start = resp["data"][0]["created_at"]
    since = bc._parse_ts(start)
    print("sent at:", start)

    final = client.wait_until_idle(sid, timeout=600, started_at=since)
    print("final:", final.get("status"), (final.get("stop_reason") or {}).get("type"))
    if final.get("status") != "idle" or (final.get("stop_reason") or {}).get("type") != "end_turn":
        return 1

    arts = client.find_artifacts(sid, since)
    print("artifacts:", arts)
    if not arts:
        files = client.list_files(sid)
        print("files:", [(f["id"], f["filename"]) for f in files])
        return 1

    data = client.download_bytes(arts[-1]["file_id"])
    OUT.write_bytes(data)
    text = data.decode("utf-8")
    title = re.search(r"<title>(.*?)</title>", text)
    ok = title and title.group(1) == NEW_TITLE and "油费" in text
    print("saved:", OUT, len(data), "bytes")
    print("title:", title.group(1) if title else "NOT FOUND")
    print("kept existing content:", "油费" in text)
    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
