"""DeepSeek Harness ($DSH_HOME) read-only session collector."""

from __future__ import annotations

import glob
import json
import os
import re
from collections.abc import Callable, Iterator
from typing import Any

from . import BaseCollector, CollectorResult, build_bursts, clean_title, file_sig, resolve_agent_home

_TIME_FIELD_RE = re.compile(rb'"time"\s*:\s*(\d{12,15})')


def _session_files(sessions_dir: str) -> Iterator[str]:
    with os.scandir(sessions_dir) as projects:
        for project in projects:
            if project.is_dir():
                with os.scandir(project.path) as sessions:
                    for session in sessions:
                        if session.is_dir():
                            yield os.path.join(session.path, "session.v4.jsonl.zstd")


def _parse_zstd_session(path: str, decompress: Callable[[bytes], bytes]) -> dict[str, Any]:
    """Decompress and extract lightweight metadata from a session.v4.jsonl.zstd file."""
    with open(path, "rb") as f:
        raw = decompress(f.read())

    lines = raw.splitlines()
    if not lines:
        raise ValueError("会话日志为空")

    first = json.loads(lines[0])
    if not isinstance(first, dict):
        raise ValueError("会话日志头格式无效")

    # Skip delegated subagent sessions
    if int(first.get("delegationDepth") or 0) > 0:
        return {"skip": True}

    sid = str(first.get("id") or os.path.basename(os.path.dirname(path)))
    cwd = str(first.get("cwd") or "")
    created_at = int(first.get("createdAt") or 0)

    # Find last timestamp scanning backwards from the end
    last_active = created_at
    for line in reversed(lines):
        if b'"time"' in line:
            try:
                obj = json.loads(line)
                t = int(obj.get("time") or 0)
                if t > 0:
                    last_active = max(last_active, t)
                    break
            except Exception:
                continue

    # Fast byte-level filter before json.loads for title, first prompt, message count & bursts
    msg_count = 0
    msg_times: list[int] = []
    latest_title = ""
    first_user_prompt = ""

    for line in lines[1:]:
        if b'"type":"user/message"' in line or b'"type": "user/message"' in line:
            msg_count += 1
            m_t = _TIME_FIELD_RE.search(line)
            if m_t:
                msg_times.append(int(m_t.group(1)))
            if not first_user_prompt:
                try:
                    obj = json.loads(line)
                    data = obj.get("data") or {}
                    text = data.get("text") or data.get("content") or ""
                    if isinstance(text, list):
                        text = " ".join(
                            str(part.get("text") or "")
                            for part in text
                            if isinstance(part, dict)
                        )
                    if text:
                        first_user_prompt = clean_title(str(text))
                except Exception:
                    pass
        elif b'"type":"assistant/message"' in line or b'"type": "assistant/message"' in line:
            msg_count += 1
            m_t = _TIME_FIELD_RE.search(line)
            if m_t:
                msg_times.append(int(m_t.group(1)))
        elif b'"type":"session/title"' in line or b'"type": "session/title"' in line:
            try:
                obj = json.loads(line)
                data = obj.get("data")
                if isinstance(data, str):
                    latest_title = clean_title(data)
                elif isinstance(data, dict):
                    t = data.get("title") or data.get("value") or ""
                    if t:
                        latest_title = clean_title(str(t))
            except Exception:
                pass

    # Skip completely blank sessions with zero messages and no title
    if msg_count == 0 and not latest_title and not first_user_prompt:
        return {"skip": True}

    return {
        "skip": False,
        "session_id": sid,
        "raw_path": cwd,
        "title": latest_title or first_user_prompt,
        "started_at": created_at,
        "last_active_at": last_active,
        "message_count": msg_count,
        "bursts": build_bursts(msg_times),
    }


def _load_projcache_titles(dsh_home: str) -> dict[str, dict[str, Any]]:
    """Read optional projcache JSON files for supplemental titles & subagent flags."""
    out: dict[str, dict[str, Any]] = {}
    pc_dir = os.path.join(dsh_home, "storages", "session_projcache", "sessions")
    if not os.path.isdir(pc_dir):
        return out
    for p in glob.glob(os.path.join(pc_dir, "*.json")):
        try:
            with open(p, "r", encoding="utf-8") as f:
                doc = json.load(f)
            rec = doc.get("record") or {}
            rows = rec.get("rows") or {}
            stem = os.path.splitext(os.path.basename(p))[0]
            sid = stem if stem.startswith("session-") else f"session-{stem}"
            title_val = (rows.get("title") or {}).get("val")
            if not title_val:
                ti = (rows.get("titleInput") or {}).get("val") or {}
                first = ti.get("first") or {}
                title_val = first.get("text")
            subagent_val = (rows.get("subagent") or {}).get("val")
            is_sub = isinstance(subagent_val, dict) and bool(subagent_val.get("identity"))
            ident = rec.get("identity") or {}
            stats = (rows.get("sessionStats") or {}).get("val") or {}
            out[sid] = {
                "title": clean_title(str(title_val)) if title_val else "",
                "is_subagent": is_sub,
                "cwd": str(ident.get("cwd") or ""),
                "created_at": int(ident.get("createdAt") or 0),
                "turns": stats.get("turns"),
            }
        except Exception:
            continue
    return out


class DeepSeekHarnessCollector(BaseCollector):
    name = "deepseek_harness"
    display_name = "DeepSeek Harness"
    color = "#ec4899"

    def __init__(self, base_dir: str | None = None) -> None:
        self.base_dir = base_dir or resolve_agent_home("DSH_HOME", ".dsh")

    def scan(self, prev_state: dict[str, Any], force: bool = False) -> CollectorResult:
        dsh_home = self.base_dir
        sessions_dir = os.path.join(dsh_home, "sessions")
        if not os.path.isdir(sessions_dir):
            return CollectorResult(status="missing", error=f"未找到 {sessions_dir}")

        try:
            from compression import zstd
        except ImportError as exc:
            raise RuntimeError("DeepSeek Harness 需要 Python 3.14 或更高版本") from exc

        prev_files: dict[str, Any] = {} if force else dict(prev_state.get("files") or {})

        current_sigs: dict[str, list[int]] = {}
        for p in _session_files(sessions_dir):
            sig = file_sig(p)
            if sig is not None:
                current_sigs[p] = sig

        changed_files = [
            p
            for p, sig in current_sigs.items()
            if p not in prev_files or prev_files[p].get("sig") != sig
        ]
        removed_files = [p for p in prev_files if p not in current_sigs]

        if not force and not changed_files and not removed_files and not prev_state.get("retry"):
            return CollectorResult(new_state=prev_state, skipped=True)

        # Load projcache only when we actually have changed files (or force scan)
        projcache = _load_projcache_titles(dsh_home) if (changed_files or force) else {}

        new_files_state: dict[str, Any] = {}
        upserts: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        failed_reads: list[str] = []

        for p, sig in current_sigs.items():
            if not force and p in prev_files and prev_files[p].get("sig") == sig:
                entry = prev_files[p]
                new_files_state[p] = entry
                if not entry.get("skip") and entry.get("session_id"):
                    seen_ids.add(entry["session_id"])
                continue

            try:
                parsed = _parse_zstd_session(p, zstd.decompress)
            except (OSError, ValueError, TypeError, OverflowError, zstd.ZstdError) as exc:
                failed_reads.append(f"{p}: {exc}")
                continue
            if parsed.get("skip"):
                new_files_state[p] = {"sig": sig, "skip": True}
                continue

            sid = parsed["session_id"]
            pc = projcache.get(sid)
            if pc:
                if pc.get("is_subagent"):
                    new_files_state[p] = {"sig": sig, "skip": True}
                    continue
                if not parsed["title"] and pc.get("title"):
                    parsed["title"] = pc["title"]
                if not parsed["raw_path"] and pc.get("cwd"):
                    parsed["raw_path"] = pc["cwd"]

            seen_ids.add(sid)
            upserts.append(parsed)
            new_files_state[p] = {
                "sig": sig,
                "skip": False,
                "session_id": sid,
            }

        return CollectorResult(
            upserts=upserts,
            seen_ids=None if failed_reads else seen_ids,
            new_state={"files": new_files_state, "retry": bool(failed_reads)},
            status="error" if failed_reads else "ok",
            error=f"{len(failed_reads)} 个会话日志读取失败。{failed_reads[0]}" if failed_reads else "",
        )
