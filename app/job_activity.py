"""Store the user-facing projection of a generation job's activity."""

from __future__ import annotations

import re
from contextlib import contextmanager
from hashlib import sha256
from threading import Event, Thread
from time import monotonic

from config import Config
from scripts.bailian_client import _event_data, _parse_ts

from .db import cursor


TOOL_LABELS = {
    "edit": "整理页面",
    "write": "整理页面",
    "write_file": "整理页面",
    "read": "读取现有页面",
    "read_file": "读取现有页面",
    "bash": "检查生成结果",
    "mark_artifacts": "整理生成结果",
}
SECRET_ASSIGNMENT = re.compile(
    r"(?i)(\bbearer\s+|\b(?:api[_ -]?key|access[_ -]?token|password|secret[_ -]?key)"
    r"""\s*[:=]\s*["']?)[^\s"'<>]+"""
)
# 只用于用户可见文本的脱敏；服务端日志仍保留真实调用信息。
PROVIDER_TERMS = re.compile(
    r"(?i)(?:阿里云\s*百炼|百炼|bailian|agent[\s_-]?studio|dashscope|"
    r"deep\s*seek|model\s*studio|managed\s*agents)"
)
INTERNAL_TERMS = re.compile(
    r"(?i)(?:mark_artifacts|requires_action|retries_exhausted|end_turn|max_tokens"
    r"|tool_call(?:_output)?|mcp_call(?:_output)?"
    r"|/mnt/session/[^\s\"'）)]*|/sessions?/[^\s\"'）)]*"
    r"|\bsesn_[A-Za-z0-9]+\b|\bagent_[A-Za-z0-9]+\b|\benv_[A-Za-z0-9]+\b"
    r"|\bfile_[A-Za-z0-9]+\b|\b(?:GET|POST|DELETE|PUT|PATCH)\s+/[^\s\"']+)"
)
AGENT_WORD = re.compile(r"\bAgent\b", re.I)
LEGACY_ERROR_LEAK = re.compile(
    r"(?i)(?:百炼|bailian|agentstudio|dashscope|deepseek|云端|Agent|会话"
    r"|mark_artifacts|requires_action|retries_exhausted|max_tokens)"
)


def safe_text(text: str) -> str:
    for secret in (Config.DASHSCOPE_API_KEY, Config.DB_PASSWORD, Config.SECRET_KEY):
        if secret:
            text = text.replace(secret, "[已隐藏]")
    # 旧版本写入的固定文案，逐条换成中性说法。
    text = (
        text.replace("已向百炼提交需求", "已提交需求，正在生成")
        .replace("正在等待百炼停止", "正在停止当前任务")
        .replace("正在下载 HTML 产物", "正在整理生成结果")
        .replace("正在校验 HTML 产物", "正在检查生成结果")
        .replace("Agent 正在", "正在")
        .replace("Agent 开始处理", "开始生成")
        .replace("编辑文件", "整理页面")
        .replace("写入文件", "整理页面")
        .replace("读取文件", "读取现有页面")
        .replace("执行命令", "检查生成结果")
        .replace("标记产物", "整理生成结果")
        .replace("调用工具", "处理页面")
        .replace("产物", "结果")
        .replace("云端", "生成服务")
        .replace("会话", "任务")
    )
    text = PROVIDER_TERMS.sub("生成服务", text)
    text = AGENT_WORD.sub("生成服务", text)
    text = INTERNAL_TERMS.sub("相关步骤", text)
    return SECRET_ASSIGNMENT.sub(r"\1[已隐藏]", text).strip()[:4000]


def save_events(job_id: int, events: list[tuple[str, str, str]]) -> None:
    if not events:
        return
    # 最后一道防线：无论来源如何，落库前都按用户可见文本脱敏。
    rows = [(job_id, key, kind, safe_text(body)) for key, kind, body in events]
    with cursor(autocommit=False) as cur:
        cur.executemany(
            """INSERT INTO generation_job_events (job_id, event_key, kind, body)
               VALUES (%s, %s, %s, %s)
               ON DUPLICATE KEY UPDATE event_key=VALUES(event_key)""",
            rows,
        )


def scrub_existing_text() -> None:
    """Idempotently clean provider/internal terms from already-stored user text.

    Runs on worker startup; new writes are already sanitized.
    """
    with cursor() as cur:
        # 旧版本可能存过推理流，直接删掉；界面不再展示思考内容。
        cur.execute("DELETE FROM generation_job_events WHERE kind='reasoning'")
        cur.execute("DELETE FROM generation_job_live WHERE kind='reasoning'")

        cur.execute("SELECT id, body FROM generation_job_events")
        for row in cur.fetchall():
            cleaned = safe_text(row["body"])
            if cleaned != row["body"]:
                cur.execute("UPDATE generation_job_events SET body=%s WHERE id=%s",
                            (cleaned, row["id"]))

        cur.execute("SELECT job_id, event_key, body FROM generation_job_live")
        for row in cur.fetchall():
            cleaned = safe_text(row["body"])
            if cleaned != row["body"]:
                cur.execute(
                    "UPDATE generation_job_live SET body=%s WHERE job_id=%s AND event_key=%s",
                    (cleaned, row["job_id"], row["event_key"]),
                )

        cur.execute("SELECT id, summary FROM project_versions WHERE summary IS NOT NULL")
        for row in cur.fetchall():
            cleaned = safe_text(row["summary"])[:1000]
            if cleaned != row["summary"]:
                cur.execute("UPDATE project_versions SET summary=%s WHERE id=%s",
                            (cleaned, row["id"]))

        cur.execute("SELECT id, error, note FROM generation_jobs")
        for row in cur.fetchall():
            error = row["error"] or ""
            note = row["note"] or ""
            if error and LEGACY_ERROR_LEAK.search(error):
                # 旧错误里常带 BailianError、/sessions/... 等，整条替换更干净。
                cleaned_error = "生成服务暂时不可用，请稍后重试。"
            else:
                cleaned_error = safe_text(error) if error else error
            cleaned_note = safe_text(note)[:255] if note else note
            if cleaned_error != error or cleaned_note != note:
                cur.execute("UPDATE generation_jobs SET error=%s, note=%s WHERE id=%s",
                            (cleaned_error or None, cleaned_note or None, row["id"]))


def cloud_key(event_id: str) -> str:
    return "cloud:" + sha256(event_id.encode("utf-8")).hexdigest()


def project_event(event: dict) -> tuple[str, str, str] | None:
    kind = event.get("type")
    body = ""
    # 只保留助手的普通消息；推理/思考流不展示，避免暴露内部步骤。
    if kind == "message" and event.get("role") == "assistant":
        body = safe_text("\n".join(
            block["text"] for block in event.get("content", [])
            if block.get("type") == "text" and isinstance(block.get("text"), str)
        ))
    elif kind in ("tool_call", "tool_call_output", "mcp_call", "mcp_call_output"):
        name = TOOL_LABELS.get(_event_data(event).get("name"), "处理页面")
        if kind.endswith("_output"):
            body = f"{name}{'失败' if event.get('is_error') else '完成'}"
        else:
            body = f"正在{name}"
        kind = "tool"
    elif kind == "model_request_start":
        kind, body = "phase", "开始生成"
    if not body or not event.get("id"):
        return None
    return cloud_key(event["id"]), kind, body


class LiveActivity:
    """Accumulate the current cloud turn's text deltas and publish bounded snapshots."""

    def __init__(self, job_id: int, logger):
        self.job_id = job_id
        self.logger = logger
        self.ready = Event()
        self.enabled = Event()
        self.stopped = Event()
        self.partial = {}

    @contextmanager
    def subscribe(self, client_factory, sid):
        thread = Thread(target=self._listen, args=(client_factory, sid), daemon=True)
        thread.start()
        self.ready.wait(1.5)
        self.enabled.set()
        try:
            yield
        finally:
            self.stopped.set()
            thread.join(timeout=11)
            try:
                with cursor() as cur:
                    cur.execute("DELETE FROM generation_job_live WHERE job_id=%s", (self.job_id,))
            except Exception as exc:
                self.logger.warning("清理生成增量失败 %s: %s", self.job_id, type(exc).__name__)

    def _listen(self, client_factory, sid):
        while not self.stopped.is_set():
            try:
                client = client_factory()
                with client.http:
                    for event in client.stream_events(sid, self.ready, self.stopped):
                        if self.stopped.is_set():
                            return
                        if self.enabled.is_set():
                            self._consume(event)
            except Exception as exc:
                self.logger.debug("生成事件流重连 %s: %s", self.job_id, type(exc).__name__)
            self.stopped.wait(1)

    def _consume(self, event):
        kind = event.get("type")
        if kind == "event_start":
            info = event.get("event") or {}
            event_id, text_kind = info.get("id"), info.get("type")
            if event_id and text_kind == "message" and len(self.partial) < 8:
                self.partial.setdefault(event_id, [text_kind, {}, 0.0])
            return
        if kind == "event_delta":
            event_id = event.get("event_id")
            if event_id in self.partial:
                self._delta(event_id, event.get("delta") or {})
            return
        event_id = event.get("id")
        if event_id not in self.partial:
            return
        row = project_event(event)
        if row:
            save_events(self.job_id, [row])
        with cursor() as cur:
            cur.execute("DELETE FROM generation_job_live WHERE job_id=%s AND event_key=%s",
                        (self.job_id, cloud_key(event_id)))
        self.partial.pop(event_id, None)

    def _delta(self, event_id, delta):
        info = self.partial[event_id]
        kind, parts, last_write = info
        index = delta.get("index", 0)
        block = delta.get("content") or {}
        text = delta.get("reasoning") if kind == "reasoning" else block.get("text")
        if not isinstance(index, int) or not 0 <= index < 16 or not isinstance(text, str):
            return
        parts[index] = (parts.get(index, "") + text)[:4000]
        now = monotonic()
        if now - last_write < 0.35:
            return
        body = safe_text("\n".join(parts[i] for i in sorted(parts)))
        if not body or self.stopped.is_set():
            return
        with cursor() as cur:
            cur.execute(
                """INSERT INTO generation_job_live (job_id, event_key, kind, body)
                   VALUES (%s, %s, %s, %s) ON DUPLICATE KEY UPDATE body=VALUES(body)""",
                (self.job_id, cloud_key(event_id), kind, body),
            )
        info[2] = now


class JobActivity:
    def __init__(self, job_id: int, logger):
        self.job_id = job_id
        self.logger = logger
        self.since = ""
        self.seen = set()

    def phase(self, key: str, text: str) -> None:
        try:
            save_events(self.job_id, [(f"local:{key}", "phase", text)])
        except Exception as exc:
            self.logger.warning("任务活动写入失败 %s: %s", self.job_id, type(exc).__name__)

    def collect(self, client, sid: str, round_started: str) -> None:
        # 防止一次事件洪峰产生无界的传输和数据库写入。
        if len(self.seen) >= 300:
            return
        since = self.since or round_started
        boundary = _parse_ts(since)
        if boundary is None:
            return
        try:
            events = client.list_events(sid, since=since, order="asc", limit=200, timeout=4)
            next_since = since
            latest = boundary
            unseen = {}
            for event in events:
                stamp = event.get("created_at")
                epoch = _parse_ts(stamp)
                if epoch is None or epoch < boundary:
                    continue
                if epoch > latest:
                    next_since, latest = stamp, epoch
                row = project_event(event)
                if row and row[0] not in self.seen:
                    unseen[row[0]] = row
            limit = 300 - len(self.seen)
            batch = list(unseen.values())[:limit]
            save_events(self.job_id, batch)
            self.since = next_since
            self.seen.update(row[0] for row in batch)
            if len(self.seen) == 300:
                self.phase("limit", "已达到活动记录显示上限，任务继续运行。")
        except Exception as exc:
            self.logger.warning("读取任务活动失败 %s: %s", self.job_id, type(exc).__name__)
