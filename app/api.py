"""JSON API for the Atoms workbench."""

from __future__ import annotations

import ipaddress
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from difflib import unified_diff
from itertools import islice
from pathlib import Path
from urllib.parse import quote

from flask import Blueprint, Response, current_app, g, jsonify, request, session
from pymysql.err import ProgrammingError

from .db import cursor, transaction
from .intent import chat_reply, classify_prompt
from .invite import code_is_valid, hash_code
from .job_control import cancel_locked_job, enqueue as _enqueue

bp = Blueprint("api", __name__, url_prefix="/api")

COOKIE_NAME = "wb_uid"
MAX_PROMPT = 8000
DIFF_MAX_BYTES = 512 * 1024
DIFF_MAX_LINES = 1800
DIFF_DISPLAY_LINES = 300
PREVIEW_DIAGNOSTICS = (Path(__file__).with_name("static") / "preview-diagnostics.js").read_text(encoding="utf-8")
PREVIEW_PREFIX = re.compile(
    r"\A\ufeff?(?:\s|<!--[\s\S]*?-->)*"
    r"(?:<!doctype\b[^>]*>(?:\s|<!--[\s\S]*?-->)*)?"
    r"""(?:<html\b(?:[^"'<>]|"[^"]*"|'[^']*')*>(?:\s|<!--[\s\S]*?-->)*)?"""
    r"""(?:<head\b(?:[^"'<>]|"[^"]*"|'[^']*')*>)?""",
    re.IGNORECASE,
)

# 兑换接口的内存限速；gunicorn 当前是单进程多线程，进程重启后清零。
_redeem_attempts: dict[str, deque] = defaultdict(deque)
_redeem_lock = threading.Lock()


# ---------------------------------------------------------------------------
# anonymous identity: one httpOnly cookie per browser
# ---------------------------------------------------------------------------
def ensure_owner() -> str:
    token = request.cookies.get(COOKIE_NAME)
    if token and re.fullmatch(r"[a-f0-9]{64}", token):
        g.new_owner = False
        return token
    token = secrets.token_hex(32)
    g.new_owner = True
    return token


@bp.before_request
def _identity():
    g.owner = ensure_owner()


@bp.after_request
def _set_cookie(resp: Response) -> Response:
    if getattr(g, "new_owner", False):
        resp.set_cookie(
            COOKIE_NAME, g.owner, max_age=2 * 365 * 24 * 3600,
            httponly=True, samesite="Lax", path="/",
            secure=bool(current_app.config.get("COOKIE_SECURE", False)),
        )
    return resp


def json_error(message: str, status: int = 400, **extra):
    payload = {"error": message}
    payload.update(extra)
    return jsonify(payload), status


def new_public_id() -> str:
    return secrets.token_hex(13)


def _iso(v):
    return v.isoformat(sep=" ", timespec="seconds") if v else None


# ---------------------------------------------------------------------------
# ownership helpers
# ---------------------------------------------------------------------------
def _owned_project(cur, public_id: str, *, lock: bool = False):
    cur.execute(
        "SELECT * FROM projects WHERE public_id=%s AND owner_token=%s"
        + (" FOR UPDATE" if lock else ""),
        (public_id, g.owner),
    )
    return cur.fetchone()


def _project_versions(cur, project_id: int):
    cur.execute(
        """SELECT v.id, v.version_no, v.size_bytes, v.summary, v.created_at,
                  v.user_note, v.is_favorite, v.source_project_title, v.source_version_no,
                  j.public_id AS job_public_id, j.base_version_id
           FROM project_versions v
           LEFT JOIN generation_jobs j ON j.id=v.job_id AND j.project_id=v.project_id
           WHERE v.project_id=%s ORDER BY v.version_no DESC""",
        (project_id,),
    )
    return cur.fetchall()


def _project_jobs(cur, project_id: int, limit: int = 30):
    cur.execute(
        """SELECT id, public_id, kind, prompt, base_version_id, status, error,
                  note, result_version_id, created_at, finished_at, stop_requested_at,
                  (replacement_prompt IS NOT NULL) AS has_replacement
           FROM generation_jobs WHERE project_id=%s ORDER BY id DESC LIMIT %s""",
        (project_id, limit),
    )
    rows = cur.fetchall()
    for r in rows:
        r["prompt"] = (r["prompt"] or "")[:400]
        r["created_at"] = _iso(r["created_at"])
        r["finished_at"] = _iso(r["finished_at"])
        r["stop_requested_at"] = _iso(r["stop_requested_at"])
    return rows


def _project_summary(cur, p: dict) -> dict:
    cur.execute(
        """SELECT (SELECT COUNT(*) FROM project_versions WHERE project_id=p.id) AS version_count,
                  (SELECT version_no FROM project_versions v WHERE v.id=p.current_version_id) AS current_version_no,
                  (SELECT status FROM generation_jobs j WHERE j.project_id=p.id ORDER BY j.id DESC LIMIT 1) AS last_job_status
           FROM projects p WHERE p.id=%s""",
        (p["id"],),
    )
    s = cur.fetchone() or {}
    return {
        "id": p["public_id"],
        "title": p["title"],
        "current_version_id": p["current_version_id"],
        "current_version_no": s.get("current_version_no"),
        "version_count": s.get("version_count") or 0,
        "last_job_status": s.get("last_job_status"),
        "created_at": _iso(p["created_at"]),
        "updated_at": _iso(p["updated_at"]),
    }


def _active_job(cur, project_id: int):
    cur.execute(
        """SELECT id FROM generation_jobs
           WHERE project_id=%s AND status IN ('queued','running') LIMIT 1""",
        (project_id,),
    )
    return cur.fetchone()


def _client_ip() -> str:
    return (request.remote_addr or "").strip()[:45]


def _is_loopback(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip).is_loopback
    except ValueError:
        return False


def _current_invite(cur):
    """Return the invite row for this browser session, or None if anonymous."""
    raw = session.get("invite_code_id")
    if raw is None:
        return None
    try:
        code_id = int(raw)
    except (TypeError, ValueError):
        session.pop("invite_code_id", None)
        return None
    cur.execute(
        """SELECT id, label, daily_limit FROM invite_codes
           WHERE id=%s AND revoked_at IS NULL""",
        (code_id,),
    )
    row = cur.fetchone()
    if row is None:
        session.pop("invite_code_id", None)
    return row


def _count(cur, sql: str, params: tuple = ()) -> int:
    cur.execute(sql, params)
    return int((cur.fetchone() or {}).get("n") or 0)


def _limit_problem(cur, invite):
    """Return (message, need_invite) when this request must be rejected."""
    # 全站保险丝：所有身份共享，持码也不能突破。
    fuse = int(current_app.config.get("GLOBAL_DAILY_LIMIT", 0) or 0)
    if fuse:
        used = _count(
            cur,
            "SELECT COUNT(*) AS n FROM generation_jobs WHERE created_at >= CURDATE()",
        )
        if used >= fuse:
            return "今天的全站生成额度已用完，请明天再试", False

    if invite is not None:
        limit = int(invite.get("daily_limit") or 0)
        if limit:
            # 锁住这一行，避免并发请求一起穿过每日上限。
            cur.execute(
                "SELECT daily_limit FROM invite_codes WHERE id=%s FOR UPDATE",
                (invite["id"],),
            )
            if not cur.fetchone():
                return "邀请码已停用，请重新输入", True
            used = _count(
                cur,
                """SELECT COUNT(*) AS n FROM generation_jobs
                   WHERE invite_code_id=%s AND created_at >= CURDATE()""",
                (invite["id"],),
            )
            if used >= limit:
                return "该邀请码今日额度已用完", False
        return None

    if not current_app.config.get("ANON_ENABLED", True):
        return "匿名体验已关闭，请输入邀请码", True

    hourly = int(current_app.config.get("ANON_HOURLY_LIMIT", 0) or 0)
    if hourly:
        used = _count(
            cur,
            """SELECT COUNT(*) AS n FROM generation_jobs j
               JOIN projects p ON p.id=j.project_id
               WHERE p.owner_token=%s AND j.invite_code_id IS NULL
                 AND j.created_at >= NOW() - INTERVAL 1 HOUR""",
            (g.owner,),
        )
        if used >= hourly:
            return f"匿名体验每小时最多 {hourly} 次，请稍后再试或输入邀请码", True

    daily = int(current_app.config.get("ANON_OWNER_DAILY_LIMIT", 0) or 0)
    if daily:
        used = _count(
            cur,
            """SELECT COUNT(*) AS n FROM generation_jobs j
               JOIN projects p ON p.id=j.project_id
               WHERE p.owner_token=%s AND j.invite_code_id IS NULL
                 AND j.created_at >= CURDATE()""",
            (g.owner,),
        )
        if used >= daily:
            return f"匿名体验每天最多 {daily} 次，输入邀请码可继续使用", True

    ip = _client_ip()
    ip_limit = int(current_app.config.get("ANON_IP_DAILY_LIMIT", 0) or 0)
    if ip and ip_limit and not _is_loopback(ip):
        used = _count(
            cur,
            """SELECT COUNT(*) AS n FROM generation_jobs
               WHERE client_ip=%s AND invite_code_id IS NULL
                 AND created_at >= CURDATE()""",
            (ip,),
        )
        if used >= ip_limit:
            return "这个网络今天的匿名体验次数已用完，输入邀请码可继续使用", True

    pool = int(current_app.config.get("ANON_GLOBAL_DAILY_LIMIT", 0) or 0)
    if pool:
        used = _count(
            cur,
            """SELECT COUNT(*) AS n FROM generation_jobs
               WHERE invite_code_id IS NULL AND created_at >= CURDATE()""",
        )
        if used >= pool:
            return "今天的匿名体验额度已用完，输入邀请码可继续使用", True
    return None


def _prompt_too_long(prompt: str, invite) -> str | None:
    if invite is not None:
        return None
    limit = int(current_app.config.get("ANON_MAX_PROMPT", 0) or 0)
    if limit and len(prompt) > limit:
        return f"匿名体验的需求最多 {limit} 字，输入邀请码可放宽到 {MAX_PROMPT} 字"
    return None


def _record_job_access(cur, public_id: str, invite, ip: str) -> None:
    cur.execute(
        "UPDATE generation_jobs SET invite_code_id=%s, client_ip=%s WHERE public_id=%s",
        (invite["id"] if invite else None, ip, public_id),
    )


def _redeem_limited(ip: str) -> bool:
    now = time.time()
    minute_limit = int(current_app.config.get("INVITE_REDEEM_PER_MINUTE", 0) or 0)
    hour_limit = int(current_app.config.get("INVITE_REDEEM_PER_HOUR", 0) or 0)
    key = ip or "unknown"
    with _redeem_lock:
        attempts = _redeem_attempts[key]
        while attempts and now - attempts[0] > 3600:
            attempts.popleft()
        if hour_limit and len(attempts) >= hour_limit:
            return True
        if minute_limit and sum(1 for t in attempts if now - t <= 60) >= minute_limit:
            return True
        attempts.append(now)
        if len(_redeem_attempts) > 5000:
            for other_key in list(_redeem_attempts):
                q = _redeem_attempts[other_key]
                while q and now - q[0] > 3600:
                    q.popleft()
                if not q:
                    del _redeem_attempts[other_key]
    return False


# ---------------------------------------------------------------------------
# endpoints
# ---------------------------------------------------------------------------
@bp.get("/me")
def me():
    anon_enabled = bool(current_app.config.get("ANON_ENABLED", True))
    with cursor() as cur:
        invite = _current_invite(cur)
        remaining = None
        if invite is None:
            if not anon_enabled:
                remaining = 0
            else:
                limit = int(current_app.config.get("ANON_OWNER_DAILY_LIMIT", 0) or 0)
                if limit:
                    used = _count(
                        cur,
                        """SELECT COUNT(*) AS n FROM generation_jobs j
                           JOIN projects p ON p.id=j.project_id
                           WHERE p.owner_token=%s AND j.invite_code_id IS NULL
                             AND j.created_at >= CURDATE()""",
                        (g.owner,),
                    )
                    remaining = max(0, limit - used)
    return jsonify({
        "ok": True,
        "tier": "invited" if invite else "anonymous",
        "label": invite["label"] if invite else None,
        "anon_enabled": anon_enabled,
        "anon_remaining": remaining,
    })


@bp.post("/invite")
def redeem_invite():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return json_error("请求格式无效")
    code = str(data.get("code") or "").strip()
    if not code_is_valid(code):
        return json_error("邀请码无效或已停用", 401)
    ip = _client_ip()
    if _redeem_limited(ip):
        return json_error("尝试次数过多，请稍后再试", 429)
    with transaction() as conn:
        cur = conn.cursor()
        cur.execute(
            """SELECT id, label, daily_limit FROM invite_codes
               WHERE code_hash=%s AND revoked_at IS NULL""",
            (hash_code(code),),
        )
        row = cur.fetchone()
        if row is None:
            return json_error("邀请码无效或已停用", 401)
        cur.execute("UPDATE invite_codes SET last_used_at=NOW() WHERE id=%s", (row["id"],))
    session.clear()
    session.permanent = True
    session["invite_code_id"] = row["id"]
    return jsonify({"ok": True, "tier": "invited", "label": row["label"]})


@bp.delete("/invite")
def leave_invite():
    session.pop("invite_code_id", None)
    return jsonify({"ok": True, "tier": "anonymous"})


@bp.get("/projects")
def list_projects():
    with cursor() as cur:
        cur.execute(
            """SELECT * FROM projects WHERE owner_token=%s
               ORDER BY updated_at DESC LIMIT 100""",
            (g.owner,),
        )
        rows = cur.fetchall()
        return jsonify({"projects": [_project_summary(cur, p) for p in rows]})


@bp.post("/projects")
def create_project():
    data = request.get_json(silent=True) or {}
    prompt = (data.get("prompt") or "").strip()
    title = (data.get("title") or "").strip()
    if not prompt:
        return json_error("请先描述想生成的应用")
    if len(prompt) > MAX_PROMPT:
        return json_error("需求描述过长（上限 8000 字）")
    intent = classify_prompt(prompt)
    if intent != "generate":
        return jsonify({"chat": True, "reply": chat_reply(intent, in_project=False)})
    if not title:
        title = prompt[:24] + ("…" if len(prompt) > 24 else "")

    with transaction() as conn:
        cur = conn.cursor()
        invite = _current_invite(cur)
        too_long = _prompt_too_long(prompt, invite)
        if too_long:
            return json_error(too_long, 400, need_invite=True)
        problem = _limit_problem(cur, invite)
        if problem:
            message, need_invite = problem
            return json_error(message, 429, need_invite=need_invite)
        ip = _client_ip()
        pid = new_public_id()
        cur.execute(
            """INSERT INTO projects (public_id, owner_token, title, invite_code_id)
               VALUES (%s,%s,%s,%s)""",
            (pid, g.owner, title[:200], invite["id"] if invite else None),
        )
        project_id = cur.lastrowid
        jid = _enqueue(cur, project_id, "generate", prompt, None, None)
        _record_job_access(cur, jid, invite, ip)
        cur.execute("SELECT * FROM projects WHERE id=%s", (project_id,))
        project = cur.fetchone()
        summary = _project_summary(cur, project)
    return jsonify({"project": summary, "job_id": jid}), 202


@bp.get("/projects/<pid>")
def get_project(pid: str):
    with cursor() as cur:
        p = _owned_project(cur, pid)
        if not p:
            return json_error("项目不存在", 404)
        summary = _project_summary(cur, p)
        versions = []
        for v in _project_versions(cur, p["id"]):
            versions.append({
                "id": v["id"],
                "version_no": v["version_no"],
                "size_bytes": v["size_bytes"],
                "summary": v["summary"],
                "created_at": _iso(v["created_at"]),
                "is_current": v["id"] == p["current_version_id"],
                "job_public_id": v["job_public_id"],
                "base_version_id": v["base_version_id"],
                "user_note": v["user_note"],
                "is_favorite": bool(v["is_favorite"]),
                "source_project_title": v["source_project_title"],
                "source_version_no": v["source_version_no"],
            })
        jobs = _project_jobs(cur, p["id"])
        return jsonify({"project": summary, "versions": versions, "jobs": jobs})


@bp.post("/projects/<pid>/jobs")
def create_job(pid: str):
    data = request.get_json(silent=True) or {}
    prompt = (data.get("prompt") or "").strip()
    if not prompt:
        return json_error("请先写下要修改什么")
    if len(prompt) > MAX_PROMPT:
        return json_error("修改要求过长（上限 8000 字）")
    intent = classify_prompt(prompt)
    if intent != "generate":
        return jsonify({"chat": True, "reply": chat_reply(intent, in_project=True)})

    with transaction() as conn:
        cur = conn.cursor()
        p = _owned_project(cur, pid, lock=True)
        if not p:
            return json_error("项目不存在", 404)
        if _active_job(cur, p["id"]):
            return json_error("上一个生成任务还没结束，请等它完成", 409)
        invite = _current_invite(cur)
        too_long = _prompt_too_long(prompt, invite)
        if too_long:
            return json_error(too_long, 400, need_invite=True)
        base = data.get("base_version_id")
        if base is not None:
            try:
                base = int(base)
            except (TypeError, ValueError):
                return json_error("base_version_id 不合法")
            cur.execute(
                "SELECT id FROM project_versions WHERE id=%s AND project_id=%s",
                (base, p["id"]),
            )
            if not cur.fetchone():
                return json_error("基线版本不存在", 404)
        else:
            base = p["current_version_id"]
        problem = _limit_problem(cur, invite)
        if problem:
            message, need_invite = problem
            return json_error(message, 429, need_invite=need_invite)
        ip = _client_ip()
        kind = "generate" if base is None else "modify"
        jid = _enqueue(cur, p["id"], kind, prompt, base,
                       p["current_version_id"])
        _record_job_access(cur, jid, invite, ip)
    return jsonify({"job_id": jid}), 202


@bp.get("/jobs/<jid>")
def get_job(jid: str):
    with cursor() as cur:
        cur.execute(
            """SELECT j.* FROM generation_jobs j
               JOIN projects p ON p.id=j.project_id
               WHERE j.public_id=%s AND p.owner_token=%s""",
            (jid, g.owner),
        )
        j = cur.fetchone()
        if not j:
            return json_error("任务不存在", 404)
        return jsonify({"job": {
            "id": j["public_id"],
            "kind": j["kind"],
            "prompt": j["prompt"],
            "base_version_id": j["base_version_id"],
            "status": j["status"],
            "error": j["error"],
            "note": j["note"],
            "result_version_id": j["result_version_id"],
            "created_at": _iso(j["created_at"]),
            "finished_at": _iso(j["finished_at"]),
            "stop_requested_at": _iso(j["stop_requested_at"]),
            "replacement_prompt": j["replacement_prompt"],
            "replacement_base_version_id": j["replacement_base_version_id"],
        }})


@bp.post("/jobs/<jid>/stop")
def stop_job(jid: str):
    data = request.get_json(silent=True)
    if data is None:
        if request.content_length:
            return json_error("请求格式无效")
        data = {}
    if not isinstance(data, dict):
        return json_error("请求格式无效")
    prompt = data.get("prompt")
    if prompt is not None:
        if not isinstance(prompt, str) or not (1 <= len(prompt.strip()) <= MAX_PROMPT):
            return json_error("请输入 1 到 8000 字的新需求")
        prompt = prompt.strip()
        if classify_prompt(prompt) != "generate":
            return json_error("替换需求请描述要改什么", 400)
    with transaction() as conn:
        cur = conn.cursor()
        cur.execute(
            """SELECT p.public_id FROM projects p JOIN generation_jobs j ON j.project_id=p.id
               WHERE j.public_id=%s AND p.owner_token=%s""", (jid, g.owner),
        )
        owner = cur.fetchone()
        project = _owned_project(cur, owner["public_id"], lock=True) if owner else None
        if not project:
            return json_error("任务不存在", 404)
        cur.execute("SELECT * FROM generation_jobs WHERE public_id=%s AND project_id=%s FOR UPDATE",
                    (jid, project["id"]))
        job = cur.fetchone()
        if not job:
            return json_error("任务不存在", 404)
        if job["status"] == "cancelled" and prompt is None:
            return jsonify({"status": "cancelled"})
        if job["status"] not in ("queued", "running"):
            return json_error("任务已经结束，新的需求请直接提交", 409)
        if job["stop_requested_at"]:
            if prompt is not None:
                return json_error("已有停止请求，当前需求可在任务停止后提交", 409)
            return jsonify({"status": "stopping"}), 202
        base = job["base_version_id"] if prompt is not None else None
        if prompt is not None and data.get("base_version_id") is not None:
            base = data["base_version_id"]
            if type(base) is not int or not 0 < base <= 2**64 - 1:
                return json_error("基线版本无效")
            cur.execute("SELECT id FROM project_versions WHERE id=%s AND project_id=%s",
                        (base, project["id"]))
            if not cur.fetchone():
                return json_error("基线版本不存在", 404)
        invite = None
        ip = ""
        if prompt is not None:
            invite = _current_invite(cur)
            too_long = _prompt_too_long(prompt, invite)
            if too_long:
                return json_error(too_long, 400, need_invite=True)
            problem = _limit_problem(cur, invite)
            if problem:
                message, need_invite = problem
                return json_error(message, 429, need_invite=need_invite)
            ip = _client_ip()
        # 替换任务由 worker 在旧任务停下后入队；这里把“本轮提交时的 tier”
        # 写到旧任务上，worker 会把它复制给替换任务。
        new_invite_id = job["invite_code_id"]
        new_ip = job["client_ip"]
        if prompt is not None:
            new_invite_id = invite["id"] if invite else None
            new_ip = ip
        cur.execute(
            """UPDATE generation_jobs SET stop_requested_at=NOW(), replacement_prompt=%s,
               replacement_base_version_id=%s, invite_code_id=%s, client_ip=%s
               WHERE id=%s""",
            (prompt, base, new_invite_id, new_ip, job["id"]),
        )
        if job["status"] == "queued":
            job.update(replacement_prompt=prompt, replacement_base_version_id=base)
            replacement = cancel_locked_job(cur, job, project)
            if replacement:
                # 替换任务由 API 直接入队，补上这一轮的 tier 和 IP。
                _record_job_access(cur, replacement, invite, ip)
            return jsonify({"status": "cancelled", "replacement_job_id": replacement})
    return jsonify({"status": "stopping"}), 202


@bp.get("/jobs/<jid>/events")
def get_job_events(jid: str):
    after = request.args.get("after", default=0, type=int)
    if not 0 <= after <= 2**64 - 1:
        return json_error("活动游标无效")
    with cursor() as cur:
        cur.execute(
            """SELECT j.id, j.status FROM generation_jobs j
               JOIN projects p ON p.id=j.project_id
               WHERE j.public_id=%s AND p.owner_token=%s""",
            (jid, g.owner),
        )
        job = cur.fetchone()
        if not job:
            return json_error("任务不存在", 404)
        try:
            cur.execute(
                """SELECT id, event_key, kind, body, created_at FROM generation_job_events
                   WHERE job_id=%s AND id>%s ORDER BY id LIMIT 51""",
                (job["id"], after),
            )
            rows = cur.fetchall()
            live = []
            if job["status"] == "running":
                cur.execute(
                    """SELECT event_key, kind, body, created_at FROM generation_job_live
                       WHERE job_id=%s ORDER BY created_at, event_key""", (job["id"],),
                )
                live = cur.fetchall()
        except ProgrammingError as exc:
            if exc.args[0] != 1146:
                raise
            return json_error("生成过程暂不可用", 503)
    events = [
        {"id": str(row["id"]), "key": row["event_key"], "kind": row["kind"], "text": row["body"],
         "created_at": _iso(row["created_at"])}
        for row in rows[:50]
    ]
    response = jsonify({
        "events": events, "has_more": len(rows) > 50,
        "live": [{"key": row["event_key"], "kind": row["kind"], "text": row["body"],
                  "created_at": _iso(row["created_at"])} for row in live],
    })
    response.headers["Cache-Control"] = "no-store"
    return response


def _owned_version(cur, p, vid: int):
    cur.execute(
        "SELECT * FROM project_versions WHERE id=%s AND project_id=%s",
        (vid, p["id"]),
    )
    return cur.fetchone()


@bp.get("/projects/<pid>/versions/<int:vid>")
def get_version(pid: str, vid: int):
    with cursor() as cur:
        p = _owned_project(cur, pid)
        if not p:
            return json_error("项目不存在", 404)
        v = _owned_version(cur, p, vid)
        if not v:
            return json_error("版本不存在", 404)
        return jsonify({"version": {
            "id": v["id"],
            "version_no": v["version_no"],
            "html": v["html"],
            "size_bytes": v["size_bytes"],
            "summary": v["summary"],
            "created_at": _iso(v["created_at"]),
        }})


@bp.patch("/projects/<pid>/versions/<int:vid>")
def update_version_metadata(pid: str, vid: int):
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not data or data.keys() - {"user_note", "is_favorite"}:
        return json_error("请选择要修改的版本备注或收藏")
    changes, values = [], []
    if "user_note" in data:
        note = data["user_note"]
        if not isinstance(note, str) or len(note) > 1000:
            return json_error("版本备注最多 1000 字")
        changes.append("user_note=%s")
        values.append(note.strip() or None)
    if "is_favorite" in data:
        favorite = data["is_favorite"]
        if not isinstance(favorite, bool):
            return json_error("收藏状态必须为布尔值")
        changes.append("is_favorite=%s")
        values.append(favorite)
    with transaction() as conn:
        cur = conn.cursor()
        project = _owned_project(cur, pid, lock=True)
        if not project:
            return json_error("项目不存在", 404)
        scope = (vid, project["id"])
        cur.execute("UPDATE project_versions SET " + ", ".join(changes)
                    + " WHERE id=%s AND project_id=%s", (*values, *scope))
        cur.execute("SELECT user_note, is_favorite FROM project_versions WHERE id=%s AND project_id=%s", scope)
        version = cur.fetchone()
        if not version:
            return json_error("版本不存在", 404)
    return jsonify({"user_note": version["user_note"], "is_favorite": bool(version["is_favorite"])})


@bp.post("/projects/<pid>/versions/<int:vid>/copy")
def copy_version(pid: str, vid: int):
    data = request.get_json(silent=True)
    title = data.get("title") if isinstance(data, dict) else None
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 200:
        return json_error("请输入 1 到 200 字的应用名称")
    with transaction() as conn:
        cur = conn.cursor()
        source = _owned_project(cur, pid, lock=True)
        if not source:
            return json_error("项目不存在", 404)
        cur.execute("SELECT version_no FROM project_versions WHERE id=%s AND project_id=%s",
                    (vid, source["id"]))
        version = cur.fetchone()
        if not version:
            return json_error("版本不存在", 404)
        invite = _current_invite(cur)
        cur.execute(
            """INSERT INTO projects (public_id, owner_token, title, invite_code_id)
               VALUES (%s,%s,%s,%s)""",
            (new_public_id(), g.owner, title.strip(), invite["id"] if invite else None),
        )
        project_id = cur.lastrowid
        cur.execute(
            """INSERT INTO project_versions
                 (project_id, version_no, html, size_bytes, source_project_title, source_version_no)
               SELECT %s, 1, html, size_bytes, %s, version_no
               FROM project_versions WHERE id=%s AND project_id=%s""",
            (project_id, source["title"], vid, source["id"]),
        )
        new_version_id = cur.lastrowid
        cur.execute("UPDATE projects SET current_version_id=%s WHERE id=%s", (new_version_id, project_id))
        cur.execute("SELECT * FROM projects WHERE id=%s", (project_id,))
        summary = _project_summary(cur, cur.fetchone())
    return jsonify({"project": summary}), 201


def instrument_preview(html: str, channel: str) -> str:
    offset = PREVIEW_PREFIX.match(html).end()
    prefix = html[:offset]
    lines = re.split(r"\r\n?|\n", prefix)
    # The bridge adds lines before the saved document's scripts. Carry the offset
    # so reported inline-script locations still refer to the original HTML.
    script = "\n" + PREVIEW_DIAGNOSTICS.rstrip("\n") + "\n"
    end = "</script>"
    shift = len(lines[-1].encode("utf-16-le")) // 2 - len(end)
    bridge = (f'<script data-channel="{channel}" data-line="{len(lines)}" '
              f'data-lines-added="{script.count(chr(10))}" data-column-shift="{shift}">'
              f"{script}{end}")
    return prefix + bridge + html[offset:]


@bp.get("/projects/<pid>/versions/<int:vid>/raw")
def raw_version(pid: str, vid: int):
    channel = request.args.get("diagnostics")
    if channel is not None and not re.fullmatch(r"[0-9a-f]{32}", channel):
        return json_error("预览诊断标识无效")
    with cursor() as cur:
        p = _owned_project(cur, pid)
        if not p:
            return json_error("项目不存在", 404)
        v = _owned_version(cur, p, vid)
        if not v:
            return json_error("版本不存在", 404)
        html = v["html"]
    resp = Response(instrument_preview(html, channel) if channel else html, mimetype="text/html")
    resp.headers["Content-Security-Policy"] = (
        "sandbox allow-scripts allow-forms allow-modals allow-popups "
        "allow-downloads; default-src 'self' data: blob: https: http:; "
        "script-src 'self' 'unsafe-inline' 'unsafe-eval' data: blob: https: http:; "
        "style-src 'self' 'unsafe-inline' https: http:; "
        "img-src * data: blob:; font-src * data:; connect-src *"
    )
    resp.headers["X-Content-Type-Options"] = "nosniff"
    if channel:
        resp.headers["Content-Security-Policy"] += "; frame-ancestors 'self'"
        resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.get("/projects/<pid>/versions/<int:vid>/diff")
def diff_version(pid: str, vid: int):
    base = request.args.get("base", type=int)
    if base is None or not 0 < base <= 2**64 - 1 or base == vid:
        return json_error("请选择两个不同的版本")
    with cursor() as cur:
        p = _owned_project(cur, pid)
        if not p:
            return json_error("项目不存在", 404)
        cur.execute(
            """SELECT id, version_no, CASE WHEN size_bytes <= %s THEN html END AS html
               FROM project_versions WHERE project_id=%s AND id IN (%s, %s)""",
            (DIFF_MAX_BYTES, p["id"], base, vid),
        )
        versions = {v["id"]: v for v in cur.fetchall()}
    if len(versions) != 2:
        return json_error("版本不存在", 404)
    before, after = versions[base], versions[vid]
    if before["html"] is None or after["html"] is None:
        return json_error("版本超过 512 KB，请下载两版 HTML 后比较。", 413)
    old, new = before["html"].splitlines(keepends=True), after["html"].splitlines(keepends=True)
    if max(len(old), len(new)) > DIFF_MAX_LINES:
        return json_error("版本源码超过 1800 行，请下载两版 HTML 后比较。", 413)
    lines = list(islice(unified_diff(
        old, new, f"v{before['version_no']}", f"v{after['version_no']}", lineterm="",
    ), DIFF_DISPLAY_LINES + 1))
    clipped = len(lines) > DIFF_DISPLAY_LINES or any(len(line) > 1600 for line in lines)
    return jsonify({
        "lines": [line[:1600].removesuffix("\n").removesuffix("\r") for line in lines[:DIFF_DISPLAY_LINES]],
        "truncated": clipped,
    })


@bp.get("/projects/<pid>/versions/<int:vid>/download")
def download_version(pid: str, vid: int):
    with cursor() as cur:
        p = _owned_project(cur, pid)
        if not p:
            return json_error("项目不存在", 404)
        v = _owned_version(cur, p, vid)
        if not v:
            return json_error("版本不存在", 404)
        title = re.sub(r"[^\w一-鿿.-]+", "_", p["title"]) or "app"
        filename = f"{title}-v{v['version_no']}.html"
        html = v["html"]
    resp = Response(html, mimetype="text/html")
    resp.headers["Content-Disposition"] = (
        f"attachment; filename*=UTF-8''{quote(filename)}"
    )
    return resp


@bp.post("/projects/<pid>/versions/<int:vid>/restore")
def restore_version(pid: str, vid: int):
    with transaction() as conn:
        cur = conn.cursor()
        p = _owned_project(cur, pid)
        if not p:
            return json_error("项目不存在", 404)
        v = _owned_version(cur, p, vid)
        if not v:
            return json_error("版本不存在", 404)
        # 回滚后必须丢掉云端会话：会话里的 index.html 还是更新版本的内容，
        # 留着它会让下一次“继续修改”基于错版本。置空后 worker 会用本版本的
        # HTML 重新挂载一个新会话。
        cur.execute(
            "UPDATE projects SET current_version_id=%s, session_id=NULL WHERE id=%s",
            (v["id"], p["id"]),
        )
    return jsonify({"ok": True, "current_version_id": v["id"],
                    "version_no": v["version_no"]})


@bp.delete("/projects/<pid>")
def delete_project(pid: str):
    with transaction() as conn:
        cur = conn.cursor()
        p = _owned_project(cur, pid)
        if not p:
            return json_error("项目不存在", 404)
        cur.execute("DELETE FROM projects WHERE id=%s", (p["id"],))
    return jsonify({"ok": True})
