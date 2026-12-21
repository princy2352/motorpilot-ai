"""Append-only, bounded audit log (artifacts/audit.jsonl).

Each line records: timestamp, actor, action/tool, sanitized arguments,
observed outcome (ok / exit status), run_id and duration. No credentials or
environment variables are ever written. Long argument values are truncated
and the file is trimmed to the newest MAX_LINES entries.
"""
from __future__ import annotations

import datetime as _dt
import json
import secrets
import threading
from typing import Any

from simulator.paths import AUDIT_LOG

MAX_LINES = 5000
MAX_ARG_CHARS = 300
_LOCK = threading.Lock()


def _sanitize(value: Any) -> Any:
    if isinstance(value, str):
        return value if len(value) <= MAX_ARG_CHARS else value[:MAX_ARG_CHARS] + f"...[{len(value)} chars]"
    if isinstance(value, dict):
        return {str(k)[:64]: _sanitize(v) for k, v in list(value.items())[:20]}
    if isinstance(value, (list, tuple)):
        return [_sanitize(v) for v in list(value)[:20]]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:MAX_ARG_CHARS]


def record(actor: str, action: str, *, args: dict | None = None, ok: bool | None = None,
           exit_status: Any = None, run_id: str | None = None, duration_ms: float | None = None,
           detail: str | None = None) -> str:
    event_id = "evt-" + secrets.token_hex(4)
    entry = {
        "ts_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="milliseconds"),
        "event_id": event_id,
        "actor": actor,
        "action": action,
        "args": _sanitize(args or {}),
        "ok": ok,
        "exit_status": _sanitize(exit_status),
        "run_id": run_id,
        "duration_ms": None if duration_ms is None else round(duration_ms, 1),
    }
    if detail:
        entry["detail"] = _sanitize(detail)
    line = json.dumps(entry, sort_keys=True)
    with _LOCK:
        AUDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
        lines = AUDIT_LOG.read_text(encoding="utf-8").splitlines() if AUDIT_LOG.is_file() else []
        lines.append(line)
        if len(lines) > MAX_LINES:
            lines = lines[-MAX_LINES:]
        AUDIT_LOG.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return event_id


def tail(n: int = 50) -> list[dict]:
    if not AUDIT_LOG.is_file():
        return []
    out = []
    for line in AUDIT_LOG.read_text(encoding="utf-8").splitlines()[-n:]:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out
