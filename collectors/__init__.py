"""Collector plugin interface and shared read-only SQLite helpers."""

from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator


@dataclass
class CollectorResult:
    """Result returned by a collector's scan() method."""

    upserts: list[dict[str, Any]] = field(default_factory=list)
    seen_ids: set[str] | None = None
    new_state: dict[str, Any] = field(default_factory=dict)
    skipped: bool = False
    status: str = "ok"
    error: str = ""


class BaseCollector(ABC):
    """Base class for per-agent passive session collectors."""

    name: str = ""
    display_name: str = ""
    color: str = "#64748b"

    @abstractmethod
    def scan(self, prev_state: dict[str, Any], force: bool = False) -> CollectorResult:
        """Scan local agent files read-only and return updated sessions + new state."""


def resolve_agent_home(env_var: str, *default_parts: str) -> str:
    """Use an explicit source directory or a default relative to the user home."""
    configured = os.environ.get(env_var)
    if configured:
        return os.path.abspath(os.path.expanduser(configured))
    return os.path.join(os.path.expanduser("~"), *default_parts)


def file_sig(path: str) -> list[int] | None:
    """Return [mtime_ns, size] for a file if it exists, else None."""
    try:
        st = os.stat(path)
        return [st.st_mtime_ns, st.st_size]
    except FileNotFoundError:
        return None


def sqlite_bundle_sig(db_path: str) -> dict[str, list[int] | None]:
    """Return mtime+size signatures for a SQLite DB and its WAL file.

    Excludes -shm because SQLite touches -shm when read-only readers attach/detach.
    """
    return {
        "db": file_sig(db_path),
        "wal": file_sig(db_path + "-wal"),
    }


@contextmanager
def open_sqlite_ro(db_path: str) -> Iterator[sqlite3.Connection]:
    """Open a SQLite database strictly read-only (?mode=ro).

    Falls back to copying db + -wal + -shm to a temporary directory if locked.
    """
    uri = Path(db_path).absolute().as_uri() + "?mode=ro"
    tmp_dir: str | None = None
    conn: sqlite3.Connection | None = None
    try:
        try:
            conn = sqlite3.connect(uri, uri=True, timeout=3.0)
            # Test a trivial read to catch immediate locking errors
            conn.execute("SELECT 1").fetchone()
        except sqlite3.OperationalError:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
                conn = None
            tmp_dir = tempfile.mkdtemp(prefix="agent_tracker_ro_")
            base = os.path.basename(db_path)
            dst_db = os.path.join(tmp_dir, base)
            shutil.copy2(db_path, dst_db)
            for ext in ("-wal", "-shm"):
                src_side = db_path + ext
                if os.path.exists(src_side):
                    try:
                        shutil.copy2(src_side, dst_db + ext)
                    except OSError:
                        pass
            dst_uri = Path(dst_db).absolute().as_uri() + "?mode=ro"
            conn = sqlite3.connect(dst_uri, uri=True, timeout=3.0)
        conn.row_factory = sqlite3.Row
        yield conn
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        if tmp_dir is not None:
            shutil.rmtree(tmp_dir, ignore_errors=True)


def clean_title(text: str | None, max_len: int = 120) -> str:
    """Compact whitespace and truncate a session title or first prompt."""
    if not text:
        return ""
    s = " ".join(str(text).strip().split())
    if len(s) > max_len:
        return s[: max_len - 1].rstrip() + "…"
    return s


def build_bursts(timestamps_ms: list[int], gap_ms: int = 0) -> list[list[int]]:
    """Store message times as [start_ms, end_ms, count] for timeline ordering.

    The default combines equal timestamps only, so other sessions' events can
    still be ordered between messages in the same session.
    """
    valid = sorted(int(t) for t in timestamps_ms if t and t > 0)
    if not valid:
        return []
    bursts: list[list[int]] = [[valid[0], valid[0], 1]]
    for t in valid[1:]:
        cur = bursts[-1]
        if t - cur[1] <= gap_ms:
            cur[1] = t
            cur[2] += 1
        else:
            bursts.append([t, t, 1])
    return bursts
