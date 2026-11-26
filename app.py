"""Agent Tracker: local HTTP server with auto-open browser and idle auto-exit."""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from db import IndexDB
from scanner import Scanner, get_agent_meta

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
DEFAULT_DB_PATH = os.path.join(BASE_DIR, "data", "index.sqlite")
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18923
IDLE_TIMEOUT_SEC = 120


class AppState:
    def __init__(self, db_path: str) -> None:
        self.db = IndexDB(db_path)
        self.scanner = Scanner(self.db)
        self.agent_meta = get_agent_meta()
        self.last_activity = time.monotonic()
        self.scanning = False
        self.last_scan_summary: dict[str, Any] | None = None
        self._scan_lock = threading.Lock()

    def touch(self) -> None:
        self.last_activity = time.monotonic()

    def run_scan(self, force: bool = False) -> dict[str, Any]:
        with self._scan_lock:
            self.scanning = True
            try:
                summary = self.scanner.scan_all(force=force)
                self.last_scan_summary = summary
                return summary
            finally:
                self.scanning = False

    def start_background_scan(self, force: bool = False) -> None:
        t = threading.Thread(target=self.run_scan, kwargs={"force": force}, daemon=True)
        t.start()

    def get_payload(self) -> dict[str, Any]:
        data = self.db.get_dashboard_data()
        data["agents"] = self.agent_meta
        data["scanning"] = self.scanning
        data["last_scan_summary"] = self.last_scan_summary
        return data


def _make_handler(state: AppState):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # Keep stdout quiet in normal / pythonw mode
            pass

        def _send_json(self, obj: Any, status: int = HTTPStatus.OK) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            raw = self.rfile.read(min(length, 1_000_000))
            try:
                parsed = json.loads(raw.decode("utf-8"))
                return parsed if isinstance(parsed, dict) else {}
            except Exception:
                return {}

        def _serve_static(self, rel_path: str) -> None:
            rel = "index.html" if rel_path in ("", "/") else rel_path.lstrip("/")
            try:
                static_root = Path(STATIC_DIR).resolve(strict=True)
                full = (static_root / rel).resolve(strict=True)
                if not full.is_relative_to(static_root) or not full.is_file():
                    self.send_error(HTTPStatus.NOT_FOUND, "Not Found")
                    return
                body = full.read_bytes()
            except (OSError, RuntimeError, ValueError):
                self.send_error(HTTPStatus.NOT_FOUND, "Not Found")
                return
            ctype, _ = mimetypes.guess_type(full)
            if not ctype:
                ctype = "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
                ctype += "; charset=utf-8"
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            state.touch()
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path

            if path == "/api/ping":
                self._send_json(
                    {
                        "app": "agent-tracker",
                        "pid": os.getpid(),
                        "scanning": state.scanning,
                    }
                )
                return

            if path == "/api/dashboard":
                self._send_json(state.get_payload())
                return

            self._serve_static(path)

        def do_POST(self) -> None:  # noqa: N802
            state.touch()
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path

            if path == "/api/heartbeat":
                self._send_json({"ok": True, "scanning": state.scanning})
                return

            if path == "/api/scan":
                body = self._read_json_body()
                force = bool(body.get("force", False))
                summary = state.run_scan(force=force)
                payload = state.get_payload()
                payload["scan_result"] = summary
                self._send_json(payload)
                return

            if path == "/api/ignored":
                body = self._read_json_body()
                raw_path = str(body.get("path") or "").strip()
                added = state.db.add_ignored_path(raw_path)
                if not added:
                    self._send_json({"error": "无效路径"}, status=HTTPStatus.BAD_REQUEST)
                    return
                self._send_json(state.get_payload())
                return

            self.send_error(HTTPStatus.NOT_FOUND, "Not Found")

        def do_DELETE(self) -> None:  # noqa: N802
            state.touch()
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path

            if path == "/api/ignored":
                qs = urllib.parse.parse_qs(parsed.query)
                target = (qs.get("key") or [""])[0]
                if not target:
                    body = self._read_json_body()
                    target = str(body.get("path") or body.get("norm_key") or "")
                state.db.remove_ignored_path(target)
                self._send_json(state.get_payload())
                return

            self.send_error(HTTPStatus.NOT_FOUND, "Not Found")

    return Handler


def _check_existing_instance(host: str, port: int) -> bool:
    url = f"http://{host}:{port}/api/ping"
    try:
        with urllib.request.urlopen(url, timeout=0.6) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data.get("app") == "agent-tracker"
    except Exception:
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description="Agent Tracker 本地统计面板")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--db", default=DEFAULT_DB_PATH)
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    parser.add_argument("--no-auto-exit", action="store_true", help="关闭网页后不自动退出")
    parser.add_argument("--idle-timeout", type=int, default=IDLE_TIMEOUT_SEC)
    parser.add_argument("--scan-only", action="store_true", help="仅执行一次扫描后退出")
    parser.add_argument("--force-scan", action="store_true", help="强制全量扫描")
    args = parser.parse_args()

    state = AppState(args.db)

    if args.scan_only:
        res = state.run_scan(force=args.force_scan)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    # Reuse already-running instance on the preferred port
    if args.port != 0 and _check_existing_instance(args.host, args.port):
        url = f"http://{args.host}:{args.port}"
        if not args.no_browser:
            webbrowser.open(url)
        return 0

    handler_cls = _make_handler(state)
    try:
        server = ThreadingHTTPServer((args.host, args.port), handler_cls)
    except OSError:
        server = ThreadingHTTPServer((args.host, 0), handler_cls)

    actual_port = server.server_address[1]
    url = f"http://{args.host}:{actual_port}"

    # Start incremental scan immediately in the background so UI opens instantaneously
    state.start_background_scan(force=args.force_scan)

    if not args.no_auto_exit:
        timeout = max(30, int(args.idle_timeout))

        def _watchdog() -> None:
            while True:
                time.sleep(5)
                if state.scanning:
                    state.touch()
                    continue
                if time.monotonic() - state.last_activity > timeout:
                    server.shutdown()
                    return

        threading.Thread(target=_watchdog, daemon=True).start()

    if not args.no_browser:
        threading.Timer(0.35, lambda: webbrowser.open(url)).start()

    if sys.stdout is not None:
        try:
            print(f"Agent Tracker running at {url}", flush=True)
        except Exception:
            pass

    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
