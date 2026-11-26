"""WorkBuddy (~/.workbuddy) read-only session collector."""

from __future__ import annotations

import glob
import json
import os
from typing import Any

from . import (
    BaseCollector,
    CollectorResult,
    build_bursts,
    clean_title,
    file_sig,
    open_sqlite_ro,
    resolve_agent_home,
    sqlite_bundle_sig,
)


def _extract_workbuddy_messages(jsonl_path: str) -> tuple[int, list[list[int]]]:
    count = 0
    ts_list: list[int] = []
    try:
        with open(jsonl_path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if '"type":"message"' in line or '"type": "message"' in line:
                    try:
                        obj = json.loads(line)
                        if obj.get("type") == "message":
                            count += 1
                            ts = obj.get("timestamp")
                            if isinstance(ts, (int, float)) and ts > 0:
                                ts_list.append(int(ts))
                    except Exception:
                        pass
    except OSError:
        return 0, []
    return count, build_bursts(ts_list)


class WorkBuddyCollector(BaseCollector):
    name = "workbuddy"
    display_name = "WorkBuddy"
    color = "#f59e0b"

    def __init__(self, base_dir: str | None = None) -> None:
        self.base_dir = base_dir or resolve_agent_home("WORKBUDDY_HOME", ".workbuddy")

    def scan(self, prev_state: dict[str, Any], force: bool = False) -> CollectorResult:
        db_path = os.path.join(self.base_dir, "workbuddy.db")
        if not os.path.exists(db_path):
            return CollectorResult(status="missing", error=f"未找到 {db_path}")

        db_sig = sqlite_bundle_sig(db_path)
        prev_file_cache: dict[str, Any] = {} if force else dict(prev_state.get("jsonl_cache") or {})

        # Map session_id -> jsonl path & check file signatures
        jsonl_paths = glob.glob(os.path.join(self.base_dir, "projects", "*", "*.jsonl"))
        file_sigs: dict[str, list[int]] = {}
        sid_to_path: dict[str, str] = {}
        for p in jsonl_paths:
            sig = file_sig(p)
            if sig is not None:
                sid = os.path.splitext(os.path.basename(p))[0]
                sid_to_path[sid] = p
                file_sigs[p] = sig

        if (
            not force
            and prev_state.get("db_sig") == db_sig
            and set(file_sigs.keys()) == set(prev_file_cache.keys())
            and all(prev_file_cache[p].get("sig") == s for p, s in file_sigs.items())
        ):
            return CollectorResult(new_state=prev_state, skipped=True)

        new_file_cache: dict[str, Any] = {}
        msg_counts: dict[str, int] = {}
        msg_bursts: dict[str, list[list[int]]] = {}
        for sid, p in sid_to_path.items():
            sig = file_sigs[p]
            cached = prev_file_cache.get(p)
            if cached and cached.get("sig") == sig and "bursts" in cached:
                cnt = int(cached.get("count", 0))
                bursts = cached.get("bursts") or []
            else:
                cnt, bursts = _extract_workbuddy_messages(p)
            new_file_cache[p] = {"sig": sig, "count": cnt, "bursts": bursts}
            msg_counts[sid] = cnt
            msg_bursts[sid] = bursts

        upserts: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        with open_sqlite_ro(db_path) as conn:
            rows = conn.execute(
                """
                SELECT id, cwd, title, custom_title, created_at, updated_at,
                       last_activity_at, deleted_at
                FROM sessions
                WHERE deleted_at IS NULL OR deleted_at = 0
                """
            ).fetchall()

        for r in rows:
            sid = r["id"]
            seen_ids.add(sid)
            created = int(r["created_at"] or 0)
            last_act = int(r["last_activity_at"] or r["updated_at"] or created or 0)
            title = clean_title(r["custom_title"] or r["title"])
            upserts.append(
                {
                    "session_id": sid,
                    "raw_path": r["cwd"] or "",
                    "title": title,
                    "started_at": created,
                    "last_active_at": last_act,
                    "message_count": msg_counts.get(sid),
                    "bursts": msg_bursts.get(sid, []),
                }
            )

        return CollectorResult(
            upserts=upserts,
            seen_ids=seen_ids,
            new_state={"db_sig": db_sig, "jsonl_cache": new_file_cache},
            status="ok",
        )
