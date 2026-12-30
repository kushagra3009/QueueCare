from __future__ import annotations

from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

import api.index as vercel_entry
from queuecare.config import AppConfig
from tests.test_pg_backend import FakePgCluster


class VercelAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        self.cluster = FakePgCluster(self.root / "pg")
        self.dsn = "postgresql://user:pass@localhost:5432/queuecare"
        vercel_entry._APP = None

    def tearDown(self) -> None:
        vercel_entry._APP = None
        self.tmpdir.cleanup()

    def test_config_defaults_on_vercel_and_allows_overrides(self) -> None:
        with patch.dict(
            "os.environ",
            {"VERCEL": "1", "DATABASE_URL": self.dsn},
            clear=True,
        ):
            cfg = AppConfig.from_env(self.root)
            self.assertTrue(cfg.trust_proxy)
            self.assertTrue(cfg.secure_cookies)
            self.assertFalse(cfg.sse_enabled)

        with patch.dict(
            "os.environ",
            {
                "VERCEL": "1",
                "DATABASE_URL": self.dsn,
                "QUEUECARE_TRUST_PROXY": "0",
                "QUEUECARE_SECURE_COOKIES": "0",
                "QUEUECARE_SSE_ENABLED": "1",
            },
            clear=True,
        ):
            cfg_override = AppConfig.from_env(self.root)
            self.assertFalse(cfg_override.trust_proxy)
            self.assertFalse(cfg_override.secure_cookies)
            self.assertTrue(cfg_override.sse_enabled)

    def test_restore_rewritten_path(self) -> None:
        self.assertEqual(vercel_entry.restore_rewritten_path("/api/index?__qc_path=/"), "/")
        self.assertEqual(
            vercel_entry.restore_rewritten_path("/api/index?__qc_path=//c/demo-care"),
            "/c/demo-care",
        )
        self.assertEqual(
            vercel_entry.restore_rewritten_path(
                "/api/index?__qc_path=/api/clinics/lookup&q=1234"
            ),
            "/api/clinics/lookup?q=1234",
        )
        self.assertEqual(
            vercel_entry.restore_rewritten_path("/api/health?foo=bar"),
            "/api/health?foo=bar",
        )

    def test_vercel_handler_missing_database_url_returns_503(self) -> None:
        with patch.dict("os.environ", {"VERCEL": "1"}, clear=True):
            server = ThreadingHTTPServer(("127.0.0.1", 0), vercel_entry.handler)
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            base_url = f"http://127.0.0.1:{server.server_port}"
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    opener.open(f"{base_url}/api/index?__qc_path=/api/health")
                self.assertEqual(ctx.exception.code, 503)
                payload = json.loads(ctx.exception.read().decode("utf-8"))
                self.assertEqual(payload["errorCode"], "ERR_CONFIG_REQUIRED")
            finally:
                server.shutdown()
                server.server_close()

    def test_vercel_handler_serves_rewritten_routes_assets_and_disables_sse(self) -> None:
        with (
            patch.dict("os.environ", {"VERCEL": "1", "DATABASE_URL": self.dsn}, clear=True),
            patch("queuecare.pg_db._default_pg_connector", side_effect=self.cluster.connect),
        ):
            server = ThreadingHTTPServer(("127.0.0.1", 0), vercel_entry.handler)
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            base_url = f"http://127.0.0.1:{server.server_port}"
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                with opener.open(f"{base_url}/api/index?__qc_path=/api/health") as resp:
                    self.assertEqual(resp.status, 200)
                    health = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(health["ok"])
                    self.assertFalse(health["sseEnabled"])

                with opener.open(f"{base_url}/api/index?__qc_path=/") as resp:
                    self.assertEqual(resp.status, 200)
                    html = resp.read().decode("utf-8")
                    self.assertIn("QueueCare", html)

                with opener.open(
                    f"{base_url}/api/index?__qc_path=/assets/styles.css"
                ) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertIn("text/css", resp.headers.get("Content-Type", ""))

                create_req = urllib.request.Request(
                    f"{base_url}/api/index?__qc_path=/api/clinics",
                    data=json.dumps(
                        {
                            "slug": "vercel-care",
                            "name": "Vercel Care Clinic",
                            "doctor": "Dr. Asha",
                            "hours": "9:00 AM - 1:00 PM",
                            "username": "reception",
                            "displayName": "Front Desk",
                            "pin": "4826",
                        }
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with opener.open(create_req) as resp:
                    self.assertEqual(resp.status, 201)
                    created = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(created["slug"], "vercel-care")
                    set_cookie = resp.headers.get("Set-Cookie", "")
                    self.assertIn("Secure", set_cookie)

                # Lookup via preserved query string
                with opener.open(
                    f"{base_url}/api/index?__qc_path=/api/clinics/lookup&q=vercel-care"
                ) as resp:
                    self.assertEqual(resp.status, 200)
                    found = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(found["slug"], "vercel-care")

                # SSE endpoint immediately returns 204 so EventSource falls back to polling
                with opener.open(
                    f"{base_url}/api/index?__qc_path=/c/vercel-care/api/events"
                ) as resp:
                    self.assertEqual(resp.status, 204)
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
