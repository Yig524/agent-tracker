"""Codex (~/.codex) read-only session collector."""

from __future__ import annotations

import os
import re
from typing import Any

from . import (
    BaseCollector,
    CollectorResult,
    build_bursts,
    clean_title,
    open_sqlite_ro,
    resolve_agent_home,
    sqlite_bundle_sig,
)

_BOILERPLATE_PREFIXES = (
    "# Applications mentioned by the user:",
    "# Files mentioned by the user:",
    "# Context from my IDE setup:",
)


def _extract_codex_title(name: str | None, title: str | None, first_msg: str | None) -> str:
    if name and name.strip():
        return clean_title(name)
    for cand in (title, first_msg):
        if not cand or not cand.strip():
            continue
        text = cand.strip()
        # Strip IDE/app context wrapper if Codex stored it in title/first_user_message
        if any(text.startswith(p) for p in _BOILERPLATE_PREFIXES):
            m = re.search(r"## My request for Codex:\s*(.+)", text, re.S)
            if m:
                text = m.group(1).strip()
        return clean_title(text)
    return ""


class CodexCollector(BaseCollector):
    name = "codex"
    display_name = "Codex"
    color = "#10a37f"

    def __init__(self, base_dir: str | None = None) -> None:
        self.base_dir = base_dir or resolve_agent_home("CODEX_HOME", ".codex")

    def scan(self, prev_state: dict[str, Any], force: bool = False) -> CollectorResult:
        state_db = os.path.join(self.base_dir, "state_5.sqlite")
        if not os.path.exists(state_db):
            return CollectorResult(status="missing", error=f"未找到 {state_db}")

        history_db = os.path.join(self.base_dir, "thread_history_1.sqlite")
        sig = {
            "state": sqlite_bundle_sig(state_db),
            "history": sqlite_bundle_sig(history_db) if os.path.exists(history_db) else None,
        }
        if not force and prev_state.get("sig") == sig:
            return CollectorResult(new_state=prev_state, skipped=True)

        msg_counts: dict[str, int] = {}
        thread_ts: dict[str, list[int]] = {}
        if os.path.exists(history_db):
            try:
                with open_sqlite_ro(history_db) as hconn:
                    for row in hconn.execute(
                        "SELECT thread_id, created_at_ms "
                        "FROM thread_items "
                        "WHERE item_type IN ('userMessage', 'agentMessage') "
                        "ORDER BY thread_id, created_at_ms"
                    ):
                        tid = row["thread_id"]
                        msg_counts[tid] = msg_counts.get(tid, 0) + 1
                        ts = row["created_at_ms"]
                        if ts and ts > 0:
                            thread_ts.setdefault(tid, []).append(int(ts))
            except Exception:
                pass

        upserts: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        with open_sqlite_ro(state_db) as conn:
            rows = conn.execute(
                """
                SELECT id, cwd, name, title, first_user_message,
                       created_at, updated_at, created_at_ms, updated_at_ms,
                       source, thread_source
                FROM threads
                WHERE (thread_source IS NULL OR thread_source = 'user')
                  AND (source IS NULL OR source NOT LIKE '%subagent%')
                """
            ).fetchall()

        for r in rows:
            sid = r["id"]
            seen_ids.add(sid)
            created_ms = r["created_at_ms"] or ((r["created_at"] or 0) * 1000)
            updated_ms = r["updated_at_ms"] or ((r["updated_at"] or 0) * 1000)
            upserts.append(
                {
                    "session_id": sid,
                    "raw_path": r["cwd"] or "",
                    "title": _extract_codex_title(r["name"], r["title"], r["first_user_message"]),
                    "started_at": int(created_ms or 0),
                    "last_active_at": int(updated_ms or created_ms or 0),
                    "message_count": msg_counts.get(sid),
                    "bursts": build_bursts(thread_ts.get(sid, [])),
                }
            )

        return CollectorResult(
            upserts=upserts,
            seen_ids=seen_ids,
            new_state={"sig": sig},
            status="ok",
        )
