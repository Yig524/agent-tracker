"""Plugin registry and incremental scan orchestrator."""

from __future__ import annotations

import threading
import time
from typing import Any

from collectors import BaseCollector
from collectors.antigravity import AntigravityCollector
from collectors.codex import CodexCollector
from collectors.deepseek_harness import DeepSeekHarnessCollector
from collectors.workbuddy import WorkBuddyCollector
from collectors.zcode import ZCodeCollector
from db import IndexDB

ACTIVITY_CACHE_VERSION = 2


def get_collectors() -> list[BaseCollector]:
    """Return all registered agent collectors (add new plugins here)."""
    return [
        CodexCollector(),
        AntigravityCollector(),
        ZCodeCollector(),
        WorkBuddyCollector(),
        DeepSeekHarnessCollector(),
    ]


def get_agent_meta() -> list[dict[str, str]]:
    return [
        {
            "name": c.name,
            "display_name": c.display_name,
            "color": c.color,
        }
        for c in get_collectors()
    ]


class Scanner:
    def __init__(self, db: IndexDB) -> None:
        self.db = db
        self.collectors = get_collectors()
        self._lock = threading.Lock()

    def scan_all(self, force: bool = False) -> dict[str, Any]:
        """Run incremental (or full if force=True) scan across all collectors."""
        with self._lock:
            t0 = time.perf_counter()
            results = []
            for collector in self.collectors:
                c_t0 = time.perf_counter()
                prev_state = self.db.get_scan_state(collector.name)
                refresh_cache = (
                    force
                    or prev_state.get("activity_cache_version") != ACTIVITY_CACHE_VERSION
                    or bool(prev_state.get("retry_scan"))
                )
                try:
                    res = collector.scan(prev_state, force=refresh_cache)
                    if res.skipped:
                        total = self.db.apply_collector_result(
                            agent=collector.name,
                            upserts=[],
                            seen_ids=None,
                            new_state=res.new_state,
                            status="ok",
                            error="",
                        )
                        results.append(
                            {
                                "agent": collector.name,
                                "status": "skipped",
                                "upserted": 0,
                                "total": total,
                                "ms": int((time.perf_counter() - c_t0) * 1000),
                            }
                        )
                    else:
                        if res.status == "ok" or res.new_state:
                            res.new_state["activity_cache_version"] = ACTIVITY_CACHE_VERSION
                        total = self.db.apply_collector_result(
                            agent=collector.name,
                            upserts=res.upserts,
                            seen_ids=res.seen_ids,
                            new_state=res.new_state,
                            status=res.status,
                            error=res.error,
                        )
                        results.append(
                            {
                                "agent": collector.name,
                                "status": res.status,
                                "upserted": len(res.upserts),
                                "total": total,
                                "error": res.error,
                                "ms": int((time.perf_counter() - c_t0) * 1000),
                            }
                        )
                except Exception as exc:
                    total = self.db.apply_collector_result(
                        agent=collector.name,
                        upserts=[],
                        seen_ids=None,
                        new_state={**prev_state, "retry_scan": True},
                        status="error",
                        error=str(exc),
                    )
                    results.append(
                        {
                            "agent": collector.name,
                            "status": "error",
                            "upserted": 0,
                            "total": total,
                            "error": str(exc),
                            "ms": int((time.perf_counter() - c_t0) * 1000),
                        }
                    )

            return {
                "duration_ms": int((time.perf_counter() - t0) * 1000),
                "force": force,
                "results": results,
            }
