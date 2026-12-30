from __future__ import annotations

import json
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.request

from queuecare.app import QueueCareApplication
from queuecare.config import AppConfig
from queuecare.db import AuthError, ConflictError
from queuecare.pg_db import PgClinicStore, PgRateLimiter, PgRegistryStore


class FakePgCluster:
    """Multi-schema SQLite test adapter for PostgreSQL queries issued by pg_db.py."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "public.sqlite3").touch(exist_ok=True)
        self.lock_tables_seen: list[str] = []
        self.schemas_created: set[str] = {"public"}
        self._lock = threading.RLock()

    def connect(self, _dsn: str) -> "FakePgConnection":
        return FakePgConnection(self)


class FakePgCursor:
    def __init__(self, conn: "FakePgConnection") -> None:
        self._conn = conn
        self._rows: list[dict[str, object]] = []
        self._idx = 0
        self.rowcount = 0

    def __enter__(self) -> "FakePgCursor":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def execute(self, sql: str, params: tuple | list = ()) -> "FakePgCursor":
        self._rows, self.rowcount = self._conn._execute(sql, tuple(params))
        self._idx = 0
        return self

    def fetchone(self) -> dict[str, object] | None:
        if self._idx >= len(self._rows):
            return None
        row = self._rows[self._idx]
        self._idx += 1
        return row

    def fetchall(self) -> list[dict[str, object]]:
        rest = self._rows[self._idx :]
        self._idx = len(self._rows)
        return rest


class FakePgConnection:
    def __init__(self, cluster: FakePgCluster) -> None:
        self._cluster = cluster
        self._search_path = "public"
        self._in_tx = False
        self._sqlite: sqlite3.Connection | None = None
        self._attached_schema: str | None = None
        self._ensure_sqlite("public")

    def _ensure_sqlite(self, schema: str) -> sqlite3.Connection:
        if self._sqlite is not None and self._attached_schema == schema:
            return self._sqlite
        if self._sqlite is not None:
            self._sqlite.commit()
            self._sqlite.close()
        db_file = self._cluster.root / f"{schema}.sqlite3"
        conn = sqlite3.connect(str(db_file), check_same_thread=False, timeout=10.0)
        conn.row_factory = sqlite3.Row
        if schema != "public":
            pub_path = str(self._cluster.root / "public.sqlite3").replace("'", "''")
            conn.execute(f"ATTACH DATABASE '{pub_path}' AS public")
        self._sqlite = conn
        self._attached_schema = schema
        return conn

    def __enter__(self) -> "FakePgConnection":
        self._in_tx = True
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        with self._cluster._lock:
            if self._sqlite is not None:
                if exc_type is None:
                    self._sqlite.commit()
                else:
                    self._sqlite.rollback()
            self._in_tx = False
            self._search_path = "public"

    def cursor(self) -> FakePgCursor:
        return FakePgCursor(self)

    def close(self) -> None:
        if self._sqlite is not None:
            self._sqlite.close()
            self._sqlite = None

    def _translate_sql(self, sql: str) -> str:
        stmt = sql.strip()
        stmt = stmt.replace("SERIAL PRIMARY KEY", "INTEGER PRIMARY KEY AUTOINCREMENT")
        stmt = stmt.replace("BYTEA", "BLOB")
        stmt = stmt.replace("DOUBLE PRECISION", "REAL")
        stmt = re.sub(
            r"CREATE\s+(UNIQUE\s+)?INDEX\s+IF\s+NOT\s+EXISTS\s+([a-zA-Z0-9_]+)\s+ON\s+public\.([a-zA-Z0-9_]+)",
            lambda m: (
                f"CREATE {m.group(1) or ''}INDEX IF NOT EXISTS public.{m.group(2)} ON {m.group(3)}"
            ),
            stmt,
            flags=re.IGNORECASE,
        )
        stmt = stmt.replace("%s", "?")
        return stmt

    def _execute(self, sql: str, params: tuple) -> tuple[list[dict[str, object]], int]:
        with self._cluster._lock:
            raw = sql.strip()
            m_create_schema = re.fullmatch(
                r'CREATE SCHEMA IF NOT EXISTS "([a-z0-9_]+)"', raw, re.IGNORECASE
            )
            if m_create_schema:
                schema = m_create_schema.group(1)
                self._cluster.schemas_created.add(schema)
                (self._cluster.root / f"{schema}.sqlite3").touch(exist_ok=True)
                return [], 0

            m_set_path = re.fullmatch(
                r'SET LOCAL search_path TO "([a-z0-9_]+)"', raw, re.IGNORECASE
            )
            if m_set_path:
                schema = m_set_path.group(1)
                self._search_path = schema
                self._ensure_sqlite(schema)
                return [], 0

            if re.match(r"LOCK TABLE\s+", raw, re.IGNORECASE):
                self._cluster.lock_tables_seen.append(raw)
                return [], 0

            if "FOR UPDATE" in raw.upper() and "MAX(" in raw.upper():
                raise RuntimeError("PostgreSQL rejects FOR UPDATE with aggregate functions")

            if self._search_path == "public":
                raw_sqlite = re.sub(r"\bpublic\.", "", self._translate_sql(raw))
                conn = self._ensure_sqlite("public")
            else:
                raw_sqlite = self._translate_sql(raw)
                conn = self._ensure_sqlite(self._search_path)

            cur = conn.execute(raw_sqlite, params)
            rc = int(cur.rowcount or 0)
            if cur.description is None:
                return [], rc
            cols = [d[0] for d in cur.description]
            out: list[dict[str, object]] = []
            for row in cur.fetchall():
                item: dict[str, object] = {}
                for idx, col in enumerate(cols):
                    val = row[idx]
                    # Simulate psycopg returning memoryview for BYTEA columns
                    if isinstance(val, bytes):
                        val = memoryview(val)
                    item[col] = val
                out.append(item)
            return out, rc


class PostgresBackendTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cluster = FakePgCluster(self.root / "pg_schemas")
        self.dsn = "postgresql://user:pass@ep-demo.neon.tech/neondb?sslmode=require"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_config_env_supports_database_url_and_render_host(self) -> None:
        with patch.dict(
            "os.environ",
            {
                "DATABASE_URL": self.dsn,
                "RENDER": "true",
                "PORT": "10000",
            },
            clear=True,
        ):
            cfg = AppConfig.from_env(self.root)
            self.assertEqual(cfg.database_url, self.dsn)
            self.assertEqual(cfg.host, "0.0.0.0")
            self.assertEqual(cfg.port, 10000)

    def test_pg_rate_limiter_sliding_window_and_lockout(self) -> None:
        limiter = PgRateLimiter(self.dsn, window_seconds=60, connector=self.cluster.connect)
        for _ in range(3):
            ok, wait = limiter.check_and_record("ip:test", max_attempts=3)
            self.assertTrue(ok)
            self.assertEqual(wait, 0)
        ok, wait = limiter.check_and_record("ip:test", max_attempts=3)
        self.assertFalse(ok)
        self.assertGreater(wait, 0)

        locked, lock_wait = limiter.record_failure("login:a", max_attempts=2, window_seconds=60)
        self.assertFalse(locked)
        self.assertEqual(lock_wait, 0)
        locked, lock_wait = limiter.record_failure("login:a", max_attempts=2, window_seconds=60)
        self.assertTrue(locked)
        self.assertGreater(lock_wait, 0)

        limiter.reset("login:a")
        is_limited, _ = limiter.is_limited("login:a", max_attempts=2, window_seconds=60)
        self.assertFalse(is_limited)

    def test_pg_registry_and_schema_isolation_and_queue_lifecycle(self) -> None:
        registry = PgRegistryStore(
            dsn=self.dsn,
            session_ttl_seconds=3600,
            default_timezone="Asia/Kolkata",
            connector=self.cluster.connect,
        )
        registry.initialize()

        created_a = registry.create_clinic(
            slug_raw="gramin-a",
            clinic_name="Gramin Clinic A",
            doctor="Dr. Asha",
            hours="9:00 AM - 1:00 PM",
            whatsapp="9876543210",
            capacity=20,
            minutes_per_patient=10,
            owner_username="reception",
            owner_display_name="Front Desk",
            pin="2468",
        )
        created_b = registry.create_clinic(
            slug_raw="gramin-b",
            clinic_name="Gramin Clinic B",
            doctor="Dr. Ravi",
            hours="10:00 AM - 2:00 PM",
            whatsapp="",
            capacity=15,
            minutes_per_patient=12,
            owner_username="reception",
            owner_display_name="Desk B",
            pin="3691",
        )

        self.assertIn("clinic_gramin_a", self.cluster.schemas_created)
        self.assertIn("clinic_gramin_b", self.cluster.schemas_created)
        self.assertNotEqual(created_a["clinicCode"], created_b["clinicCode"])

        store_a = registry.get_clinic_store("gramin-a")
        store_b = registry.get_clinic_store("gramin-b")
        self.assertIsInstance(store_a, PgClinicStore)

        # Lookup by generated clinic code resolves to the exact clinic
        by_code = registry.lookup_clinic(str(created_a["clinicCode"]))
        self.assertIsNotNone(by_code)
        self.assertEqual(by_code["slug"], "gramin-a")  # type: ignore[index]

        # Create booking in clinic A (verifies LOCK TABLE path and sequential token)
        b1 = store_a.create_booking(
            name="Ramesh Kumar",
            phone="9123456789",
            reason="Fever",
        )
        self.assertEqual(b1["token"], 1)
        self.assertTrue(
            any(
                "LOCK TABLE bookings IN SHARE ROW EXCLUSIVE MODE" in s
                for s in self.cluster.lock_tables_seen
            )
        )

        # Duplicate mobile on same day is blocked in clinic A, allowed in clinic B
        with self.assertRaises(ConflictError):
            store_a.create_booking(name="Ramesh Dup", phone="9123456789", reason="Check")
        b_other = store_b.create_booking(name="Ramesh B", phone="9123456789", reason="Dental")
        self.assertEqual(b_other["token"], 1)

        # Staff login in clinic A verifies BYTEA memoryview scrypt hash; wrong PIN rejected
        login_a = store_a.authenticate_staff(username="reception", pin="2468")
        staff_a = login_a["staff"]
        session_token = str(login_a["token"])
        with self.assertRaises(AuthError):
            store_a.authenticate_staff(username="reception", pin="3691")

        # Session token issued by clinic A is accepted by clinic A only, never clinic B
        self.assertIsNotNone(store_a.verify_session(session_token))
        self.assertIsNone(store_b.verify_session(session_token))

        # Queue state transitions + CSV + portable SQLite snapshot export
        confirmed = store_a.transition_booking(
            booking_id=int(b1["id"]), action="confirm", staff=staff_a  # type: ignore[arg-type]
        )
        self.assertEqual(confirmed["status"], "confirmed")
        called = store_a.transition_booking(
            booking_id=int(b1["id"]), action="call", staff=staff_a  # type: ignore[arg-type]
        )
        self.assertEqual(called["status"], "called")
        done = store_a.transition_booking(
            booking_id=int(b1["id"]), action="done", staff=staff_a  # type: ignore[arg-type]
        )
        self.assertEqual(done["status"], "done")

        day_str, csv_bytes = store_a.export_bookings_csv()
        csv_text = csv_bytes.decode("utf-8")
        self.assertRegex(day_str, r"^\d{4}-\d{2}-\d{2}$")
        self.assertIn("Ramesh Kumar", csv_text)
        self.assertNotIn("Ramesh B", csv_text)

        sqlite_snapshot = store_a.create_backup_snapshot()
        self.assertTrue(sqlite_snapshot.startswith(b"SQLite format 3\x00"))
        snap_path = self.root / "snapshot.sqlite3"
        snap_path.write_bytes(sqlite_snapshot)
        snap_conn = sqlite3.connect(str(snap_path))
        rows = snap_conn.execute("SELECT name, status FROM bookings").fetchall()
        snap_conn.close()
        self.assertEqual(rows, [("Ramesh Kumar", "done")])

        # Clinic B stays isolated and untouched
        self.assertEqual(store_b.get_public_state()["summary"]["activeUsed"], 1)

    def test_http_app_uses_pg_backend_when_database_url_configured(self) -> None:
        static_src = Path(__file__).resolve().parent.parent / "static"
        target_static = self.root / "static"
        target_static.mkdir(parents=True, exist_ok=True)
        for item in static_src.iterdir():
            if item.is_file():
                (target_static / item.name).write_bytes(item.read_bytes())

        with patch.dict("os.environ", {"DATABASE_URL": self.dsn}, clear=True):
            cfg = AppConfig.from_env(self.root)

        with patch("queuecare.pg_db._default_pg_connector", side_effect=self.cluster.connect):
            app = QueueCareApplication(cfg)
            self.assertIsInstance(app.registry, PgRegistryStore)
            self.assertIsInstance(app.rate_limiter, PgRateLimiter)

            server = app.create_server("127.0.0.1", 0)
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            base_url = f"http://127.0.0.1:{server.server_port}"
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                with opener.open(f"{base_url}/api/health") as resp:
                    health = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(health["ok"])

                req = urllib.request.Request(
                    f"{base_url}/api/clinics",
                    data=json.dumps(
                        {
                            "slug": "cloud-demo",
                            "name": "Cloud Demo Clinic",
                            "doctor": "Dr. Meera",
                            "hours": "9:00 AM - 1:00 PM",
                            "username": "reception",
                            "displayName": "Front Desk",
                            "pin": "4826",
                        }
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with opener.open(req) as resp:
                    self.assertEqual(resp.status, 201)
                    created = json.loads(resp.read().decode("utf-8"))
                    slug = created["slug"]
                    self.assertRegex(created["clinicCode"], r"^\d{4,6}$")

                book_req = urllib.request.Request(
                    f"{base_url}/c/{slug}/api/bookings",
                    data=json.dumps(
                        {"name": "Sita Devi", "phone": "9876543210", "reason": "BP check"}
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with opener.open(book_req) as resp:
                    self.assertEqual(resp.status, 201)
                    booked = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(booked["token"], 1)
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
