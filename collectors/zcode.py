"""ZCode (~/.zcode) read-only session collector."""

from __future__ import annotations

import os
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


class ZCodeCollector(BaseCollector):
    name = "zcode"
    display_name = "ZCode"
    color = "#6366f1"

    def __init__(self, base_dir: str | None = None) -> None:
        self.base_dir = base_dir or resolve_agent_home("ZCODE_HOME", ".zcode")

    def scan(self, prev_state: dict[str, Any], force: bool = False) -> CollectorResult:
        cli_db = os.path.join(self.base_dir, "cli", "db", "db.sqlite")
        tasks_db = os.path.join(self.base_dir, "v2", "tasks-index.sqlite")
        cli_sig = sqlite_bundle_sig(cli_db)
        tasks_sig = sqlite_bundle_sig(tasks_db)
        has_cli = cli_sig["db"] is not None
        has_tasks = tasks_sig["db"] is not None

        if not has_cli and not has_tasks:
            return CollectorResult(status="missing", error=f"未找到 {cli_db}")

        sig = {
            "cli": cli_sig if has_cli else None,
            "tasks": tasks_sig if has_tasks else None,
        }
        if not force and prev_state.get("sig") == sig:
            return CollectorResult(new_state=prev_state, skipped=True)

        merged: dict[str, dict[str, Any]] = {}
        msg_counts: dict[str, int] = {}
        sess_ts: dict[str, list[int]] = {}

        if has_cli:
            with open_sqlite_ro(cli_db) as conn:
                for r in conn.execute(
                    "SELECT session_id, time_created FROM message ORDER BY session_id, time_created"
                ):
                    sid = r["session_id"]
                    msg_counts[sid] = msg_counts.get(sid, 0) + 1
                    ts = r["time_created"]
                    if ts and ts > 0:
                        sess_ts.setdefault(sid, []).append(int(ts))

                for r in conn.execute(
                    """
                    SELECT id, directory, path, title, time_created, time_updated,
                           time_deleted, parent_id
                    FROM session
                    WHERE (time_deleted IS NULL OR time_deleted = 0)
                      AND (parent_id IS NULL OR parent_id = '')
                    """
                ):
                    sid = r["id"]
                    created = int(r["time_created"] or 0)
                    updated = int(r["time_updated"] or created or 0)
                    merged[sid] = {
                        "session_id": sid,
                        "raw_path": r["directory"] or r["path"] or "",
                        "title": clean_title(r["title"]),
                        "started_at": created,
                        "last_active_at": updated,
                        "message_count": msg_counts.get(sid, 0),
                        "bursts": build_bursts(sess_ts.get(sid, [])),
                    }

        if has_tasks:
            with open_sqlite_ro(tasks_db) as tconn:
                for r in tconn.execute(
                    """
                    SELECT task_id, workspace_path, root_path, title, cli_title,
                           cli_created_at, cli_updated_at, created_at, updated_at,
                           deleted, cli_deleted
                    FROM tasks
                    WHERE (deleted IS NULL OR deleted = 0)
                      AND (cli_deleted IS NULL OR cli_deleted = 0)
                    """
                ):
                    tid = r["task_id"]
                    created = int(r["cli_created_at"] or r["created_at"] or 0)
                    updated = int(r["cli_updated_at"] or r["updated_at"] or created or 0)
                    ws_path = r["workspace_path"] or r["root_path"] or ""
                    title = clean_title(r["title"] or r["cli_title"])

                    if tid in merged:
                        entry = merged[tid]
                        if not entry["raw_path"] and ws_path:
                            entry["raw_path"] = ws_path
                        if not entry["title"] and title:
                            entry["title"] = title
                        if updated > entry["last_active_at"]:
                            entry["last_active_at"] = updated
                    elif created > 0 or updated > 0:
                        # Skip empty unstarted placeholder tasks with 0 timestamps
                        merged[tid] = {
                            "session_id": tid,
                            "raw_path": ws_path,
                            "title": title,
                            "started_at": created or updated,
                            "last_active_at": updated or created,
                            "message_count": msg_counts.get(tid),
                        }

        upserts = list(merged.values())
        seen_ids = set(merged.keys())

        return CollectorResult(
            upserts=upserts,
            seen_ids=seen_ids,
            new_state={"sig": sig},
            status="ok",
        )
