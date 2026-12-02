"""Minimal native AgentStudio API client for the Atoms workbench.

All calls use the Bailian (Model Studio) AgentStudio native API family:
    POST   {BASE}/files                      upload
    GET    {BASE}/files?scope_id=...         list
    GET    {BASE}/files/{id}/content         download
    POST   {BASE}/sessions                   create
    GET    {BASE}/sessions/{sid}             get
    POST   {BASE}/sessions/{sid}/events      send message
    GET    {BASE}/sessions/{sid}/events      event history
    POST   {BASE}/sessions/{sid}/resources   mount file

Credentials come from environment / .env only. Never log the key.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

import requests

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def load_env(path: Path | None = None) -> None:
    """Load .env without overriding already-set variables."""
    path = path or PROJECT_ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


class BailianError(RuntimeError):
    def __init__(self, msg: str, status: int | None = None):
        super().__init__(msg)
        self.status = status


class Client:
    def __init__(self, base: str | None = None, key: str | None = None):
        self.base = (base or os.environ["AGENTSTUDIO_BASE"]).rstrip("/")
        self.key = key or os.environ["DASHSCOPE_API_KEY"]
        self.http = requests.Session()

    # ---- low level -------------------------------------------------
    def _headers(self, accept: str | None = None) -> dict[str, str]:
        h = {"Authorization": f"Bearer {self.key}"}
        if accept:
            h["Accept"] = accept
        return h

    def _get(self, path: str, *, timeout: float = 60, **params) -> Any:
        r = self.http.get(f"{self.base}{path}", headers=self._headers(),
                          params=params or None, timeout=timeout)
        if r.status_code >= 400:
            raise BailianError(f"GET {path} -> {r.status_code}: {r.text[:500]}",
                               r.status_code)
        return r.json()

    # ---- sessions --------------------------------------------------
    def get_session(self, sid: str, *, timeout: float = 60) -> dict:
        return self._get(f"/sessions/{sid}", timeout=timeout)

    def create_session(self, title: str | None = None,
                       resources: list[dict] | None = None,
                       system: str | None = None) -> dict:
        agent: dict[str, Any] = {"type": "agent",
                                 "id": os.environ["AGENT_ID"]}
        if system is not None:
            agent["type"] = "agent_with_overrides"
            agent["system"] = system
        body: dict[str, Any] = {
            "agent": agent,
            "environment_id": os.environ["ENVIRONMENT_ID"],
        }
        if title:
            body["title"] = title[:200]
        if resources:
            body["resources"] = resources
        r = self.http.post(f"{self.base}/sessions", headers=self._headers(),
                           json=body, timeout=60)
        if r.status_code >= 400:
            raise BailianError(f"POST /sessions -> {r.status_code}: {r.text[:500]}",
                               r.status_code)
        return r.json()

    def send_message(self, sid: str, text: str) -> dict:
        return self._send_events(sid, [{
            "role": "user", "type": "message",
            "content": [{"type": "text", "text": text}],
        }], timeout=60)

    def interrupt(self, sid: str) -> dict:
        return self._send_events(sid, [{"role": "user", "type": "interrupt"}], timeout=8)

    def _send_events(self, sid: str, events: list[dict], *, timeout: float) -> dict:
        r = self.http.post(f"{self.base}/sessions/{sid}/events",
                           headers=self._headers(), json={"input": events}, timeout=timeout)
        if r.status_code >= 400:
            raise BailianError(f"POST events -> {r.status_code}: {r.text[:500]}",
                               r.status_code)
        return r.json()

    def stream_events(self, sid: str, ready, stopped) -> Iterable[dict]:
        with self.http.get(
            f"{self.base}/sessions/{sid}/events/stream",
            headers=self._headers("text/event-stream"),
            params={"event_deltas[]": ["message", "reasoning"]},
            stream=True, timeout=(4, 6),
        ) as response:
            response.raise_for_status()
            ready.set()
            data = []
            for line in response.iter_lines(chunk_size=128):
                if stopped.is_set():
                    return
                if line.startswith(b"data:"):
                    data.append(line[5:].lstrip(b" "))
                elif not line and data:
                    payload, data = b"\n".join(data), []
                    try:
                        event = json.loads(payload)
                    except ValueError:
                        continue
                    if isinstance(event, dict):
                        yield event

    def list_events(self, sid: str, limit: int = 200, order: str = "desc",
                    *, since: str | None = None, types: tuple[str, ...] = (),
                    timeout: float = 60) -> list[dict]:
        out: list[dict] = []
        page = None
        while True:
            params = {"order": order, "limit": min(limit - len(out), 100)}
            if since:
                params["created_at[gte]"] = since
            if types:
                params["types"] = types
            if page:
                params["page"] = page
            d = self._get(f"/sessions/{sid}/events", timeout=timeout, **params)
            batch = d.get("data", [])
            out.extend(batch)
            page = d.get("next_page")
            if not page or len(out) >= limit:
                break
        return out[:limit]

    # ---- files -----------------------------------------------------
    def list_files(self, sid: str | None = None, limit: int = 100) -> list[dict]:
        params: dict[str, Any] = {"limit": limit}
        if sid:
            params["scope_id"] = sid
        return self._get("/files", **params).get("data", [])

    def upload_file(self, path: Path, filename: str | None = None) -> dict:
        path = Path(path)
        with path.open("rb") as fh:
            r = self.http.post(
                f"{self.base}/files", headers=self._headers(),
                files={"file": (filename or path.name, fh, "text/html")},
                timeout=120,
            )
        if r.status_code >= 400:
            raise BailianError(f"POST /files -> {r.status_code}: {r.text[:500]}",
                               r.status_code)
        return r.json()

    def get_file(self, file_id: str) -> dict:
        return self._get(f"/files/{file_id}")

    def wait_file_available(self, file_id: str, timeout: float = 180) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                f = self.get_file(file_id)
            except BailianError:
                f = None
            if f is not None:
                st = f.get("status")
                if st == "available":
                    return f
                if st in ("rejected", "type_rejected"):
                    raise BailianError(f"file {file_id} review status={st}")
            time.sleep(3)
        raise TimeoutError(f"file {file_id} not available within {timeout}s")

    def mount_file(self, sid: str, file_id: str, mount_path: str) -> dict:
        body = {"type": "file", "file_id": file_id, "mount_path": mount_path}
        r = self.http.post(f"{self.base}/sessions/{sid}/resources",
                           headers=self._headers(), json=body, timeout=60)
        if r.status_code >= 400:
            raise BailianError(f"POST resources -> {r.status_code}: {r.text[:500]}",
                               r.status_code)
        return r.json()

    def download_bytes(self, file_id: str) -> bytes:
        r = self.http.get(f"{self.base}/files/{file_id}/content",
                          headers=self._headers(), timeout=120)
        if r.status_code >= 400:
            raise BailianError(f"GET file {file_id} -> {r.status_code}: {r.text[:300]}",
                               r.status_code)
        return r.content

    def download_file(self, file_id: str, dest: Path) -> Path:
        data = self.download_bytes(file_id)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        return dest

    # ---- turn lifecycle -------------------------------------------
    def wait_until_idle(self, sid: str, timeout: float = 1800,
                        poll: float = 5, started_at: float | None = None,
                        on_tick=None) -> dict:
        """Block until this turn ends; return the final session object.

        `started_at` is the epoch of the user message returned by
        send_message, in the cloud's clock. Without it the call returns on
        the first idle observation, which can be a stale pre-turn idle.
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            s = self.get_session(sid)
            status = s.get("status")
            stop = (s.get("stop_reason") or {}).get("type")
            updated = _parse_ts(s.get("updated_at"))
            if on_tick:
                on_tick(status, stop)
            if status == "idle":
                if started_at is None or (updated and updated >= started_at - 2):
                    return s
            if status == "terminated":
                return s
            time.sleep(poll)
        raise TimeoutError(f"session {sid} still {status} after {timeout}s "
                           f"(stop_reason={stop})")

    def find_artifacts(self, sid: str, since_epoch: float) -> list[dict]:
        """mark_artifacts results emitted after `since_epoch`."""
        out: list[dict] = []
        for e in self.list_events(sid, limit=300, order="desc"):
            if _parse_ts(e.get("created_at")) is None or _parse_ts(e.get("created_at")) < since_epoch:
                continue
            if e.get("type") != "tool_call_output":
                continue
            data = _event_data(e)
            if data.get("name") != "mark_artifacts":
                continue
            payload = data.get("output")
            try:
                parsed = json.loads(payload) if isinstance(payload, str) else payload
            except ValueError:
                continue
            for m in (parsed or {}).get("marked", []):
                if m.get("file_id"):
                    out.append(m)
        return out

    def assistant_text(self, sid: str, since_epoch: float) -> str:
        texts = []
        for e in self.list_events(sid, limit=300, order="desc"):
            ts = _parse_ts(e.get("created_at"))
            if ts is None or ts < since_epoch:
                continue
            if e.get("type") == "message" and e.get("role") == "assistant":
                for c in e.get("content") or []:
                    if c.get("type") == "text" and c.get("text"):
                        texts.append(c["text"].strip())
        return "\n".join(reversed(texts)).strip()


def _event_data(e: dict) -> dict:
    for c in e.get("content") or []:
        if c.get("type") == "data" and isinstance(c.get("data"), dict):
            return c["data"]
    return {}


def _parse_ts(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _walk_artifacts(node: Any) -> Iterable[dict]:
    if isinstance(node, dict):
        if "file_id" in node:
            yield node
        for v in node.values():
            yield from _walk_artifacts(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk_artifacts(v)
    elif isinstance(node, str):
        s = node.strip()
        if s[:1] in "{[":
            try:
                yield from _walk_artifacts(json.loads(s))
            except ValueError:
                pass
