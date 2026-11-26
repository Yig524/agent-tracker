"""SQLite index database for Agent Tracker."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from typing import Any

from paths import compute_project_mapping, normalize_path, project_display_name

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sessions (
    agent TEXT NOT NULL,
    session_id TEXT NOT NULL,
    raw_path TEXT,
    norm_path TEXT NOT NULL DEFAULT '',
    norm_key TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    started_at INTEGER NOT NULL DEFAULT 0,
    last_active_at INTEGER NOT NULL DEFAULT 0,
    message_count INTEGER,
    bursts_json TEXT NOT NULL DEFAULT '[]',
    source_deleted INTEGER NOT NULL DEFAULT 0,
    first_seen_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (agent, session_id)
);

CREATE INDEX IF NOT EXISTS idx_sessions_last_active ON sessions(last_active_at DESC);
CREATE INDEX IF NOT EXISTS idx_sessions_norm_key ON sessions(norm_key);
CREATE INDEX IF NOT EXISTS idx_sessions_agent ON sessions(agent);

CREATE TABLE IF NOT EXISTS scan_state (
    agent TEXT PRIMARY KEY,
    state_json TEXT NOT NULL DEFAULT '{}',
    last_scan_at INTEGER NOT NULL DEFAULT 0,
    last_status TEXT NOT NULL DEFAULT 'never',
    last_error TEXT NOT NULL DEFAULT '',
    session_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS ignored_paths (
    norm_key TEXT PRIMARY KEY,
    display_path TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
"""


def now_ms() -> int:
    return int(time.time() * 1000)


class IndexDB:
    def __init__(self, db_path: str) -> None:
        self.db_path = os.path.abspath(os.path.expanduser(db_path))
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(sessions)")}
            if "bursts_json" not in cols:
                conn.execute(
                    "ALTER TABLE sessions ADD COLUMN bursts_json TEXT NOT NULL DEFAULT '[]'"
                )

    # --- Scan state ---

    def get_scan_state(self, agent: str) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT state_json FROM scan_state WHERE agent = ?", (agent,)
            ).fetchone()
            if not row:
                return {}
            try:
                return json.loads(row["state_json"])
            except Exception:
                return {}

    def get_all_scan_states(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT agent, last_scan_at, last_status, last_error, session_count "
                "FROM scan_state ORDER BY agent"
            ).fetchall()
            return [dict(r) for r in rows]

    def apply_collector_result(
        self,
        agent: str,
        upserts: list[dict[str, Any]],
        seen_ids: set[str] | None,
        new_state: dict[str, Any],
        status: str = "ok",
        error: str = "",
    ) -> int:
        ts = now_ms()
        with self._connect() as conn:
            if upserts:
                params = []
                for s in upserts:
                    norm_path, norm_key = normalize_path(s.get("raw_path"))
                    started = int(s.get("started_at") or 0)
                    last_active = int(s.get("last_active_at") or started or 0)
                    if started == 0 and last_active > 0:
                        started = last_active
                    if last_active < started:
                        last_active = started
                    msg_cnt = s.get("message_count")
                    if msg_cnt is not None:
                        msg_cnt = int(msg_cnt)
                    bursts = s.get("bursts")
                    bursts_json = (
                        json.dumps(bursts, separators=(",", ":"))
                        if isinstance(bursts, list) and bursts
                        else "[]"
                    )
                    params.append(
                        (
                            agent,
                            str(s["session_id"]),
                            s.get("raw_path") or "",
                            norm_path,
                            norm_key,
                            (s.get("title") or "").strip(),
                            started,
                            last_active,
                            msg_cnt,
                            bursts_json,
                            ts,
                            ts,
                        )
                    )
                conn.executemany(
                    """
                    INSERT INTO sessions (
                        agent, session_id, raw_path, norm_path, norm_key,
                        title, started_at, last_active_at, message_count, bursts_json,
                        source_deleted, first_seen_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                    ON CONFLICT(agent, session_id) DO UPDATE SET
                        raw_path = excluded.raw_path,
                        norm_path = excluded.norm_path,
                        norm_key = excluded.norm_key,
                        title = CASE WHEN excluded.title != '' THEN excluded.title ELSE sessions.title END,
                        started_at = CASE WHEN excluded.started_at > 0 THEN excluded.started_at ELSE sessions.started_at END,
                        last_active_at = CASE WHEN excluded.last_active_at > 0 THEN excluded.last_active_at ELSE sessions.last_active_at END,
                        message_count = COALESCE(excluded.message_count, sessions.message_count),
                        bursts_json = CASE WHEN excluded.bursts_json != '[]' THEN excluded.bursts_json ELSE sessions.bursts_json END,
                        source_deleted = 0,
                        updated_at = excluded.updated_at
                    """,
                    params,
                )

            if seen_ids is not None:
                existing = [
                    r["session_id"]
                    for r in conn.execute(
                        "SELECT session_id FROM sessions WHERE agent = ? AND source_deleted = 0",
                        (agent,),
                    ).fetchall()
                ]
                missing = [sid for sid in existing if sid not in seen_ids]
                if missing:
                    conn.executemany(
                        "UPDATE sessions SET source_deleted = 1, updated_at = ? "
                        "WHERE agent = ? AND session_id = ?",
                        [(ts, agent, sid) for sid in missing],
                    )

            total_for_agent = conn.execute(
                "SELECT COUNT(*) FROM sessions WHERE agent = ?", (agent,)
            ).fetchone()[0]

            conn.execute(
                """
                INSERT INTO scan_state (agent, state_json, last_scan_at, last_status, last_error, session_count)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(agent) DO UPDATE SET
                    state_json = excluded.state_json,
                    last_scan_at = excluded.last_scan_at,
                    last_status = excluded.last_status,
                    last_error = excluded.last_error,
                    session_count = excluded.session_count
                """,
                (
                    agent,
                    json.dumps(new_state, ensure_ascii=False),
                    ts,
                    status,
                    error,
                    total_for_agent,
                ),
            )
            return total_for_agent

    # --- Ignored paths ---

    def get_ignored_paths(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT norm_key, display_path, created_at FROM ignored_paths ORDER BY display_path"
            ).fetchall()
            return [dict(r) for r in rows]

    def add_ignored_path(self, raw_path: str) -> dict[str, Any] | None:
        disp, key = normalize_path(raw_path)
        if not key:
            return None
        ts = now_ms()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO ignored_paths (norm_key, display_path, created_at)
                VALUES (?, ?, ?)
                ON CONFLICT(norm_key) DO UPDATE SET display_path = excluded.display_path
                """,
                (key, disp, ts),
            )
        return {"norm_key": key, "display_path": disp, "created_at": ts}

    def remove_ignored_path(self, raw_or_key: str) -> bool:
        _, key = normalize_path(raw_or_key)
        target = key or raw_or_key.lower()
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM ignored_paths WHERE norm_key = ?", (target,))
            return cur.rowcount > 0

    # --- Queries & dynamic project grouping ---

    def get_dashboard_data(self) -> dict[str, Any]:
        """Return grouped projects, misc bucket, stats, ignored paths, and scan status."""
        with self._connect() as conn:
            session_rows = conn.execute(
                """
                SELECT agent, session_id, raw_path, norm_path, norm_key,
                       title, started_at, last_active_at, message_count, bursts_json, source_deleted
                FROM sessions
                ORDER BY last_active_at DESC
                """
            ).fetchall()
            ignored_rows = conn.execute(
                "SELECT norm_key, display_path, created_at FROM ignored_paths ORDER BY display_path"
            ).fetchall()
            scan_rows = conn.execute(
                "SELECT agent, last_scan_at, last_status, last_error, session_count "
                "FROM scan_state ORDER BY agent"
            ).fetchall()

        ignored_list = [dict(r) for r in ignored_rows]
        ignored_keys = {r["norm_key"] for r in ignored_list}

        # Pick most recent non-empty display_path per norm_key
        path_displays: dict[str, str] = {}
        for r in session_rows:
            k = r["norm_key"]
            if k not in path_displays:
                path_displays[k] = r["norm_path"]

        project_map, misc_reasons = compute_project_mapping(path_displays, ignored_keys)

        # Group sessions into projects and misc
        projects_acc: dict[str, dict[str, Any]] = {}
        misc_sessions: list[dict[str, Any]] = []
        effective_sessions: list[dict[str, Any]] = []

        # Cache filesystem existence checks per root project path
        exists_cache: dict[str, bool] = {}

        def path_exists(p: str) -> bool:
            if p not in exists_cache:
                exists_cache[p] = bool(p) and os.path.isdir(p)
            return exists_cache[p]

        for r in session_rows:
            s = dict(r)
            raw_b = s.pop("bursts_json", "[]")
            try:
                parsed_bursts = json.loads(raw_b) if raw_b else []
            except Exception:
                parsed_bursts = []
            # Prefer actual last message timestamp over archive/rename metadata mtime
            if parsed_bursts and isinstance(parsed_bursts[-1], list) and len(parsed_bursts[-1]) >= 2:
                b_start = int(parsed_bursts[0][0])
                b_end = int(parsed_bursts[-1][1])
                if b_end > 0:
                    s["last_active_at"] = b_end
                if b_start > 0 and (not s["started_at"] or b_start < s["started_at"]):
                    s["started_at"] = b_start
            effective_sessions.append(s)
            k = s["norm_key"]
            if k in project_map:
                root_key, root_disp, subdir = project_map[k]
                s["project_key"] = root_key
                s["project_path"] = root_disp
                s["subdir"] = subdir
                s["misc_reason"] = None
                s["_bursts"] = parsed_bursts

                proj = projects_acc.get(root_key)
                if proj is None:
                    proj = {
                        "key": root_key,
                        "name": project_display_name(root_disp),
                        "path": root_disp,
                        "exists": path_exists(root_disp),
                        "last_active_at": s["last_active_at"],
                        "last_agent": s["agent"],
                        "session_count": 0,
                        "agents": {},
                        "sessions": [],
                    }
                    projects_acc[root_key] = proj

                proj["session_count"] += 1
                if s["last_active_at"] > proj["last_active_at"]:
                    proj["last_active_at"] = s["last_active_at"]
                    proj["last_agent"] = s["agent"]

                ag = proj["agents"].get(s["agent"])
                if ag is None:
                    proj["agents"][s["agent"]] = {
                        "agent": s["agent"],
                        "last_active_at": s["last_active_at"],
                        "session_count": 1,
                    }
                else:
                    ag["session_count"] += 1
                    if s["last_active_at"] > ag["last_active_at"]:
                        ag["last_active_at"] = s["last_active_at"]

                proj["sessions"].append(s)
            else:
                reason = misc_reasons.get(k, "无工作区")
                s["project_key"] = "__misc__"
                s["project_path"] = s["norm_path"]
                s["subdir"] = ""
                s["misc_reason"] = reason
                misc_sessions.append(s)

        projects = list(projects_acc.values())
        projects.sort(key=lambda p: p["last_active_at"], reverse=True)
        for p in projects:
            timeline, agent_trail = _build_project_timeline(p["sessions"])
            for s in p["sessions"]:
                s.pop("_bursts", None)
            p["timeline"] = timeline
            p["agent_trail"] = agent_trail
            p["has_aba"] = _has_aba_pattern(agent_trail)
            p["agent_list"] = sorted(
                p["agents"].values(),
                key=lambda a: a["last_active_at"],
                reverse=True,
            )
            del p["agents"]

        # Summary analytics (computed across all sessions)
        agent_totals: dict[str, int] = {}
        for r in effective_sessions:
            a = r["agent"]
            agent_totals[a] = agent_totals.get(a, 0) + 1

        # Weekly activity (last 12 weeks, Monday-based in local time)
        weekly = _compute_weekly_activity(effective_sessions, weeks=12)

        return {
            "projects": projects,
            "misc": {
                "session_count": len(misc_sessions),
                "sessions": misc_sessions,
            },
            "stats": {
                "total_projects": len(projects),
                "missing_projects": sum(1 for p in projects if not p["exists"]),
                "total_sessions": len(session_rows),
                "project_sessions": len(session_rows) - len(misc_sessions),
                "misc_sessions": len(misc_sessions),
                "agent_totals": agent_totals,
                "weekly": weekly,
            },
            "ignored_paths": ignored_list,
            "scan_states": [dict(r) for r in scan_rows],
        }


def _has_aba_pattern(agent_trail: list[str]) -> bool:
    """Return True if any agent appears again after switching to another agent (e.g. A -> B -> A)."""
    return len(agent_trail) > len(set(agent_trail))


def _build_project_timeline(
    sessions: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Order activity chronologically before merging adjacent events of one session."""
    events: list[tuple[int, int, int, dict[str, Any]]] = []
    for s in sessions:
        event_count = len(events)
        for burst in s.get("_bursts") or []:
            if isinstance(burst, list) and len(burst) >= 2:
                count = int(burst[2]) if len(burst) >= 3 else 0
                events.append((int(burst[0]), int(burst[1]), count, s))

        if len(events) == event_count:
            start = int(s.get("started_at") or s.get("last_active_at") or 0)
            end = int(s.get("last_active_at") or start)
            count = int(s.get("message_count") or 0)
            events.append((start, end, count, s))

    if not events:
        return [], []

    # Order chronologically by segment end time so newest-first always matches last_active_at
    events.sort(key=lambda e: (e[1], e[0]))

    merged: list[dict[str, Any]] = []
    for st, ed, cnt, s in events:
        if (
            merged
            and merged[-1]["agent"] == s["agent"]
            and merged[-1]["session_id"] == s["session_id"]
        ):
            cur = merged[-1]
            if st < cur["started_at"]:
                cur["started_at"] = st
            if ed > cur["last_active_at"]:
                cur["last_active_at"] = ed
            cur["segment_message_count"] += cnt
        else:
            merged.append(
                {
                    "agent": s["agent"],
                    "session_id": s["session_id"],
                    "title": s["title"],
                    "subdir": s.get("subdir", ""),
                    "project_path": s.get("project_path", ""),
                    "source_deleted": s.get("source_deleted", 0),
                    "started_at": st,
                    "last_active_at": ed,
                    "segment_message_count": cnt,
                    "total_message_count": s.get("message_count"),
                    "session_started_at": s.get("started_at", 0),
                    "session_last_active_at": s.get("last_active_at", 0),
                }
            )

    seg_totals: dict[tuple[str, str], int] = {}
    for seg in merged:
        k = (seg["agent"], seg["session_id"])
        seg_totals[k] = seg_totals.get(k, 0) + 1

    seg_seen: dict[tuple[str, str], int] = {}
    agent_trail: list[str] = []
    for seg in merged:
        k = (seg["agent"], seg["session_id"])
        idx = seg_seen.get(k, 0) + 1
        seg_seen[k] = idx
        seg["segment_index"] = idx
        seg["segment_total"] = seg_totals[k]
        if not agent_trail or agent_trail[-1] != seg["agent"]:
            agent_trail.append(seg["agent"])

    merged.reverse()
    return merged, agent_trail


def _compute_weekly_activity(
    session_rows: list[dict[str, Any]], weeks: int = 12
) -> list[dict[str, Any]]:
    """Bucket sessions by ISO week (local time) for the last N weeks."""
    import datetime

    now = datetime.datetime.now()
    today = now.date()
    # Monday of current week
    current_monday = today - datetime.timedelta(days=today.weekday())
    week_starts = [
        current_monday - datetime.timedelta(weeks=i) for i in range(weeks - 1, -1, -1)
    ]
    buckets: dict[datetime.date, dict[str, int]] = {w: {} for w in week_starts}
    earliest = week_starts[0]

    for r in session_rows:
        ts_ms = r["last_active_at"] or r["started_at"] or 0
        if ts_ms <= 0:
            continue
        try:
            dt = datetime.datetime.fromtimestamp(ts_ms / 1000.0).date()
        except (OSError, ValueError, OverflowError):
            continue
        monday = dt - datetime.timedelta(days=dt.weekday())
        if monday < earliest or monday not in buckets:
            continue
        a = r["agent"]
        buckets[monday][a] = buckets[monday].get(a, 0) + 1

    result = []
    for w in week_starts:
        counts = buckets[w]
        result.append(
            {
                "week_start": w.isoformat(),
                "label": f"{w.month}/{w.day}",
                "total": sum(counts.values()),
                "by_agent": counts,
            }
        )
    return result
