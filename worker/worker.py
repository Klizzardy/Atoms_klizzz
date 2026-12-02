"""Generation worker: claims queued jobs from MySQL, drives one Bailian turn,
downloads the artifact and stores a new version.

Run:  python worker/worker.py          (loop, single concurrency)
      python worker/worker.py --once   (process at most one job, then exit)
"""

from __future__ import annotations

import logging
import secrets
import signal
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

from requests import RequestException

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import bailian_client as bc  # noqa: E402
from config import Config  # noqa: E402
from app.db import connect, cursor, ensure_invite_schema, ensure_job_activity_schema, ensure_job_control_schema, transaction  # noqa: E402
from app.job_activity import JobActivity, LiveActivity, safe_text, scrub_existing_text  # noqa: E402
from app.job_control import cancel_locked_job  # noqa: E402

bc.load_env()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger("worker")

_stop = False


def _handle_signal(signum, frame):
    global _stop
    _stop = True
    log.info("收到退出信号，当前任务结束后退出")


def claim_job() -> dict | None:
    token = secrets.token_hex(16)
    with transaction() as conn:
        cur = conn.cursor()
        cur.execute(
            """UPDATE generation_jobs
               SET status='running', started_at=NOW(), worker_token=%s
               WHERE status='queued' ORDER BY id LIMIT 1""",
            (token,),
        )
        if cur.rowcount == 0:
            return None
        cur.execute(
            "SELECT * FROM generation_jobs WHERE worker_token=%s AND status='running'",
            (token,),
        )
        return cur.fetchone()


def load_project(project_id: int) -> dict:
    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM projects WHERE id=%s", (project_id,))
            return cur.fetchone()
    finally:
        conn.close()


def load_version(vid: int) -> dict | None:
    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM project_versions WHERE id=%s", (vid,))
            return cur.fetchone()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# session planning
# ---------------------------------------------------------------------------
def plan_session(client: bc.Client, job: dict, project: dict,
                 base: dict | None) -> tuple[str, str | None, bool]:
    """Return (session_id, baseline_mount_path, created_new)."""
    reusable = (
        job["kind"] == "modify"
        and base is not None
        and project["session_id"]
        and project["current_version_id"] == job["base_version_id"]
    )
    if reusable:
        try:
            s = client.get_session(project["session_id"])
            stop = (s.get("stop_reason") or {}).get("type")
            if s.get("status") == "idle" and stop in (None, "end_turn", "retries_exhausted"):
                log.info("复用会话 %s", project["session_id"])
                return project["session_id"], None, False
            log.info("会话 %s 状态 %s/%s，改为新建", project["session_id"],
                     s.get("status"), stop)
        except bc.BailianError as exc:
            log.warning("读取旧会话失败（%s），改为新建", exc)

    resources = []
    mount_path = None
    if base is not None:
        tmp = Path(tempfile.gettempdir()) / f"atoms-baseline-{job['id']}.html"
        tmp.write_text(base["html"], encoding="utf-8")
        try:
            up = client.upload_file(tmp, filename="index.html")
            file_id = up["id"]
            log.info("上传基线 %s (version %s, %s bytes)", file_id,
                     base["version_no"], base["size_bytes"])
            client.wait_file_available(file_id)
        finally:
            tmp.unlink(missing_ok=True)
        resources.append({
            "type": "file",
            "file_id": file_id,
            "mount_path": "/uploads/baseline/index.html",
        })
        mount_path = "/mnt/session/uploads/baseline/index.html"

    title = f"{project['title']} · job {job['id']}"
    s = client.create_session(title=title, resources=resources)
    log.info("新建会话 %s", s["id"])
    return s["id"], mount_path, True


def build_prompt(job: dict, baseline_mount: str | None) -> str:
    prompt = job["prompt"].strip()
    common = ("完成后必须调用 mark_artifacts 标记 "
              "/mnt/session/outputs/index.html，最后用一两句话说明本次完成了什么。")
    if job["kind"] == "generate":
        return (
            "请按下面的需求生成一个可直接在浏览器运行的网页应用：\n\n"
            f"{prompt}\n\n"
            "要求：完整实现到 /mnt/session/outputs/index.html。"
            "文件名必须就是 index.html，即使生成的是游戏也要用它，"
            "不要写成 tank.html 或其他名字。"
            "HTML/CSS/JS 全部放在这一个文件里；界面用中文，适配桌面和手机；"
            "功能真实可交互，对空输入和非法输入给出清楚提示。"
            "如果页面较长，先用 write 写入一个最小可运行骨架，再用 edit 分 2–3 次补全，"
            "避免单次工具调用输出过长被 max_tokens 截断。\n"
            f"{common}"
        )
    if baseline_mount:
        return (
            f"当前版本源码在 {baseline_mount}。请先读取它作为基线，"
            "把完整内容写入 /mnt/session/outputs/index.html（已存在则覆盖），"
            "然后在这个基线上完成下面的修改：\n\n"
            f"{prompt}\n\n"
            "保留没有要求改动的功能、数据字段和界面行为。\n"
            f"{common}"
        )
    return (
        "请继续修改当前网页应用 /mnt/session/outputs/index.html，"
        "先读取现有源码再改：\n\n"
        f"{prompt}\n\n"
        "保留没有要求改动的功能、数据字段和界面行为。\n"
        f"{common}"
    )


# ---------------------------------------------------------------------------
# artifact selection
# ---------------------------------------------------------------------------
def pick_artifact(client: bc.Client, sid: str, since_epoch: float) -> dict | None:
    artifacts = client.find_artifacts(sid, since_epoch)
    index_arts = [a for a in artifacts if str(a.get("path", "")).endswith("index.html")]
    if index_arts:
        return index_arts[-1]
    if artifacts:
        return artifacts[-1]

    # fallback: any new .html created during this turn; prefer index.html.
    # Agents sometimes name a game tank.html and forget mark_artifacts;
    # the stored version only needs the bytes, so the filename can vary.
    try:
        files = client.list_files(sid)
    except bc.BailianError:
        return None
    candidates = []
    for f in files:
        name = (f.get("filename") or "").lower()
        if not name.endswith(".html"):
            continue
        ts = bc._parse_ts(f.get("created_at"))
        if ts is not None and ts >= since_epoch - 5:
            candidates.append(f)
    if not candidates:
        return None
    candidates.sort(key=lambda x: (
        0 if (x.get("filename") or "").lower() == "index.html" else 1,
        -(bc._parse_ts(x.get("created_at")) or 0),
    ))
    f = candidates[0]
    return {"path": f.get("filename"), "file_id": f.get("id"),
            "description": "已生成新版本"}


def validate_html(data: bytes) -> str:
    if not data:
        raise ValueError("生成结果为空，请重试")
    if len(data) > Config.MAX_HTML_BYTES:
        raise ValueError("生成结果过大，请把需求拆小")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("生成结果编码异常，请重试") from exc
    low = text[:4000].lower()
    if "<html" not in low and "<!doctype" not in low:
        raise ValueError("这次没有生成可用的网页，请重试或把需求拆小")
    return text


# ---------------------------------------------------------------------------
# job lifecycle
# ---------------------------------------------------------------------------
def stop_requested(job_id: int) -> bool:
    with cursor() as cur:
        cur.execute("SELECT stop_requested_at FROM generation_jobs WHERE id=%s", (job_id,))
        row = cur.fetchone()
    return bool(row and row["stop_requested_at"])


def tag_replacement(cur, project_id: int, source_job: dict) -> None:
    """Copy the current tier/IP from the stopped job onto its replacement."""
    cur.execute(
        "SELECT id FROM generation_jobs WHERE project_id=%s ORDER BY id DESC LIMIT 1",
        (project_id,),
    )
    row = cur.fetchone()
    if not row:
        return
    cur.execute(
        """UPDATE generation_jobs SET invite_code_id=%s, client_ip=%s
           WHERE id=%s AND invite_code_id IS NULL""",
        (source_job.get("invite_code_id"), source_job.get("client_ip"), row["id"]),
    )


def cancel_if_requested(job: dict) -> bool:
    with transaction() as conn:
        cur = conn.cursor()
        cur.execute("SELECT * FROM projects WHERE id=%s FOR UPDATE", (job["project_id"],))
        project = cur.fetchone()
        if not project:
            return False
        cur.execute("SELECT * FROM generation_jobs WHERE id=%s FOR UPDATE", (job["id"],))
        latest = cur.fetchone()
        if not latest or latest["status"] != "running" or not latest["stop_requested_at"]:
            return False
        cancel_locked_job(cur, latest, project)
        if latest.get("replacement_prompt") is not None:
            tag_replacement(cur, project["id"], latest)
        return True


def wait_for_job(client, sid, job_id, started_at, activity, timeout=None):
    start_epoch = bc._parse_ts(started_at)
    deadline = time.monotonic() + (timeout or Config.JOB_TIMEOUT_SECONDS)
    stopping_since = None
    interrupt_sent = False
    observed_running = False
    next_activity = 0.0
    while time.monotonic() < deadline:
        if stop_requested(job_id) and stopping_since is None:
            stopping_since = time.monotonic()
            deadline = stopping_since + 35
            activity.phase("stopping", "正在停止当前任务")
        try:
            snapshot = client.get_session(sid, timeout=6)
            status = snapshot.get("status")
            reason = (snapshot.get("stop_reason") or {}).get("type")
            updated = bc._parse_ts(snapshot.get("updated_at"))
            observed_running |= status == "running"
            fresh = observed_running or (updated is not None and start_epoch is not None and updated >= start_epoch)
            terminal = status == "terminated" or (status == "idle" and fresh and bool(reason))
            awaiting_approval = terminal and status == "idle" and reason == "requires_action"
            if stopping_since is not None and not interrupt_sent and (status == "running" or awaiting_approval):
                client.interrupt(sid)
                interrupt_sent = True
            elif terminal and (stopping_since is None or not awaiting_approval):
                activity.collect(client, sid, started_at)
                return snapshot
            if time.monotonic() >= next_activity:
                activity.collect(client, sid, started_at)
                next_activity = time.monotonic() + 4
        except (bc.BailianError, RequestException) as exc:
            log.warning("读取或中断百炼任务暂时失败: %s", type(exc).__name__)
        time.sleep(1)
    if stopping_since is not None:
        raise TimeoutError("未能确认任务已停止，替换需求未发送。")
    raise TimeoutError("本次生成超过等待时限。")


def process_job(job: dict) -> None:
    client = bc.Client()
    project = load_project(job["project_id"])
    if project is None:
        fail_job(job["id"], "项目已被删除")
        return

    base = load_version(job["base_version_id"]) if job["base_version_id"] else None
    if cancel_if_requested(job):
        return
    if job["base_version_id"] and base is None:
        fail_job(job["id"], "基线版本不存在")
        return

    log.info("处理任务 %s kind=%s project=%s tier=%s", job["public_id"], job["kind"],
             project["public_id"], "invited" if job.get("invite_code_id") else "anonymous")
    job_timeout = (Config.JOB_TIMEOUT_SECONDS if job.get("invite_code_id")
                   else Config.ANON_JOB_TIMEOUT_SECONDS)
    sid = None
    cloud_finished = True
    activity = JobActivity(job["id"], log)
    try:
        activity.phase("prepare", "正在准备生成环境")
        sid, baseline_mount, created_new = plan_session(client, job, project, base)
        set_job_session(job["id"], sid)
        if base:
            activity.phase("baseline", f"已准备 v{base['version_no']} 作为基线")

        with LiveActivity(job["id"], log).subscribe(bc.Client, sid):
            if cancel_if_requested(job):
                return
            cloud_finished = False
            resp = client.send_message(sid, build_prompt(job, baseline_mount))
            start_iso = resp["data"][0]["created_at"]
            since = bc._parse_ts(start_iso)
            set_job_round_start(job["id"], start_iso)
            log.info("消息已入队 session=%s round_start=%s", sid, start_iso)
            activity.phase("submitted", "已提交需求，正在生成")
            final = wait_for_job(client, sid, job["id"], start_iso, activity,
                                 timeout=job_timeout)
            reason = (final.get("stop_reason") or {}).get("type")
            if reason == "requires_action" and stop_requested(job["id"]):
                final = wait_for_job(client, sid, job["id"], start_iso, activity,
                                     timeout=job_timeout)
                reason = (final.get("stop_reason") or {}).get("type")
            cloud_finished = reason != "requires_action"
        if cloud_finished and cancel_if_requested(job):
            return
        status = final.get("status")
        stop = (final.get("stop_reason") or {}).get("type")
        log.info("本轮结束 status=%s stop=%s", status, stop)
        if status != "idle" or stop != "end_turn":
            fail_job(job["id"], {
                "requires_action": "生成服务需要额外确认，本轮未完成，请稍后重试",
                "retries_exhausted": "本次生成多次重试失败，请稍后重试",
                "terminated": "本次生成已终止，请重新提交",
            }.get(stop or "", "本次生成没有正常完成，请重新提交"))
            return

        artifact = pick_artifact(client, sid, since)
        if not artifact:
            fail_job(job["id"], "这次没有生成可用的页面，请重试，或把需求拆小。")
            return

        activity.phase("download", "正在整理生成结果")
        data = client.download_bytes(artifact["file_id"])
        activity.phase("validate", "正在检查生成结果")
        html = validate_html(data)
        summary = safe_text((artifact.get("description") or "").strip())
        if not summary:
            summary = safe_text(client.assistant_text(sid, since))
        log.info("产物 %s %s bytes", artifact["file_id"], len(data))

        if finish_success(job, project, sid, html, artifact, summary):
            log.info("任务 %s 成功", job["public_id"])
    except TimeoutError as exc:
        log.error("任务 %s 超时: %s", job["public_id"], exc)
        fail_job(job["id"], str(exc))
    except Exception:  # noqa: BLE001 - worker must not die on one job
        log.exception("任务 %s 失败", job["public_id"])
        if not cloud_finished or not cancel_if_requested(job):
            fail_job(job["id"], "生成服务暂时不可用，请稍后重试。")


def finish_success(job: dict, project: dict, sid: str, html: str,
                   artifact: dict, summary: str) -> bool:
    with transaction() as conn:
        cur = conn.cursor()
        cur.execute("SELECT * FROM projects WHERE id=%s FOR UPDATE",
                    (project["id"],))
        p = cur.fetchone()
        if p is None:
            raise RuntimeError("项目在生成期间被删除")
        cur.execute("SELECT * FROM generation_jobs WHERE id=%s FOR UPDATE", (job["id"],))
        latest = cur.fetchone()
        if not latest or latest["status"] != "running":
            return False
        if latest["stop_requested_at"]:
            cancel_locked_job(cur, latest, p)
            if latest.get("replacement_prompt") is not None:
                tag_replacement(cur, p["id"], latest)
            return False
        cur.execute(
            """SELECT COALESCE(MAX(version_no), 0) + 1 AS next_no
               FROM project_versions WHERE project_id=%s""",
            (p["id"],),
        )
        version_no = cur.fetchone()["next_no"]
        size = len(html.encode("utf-8"))
        cur.execute(
            """INSERT INTO project_versions
                 (project_id, version_no, html, size_bytes, summary, job_id,
                  artifact_file_id)
               VALUES (%s,%s,%s,%s,%s,%s,%s)""",
            (p["id"], version_no, html, size, summary[:1000], job["id"],
             artifact.get("file_id")),
        )
        vid = cur.lastrowid

        switch = p["current_version_id"] == job["expected_current_version_id"]
        note = None
        if switch:
            cur.execute(
                """UPDATE projects SET current_version_id=%s, session_id=%s
                   WHERE id=%s""",
                (vid, sid, p["id"]),
            )
        else:
            # 云端会话里已经是这个未设为当前版的新内容，和项目当前版不一致，
            # 下次任务必须重新挂载，不能复用。
            note = "生成期间当前版本被切换，新版本已保存但未自动设为当前版"
            cur.execute("UPDATE projects SET session_id=NULL WHERE id=%s",
                        (p["id"],))
        cur.execute(
            """UPDATE generation_jobs
               SET status='succeeded', finished_at=NOW(), result_version_id=%s,
                   session_id_used=%s, note=%s
               WHERE id=%s""",
            (vid, sid, note, job["id"]),
        )
        return True


def fail_job(job_id: int, message: str) -> None:
    with transaction() as conn:
        cur = conn.cursor()
        cur.execute("SELECT project_id FROM generation_jobs WHERE id=%s", (job_id,))
        row = cur.fetchone()
        if not row:
            return
        cur.execute("SELECT id FROM projects WHERE id=%s FOR UPDATE", (row["project_id"],))
        cur.execute(
            """UPDATE generation_jobs
               SET status='failed', finished_at=NOW(), error=%s
               WHERE id=%s AND status='running'""",
            (message[:4000], job_id),
        )
        if cur.rowcount:
            # 本轮可能已经改过云端文件但没入库；丢掉会话，
            # 下一次任务从数据库里的当前版本重新挂载，避免基于未入库的改动继续。
            cur.execute("UPDATE projects SET session_id=NULL WHERE id=%s",
                        (row["project_id"],))


def set_job_session(job_id: int, sid: str) -> None:
    with transaction() as conn:
        cur = conn.cursor()
        cur.execute("UPDATE generation_jobs SET session_id_used=%s WHERE id=%s",
                    (sid, job_id))


def set_job_round_start(job_id: int, iso: str) -> None:
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone()
        dt = dt.replace(tzinfo=None)
    except ValueError:
        dt = datetime.utcnow()
    with transaction() as conn:
        cur = conn.cursor()
        cur.execute("UPDATE generation_jobs SET round_started_at=%s WHERE id=%s",
                    (dt, job_id))


def reap_stale() -> None:
    with transaction() as conn:
        cur = conn.cursor()
        # worker 重启时这些任务的云端轮次可能已经改过文件，一并丢掉会话。
        cur.execute(
            """UPDATE projects p
               JOIN generation_jobs j ON j.project_id=p.id
               SET p.session_id=NULL
               WHERE j.status='running'"""
        )
        cur.execute(
            """UPDATE generation_jobs
               SET status='failed', finished_at=NOW(),
                   error='服务重启时该任务仍在执行，状态未知；未自动重发，请重新提交'
               WHERE status='running'"""
        )
        if cur.rowcount:
            log.warning("启动清理了 %s 个残留 running 任务", cur.rowcount)
        cur.execute("DELETE FROM generation_job_live")


def main() -> None:
    once = "--once" in sys.argv
    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    ensure_job_activity_schema()
    ensure_job_control_schema()
    ensure_invite_schema()
    reap_stale()
    try:
        scrub_existing_text()
    except Exception as exc:  # noqa: BLE001 - 清理失败不能阻止 worker 启动
        log.warning("历史文本脱敏失败: %s", exc)
    log.info("worker 启动，单并发，轮询间隔 2s%s", "（--once）" if once else "")
    while not _stop:
        try:
            job = claim_job()
        except Exception as exc:  # noqa: BLE001 - DB blip must not kill the worker
            log.error("领取任务失败，5 秒后重试: %s", exc)
            time.sleep(5)
            continue
        if job is None:
            if once:
                log.info("队列为空，退出")
                return
            time.sleep(2)
            continue
        process_job(job)
        if once:
            return
    log.info("worker 退出")


if __name__ == "__main__":
    main()
