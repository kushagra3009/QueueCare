"""Vercel Python serverless entrypoint for QueueCare."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import threading
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from queuecare.app import CSP_HEADER, QueueCareApplication
from queuecare.config import AppConfig

ROOT_DIR = Path(__file__).resolve().parent.parent

_INIT_LOCK = threading.Lock()
_APP: QueueCareApplication | None = None


def restore_rewritten_path(raw_path: str) -> str:
    """Restore original request path passed via vercel.json ?__qc_path=... rewrite."""
    parsed = urlparse(raw_path or "/")
    qs = parse_qs(parsed.query, keep_blank_values=True)
    qc_paths = qs.pop("__qc_path", None)
    if qc_paths is not None:
        raw_orig = qc_paths[0] or "/"
        orig_path = "/" + raw_orig.lstrip("/") if raw_orig.lstrip("/") else "/"
    else:
        orig_path = parsed.path or "/"

    remaining_query = urlencode(qs, doseq=True)
    return f"{orig_path}?{remaining_query}" if remaining_query else orig_path


def get_app() -> QueueCareApplication:
    """Lazily initialize and cache QueueCareApplication for warm invocations."""
    global _APP
    if _APP is not None:
        return _APP
    with _INIT_LOCK:
        if _APP is None:
            config = AppConfig.from_env(ROOT_DIR)
            if os.environ.get("VERCEL") and not config.database_url:
                raise RuntimeError(
                    "DATABASE_URL is required when running QueueCare on Vercel."
                )
            _APP = QueueCareApplication(config)
        return _APP


class handler(BaseHTTPRequestHandler):
    """Vercel BaseHTTPRequestHandler entrypoint."""

    server_version = "QueueCare/2.1"

    def setup(self) -> None:
        super().setup()
        if hasattr(self.request, "settimeout"):
            try:
                self.request.settimeout(15)
            except (OSError, AttributeError):
                pass

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def _dispatch(self, method: str) -> None:
        self.path = restore_rewritten_path(self.path)
        try:
            app = get_app()
        except RuntimeError as exc:
            body = json.dumps(
                {"error": str(exc), "errorCode": "ERR_CONFIG_REQUIRED"},
                ensure_ascii=False,
            ).encode("utf-8")
            self.send_response(503)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", CSP_HEADER)
            self.end_headers()
            self.wfile.write(body)
            return
        app.handle_request(self, method)
