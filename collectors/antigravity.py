"""Antigravity (~/.gemini/antigravity) read-only session collector."""

from __future__ import annotations

import datetime
import json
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

_ISO_FRAC_RE = re.compile(r"(\.\d{6})\d+")


def _iter_pb_fields(buf: bytes):
    """Minimal wire-format protobuf field iterator (no .proto schema required)."""
    i = 0
    n = len(buf)
    while i < n:
        key = 0
        shift = 0
        while i < n:
            b = buf[i]
            i += 1
            key |= (b & 0x7F) << shift
            if not (b & 0x80):
                break
            shift += 7
        fn = key >> 3
        wt = key & 7
        if wt == 0:
            v = 0
            shift = 0
            while i < n:
                b = buf[i]
                i += 1
                v |= (b & 0x7F) << shift
                if not (b & 0x80):
                    break
                shift += 7
            yield fn, wt, v
        elif wt == 1:
            yield fn, wt, buf[i : i + 8]
            i += 8
        elif wt == 2:
            ln = 0
            shift = 0
            while i < n:
                b = buf[i]
                i += 1
                ln |= (b & 0x7F) << shift
                if not (b & 0x80):
                    break
                shift += 7
            yield fn, wt, buf[i : i + ln]
            i += ln
        elif wt == 5:
            yield fn, wt, buf[i : i + 4]
            i += 4
        else:
            break


def _pb_timestamp_ms(blob: bytes) -> int:
    """Decode google.protobuf.Timestamp {1: seconds, 2: nanos} into UTC ms."""
    secs = 0
    nanos = 0
    for fn, wt, val in _iter_pb_fields(blob):
        if fn == 1 and wt == 0:
            secs = val
        elif fn == 2 and wt == 0:
            nanos = val
    if secs <= 0:
        return 0
    return secs * 1000 + (nanos // 1_000_000)


def _extract_raw_summary_times(raw_summary: bytes | None) -> tuple[int, int]:
    """Return (created_ms, last_modified_ms) from Antigravity raw_summary protobuf."""
    if not raw_summary:
        return 0, 0
    created_ms = 0
    modified_ms = 0
    try:
        for fn, wt, val in _iter_pb_fields(raw_summary):
            if fn == 7 and wt == 2:
                created_ms = _pb_timestamp_ms(val)
            elif fn == 3 and wt == 2:
                modified_ms = _pb_timestamp_ms(val)
    except Exception:
        pass
    return created_ms, modified_ms


def _parse_iso_ms(text: str | None) -> int:
    if not text or not isinstance(text, str):
        return 0
    s = text.strip()
    if not s or s.startswith("0001-"):
        return 0
    # Truncate >6 fractional digits so fromisoformat always succeeds
    s = _ISO_FRAC_RE.sub(r"\1", s)
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return int(dt.timestamp() * 1000)
    except ValueError:
        return 0


def _extract_conv_db_details(conv_db_path: str) -> tuple[str, int, int, list[list[int]]]:
    """Read workspace_uri, created_ms, last_ms, and step activity bursts from conversations/<id>.db."""
    ws_uri = ""
    created_ms = 0
    ts_list: list[int] = []
    with open_sqlite_ro(conv_db_path) as conn:
        sources = {
            name
            for (name,) in conn.execute(
                "SELECT lower(name) FROM sqlite_master "
                "WHERE lower(name) IN ('trajectory_metadata_blob', 'steps')"
            )
        }
        if "trajectory_metadata_blob" in sources:
            row = conn.execute("SELECT data FROM trajectory_metadata_blob LIMIT 1").fetchone()
            if row and row["data"]:
                for fn, wt, val in _iter_pb_fields(row["data"]):
                    if fn == 1 and wt == 2:
                        for fn2, wt2, val2 in _iter_pb_fields(val):
                            if fn2 == 1 and wt2 == 2 and not ws_uri:
                                ws_uri = val2.decode("utf-8", "ignore")
                    elif fn == 2 and wt == 2 and not created_ms:
                        created_ms = _pb_timestamp_ms(val)
        if "steps" in sources:
            for (meta,) in conn.execute("SELECT metadata FROM steps"):
                if not meta:
                    continue
                for fn, wt, val in _iter_pb_fields(meta):
                    if fn == 1 and wt == 2:
                        ts = _pb_timestamp_ms(val)
                        if ts > 0:
                            ts_list.append(ts)
                        break
    bursts = build_bursts(ts_list)
    last_ms = bursts[-1][1] if bursts else 0
    if not created_ms and bursts:
        created_ms = bursts[0][0]
    return ws_uri, created_ms, last_ms, bursts


class AntigravityCollector(BaseCollector):
    name = "antigravity"
    display_name = "Antigravity"
    color = "#3b82f6"

    def __init__(self, base_dir: str | None = None) -> None:
        self.base_dir = base_dir or resolve_agent_home("ANTIGRAVITY_HOME", ".gemini", "antigravity")

    def scan(self, prev_state: dict[str, Any], force: bool = False) -> CollectorResult:
        db_path = os.path.join(self.base_dir, "conversation_summaries.db")
        sig = sqlite_bundle_sig(db_path)
        if sig["db"] is None:
            return CollectorResult(status="missing", error=f"未找到 {db_path}")

        conv_dir = os.path.join(self.base_dir, "conversations")
        prev_conv_cache: dict[str, Any] = {} if force else dict(prev_state.get("conv_cache") or {})

        if not force and prev_state.get("sig") == sig:
            if all(
                cached.get("sig") == sqlite_bundle_sig(os.path.join(conv_dir, f"{cid}.db"))
                for cid, cached in prev_conv_cache.items()
            ):
                return CollectorResult(new_state=prev_state, skipped=True)

        upserts: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        new_conv_cache: dict[str, Any] = {}

        with open_sqlite_ro(db_path) as conn:
            rows = conn.execute(
                """
                SELECT conversation_id, title, preview, step_count,
                       last_modified_time, last_user_input_time,
                       workspace_uris, parent_conversation_id, raw_summary
                FROM conversation_summaries
                WHERE parent_conversation_id IS NULL OR parent_conversation_id = ''
                """
            ).fetchall()

        for r in rows:
            cid = r["conversation_id"]
            seen_ids.add(cid)

            ws_uri = ""
            raw_wus = r["workspace_uris"]
            if raw_wus:
                try:
                    parsed = json.loads(raw_wus)
                    if isinstance(parsed, list) and parsed:
                        ws_uri = str(parsed[0] or "")
                    elif isinstance(parsed, str):
                        ws_uri = parsed
                except Exception:
                    ws_uri = str(raw_wus)

            created_ms, pb_mod_ms = _extract_raw_summary_times(r["raw_summary"])
            last_ms = _parse_iso_ms(r["last_modified_time"]) or pb_mod_ms or _parse_iso_ms(
                r["last_user_input_time"]
            )

            conv_db = os.path.join(conv_dir, f"{cid}.db")
            csig = sqlite_bundle_sig(conv_db)
            new_conv_cache[cid] = {"sig": csig}
            bursts: list[list[int]] = []
            if csig["db"] is not None:
                cached = prev_conv_cache.get(cid)
                if cached and cached.get("sig") == csig:
                    fb_ws = cached.get("ws_uri", "")
                    fb_created = int(cached.get("created_ms", 0))
                    fb_last = int(cached.get("last_ms", 0))
                    bursts = cached.get("bursts") or []
                else:
                    fb_ws, fb_created, fb_last, bursts = _extract_conv_db_details(conv_db)
                new_conv_cache[cid] = {
                    "sig": csig,
                    "ws_uri": fb_ws,
                    "created_ms": fb_created,
                    "last_ms": fb_last,
                    "bursts": bursts,
                }
                if not ws_uri and fb_ws:
                    ws_uri = fb_ws
                if created_ms == 0:
                    created_ms = fb_created or last_ms
                if last_ms == 0:
                    last_ms = fb_last or created_ms

            title = clean_title(r["title"] or r["preview"])
            steps = r["step_count"]
            upserts.append(
                {
                    "session_id": cid,
                    "raw_path": ws_uri,
                    "title": title,
                    "started_at": int(created_ms or 0),
                    "last_active_at": int(last_ms or created_ms or 0),
                    "message_count": int(steps) if steps is not None else None,
                    "bursts": bursts,
                }
            )

        return CollectorResult(
            upserts=upserts,
            seen_ids=seen_ids,
            new_state={"sig": sig, "conv_cache": new_conv_cache},
            status="ok",
        )
