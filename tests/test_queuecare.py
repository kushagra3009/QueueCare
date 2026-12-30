"""End-to-end automated tests for QueueCare."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from queuecare.app import QueueCareApplication
from queuecare.config import AppConfig, SmsConfig, WhatsAppConfig
from queuecare.sms import SmsClient
from queuecare.whatsapp import WhatsAppClient

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class _LiveServerMixin:
    """Spins up a real QueueCareApplication on an ephemeral localhost port."""

    def start_app(
        self,
        *,
        session_ttl: int = 28800,
        login_max_attempts: int = 5,
        setup_key: str = "",
        trust_proxy: bool = False,
        whatsapp_config: WhatsAppConfig | None = None,
        whatsapp_transport=None,
        sms_config: SmsConfig | None = None,
        sms_transport=None,
        legacy_db_path: Path | None = None,
        reuse_tmpdir: Path | None = None,
    ) -> None:
        self.tmpdir = reuse_tmpdir or Path(tempfile.mkdtemp(prefix="queuecare-test-"))
        data_dir = self.tmpdir / "data"
        wa_cfg = whatsapp_config or WhatsAppConfig(token="", phone_number_id="")
        sms_cfg = sms_config or SmsConfig()
        cfg = AppConfig(
            root_dir=PROJECT_ROOT,
            data_dir=data_dir,
            registry_path=data_dir / "registry.sqlite3",
            clinics_dir=data_dir / "clinics",
            legacy_db_path=legacy_db_path,
            host="127.0.0.1",
            port=0,
            session_ttl_seconds=session_ttl,
            rate_limit_window_seconds=300,
            login_max_attempts=login_max_attempts,
            clinic_login_max_attempts=20,
            clinic_create_max_attempts=20,
            booking_max_attempts=50,
            default_timezone="Asia/Kolkata",
            whatsapp=wa_cfg,
            sms=sms_cfg,
            setup_key=setup_key,
            trust_proxy=trust_proxy,
        )
        wa_client = WhatsAppClient(wa_cfg, transport=whatsapp_transport)
        sms_client = SmsClient(sms_cfg, transport=sms_transport)
        self.app = QueueCareApplication(cfg, whatsapp_client=wa_client, sms_client=sms_client)
        self.server = self.app.create_server("127.0.0.1", 0)
        port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop_app(self) -> None:
        if getattr(self, "server", None):
            self.server.shutdown()
            self.server.server_close()
        if getattr(self, "tmpdir", None) and self.tmpdir.exists():
            shutil.rmtree(self.tmpdir, ignore_errors=True)

    def req(
        self,
        method: str,
        path: str,
        *,
        body: dict | None = None,
        token: str = "",
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[int, dict | str | bytes, dict]:
        headers: dict[str, str] = {}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if extra_headers:
            headers.update(extra_headers)
        request = Request(self.base_url + path, data=data, headers=headers, method=method)
        try:
            with urlopen(request, timeout=5) as resp:
                raw_bytes = resp.read()
                ctype = resp.headers.get("Content-Type", "")
                if "application/json" in ctype:
                    parsed: dict | str | bytes = json.loads(raw_bytes.decode("utf-8"))
                elif "application/octet-stream" in ctype:
                    parsed = raw_bytes
                else:
                    parsed = raw_bytes.decode("utf-8")
                return int(resp.status), parsed, dict(resp.headers)
        except HTTPError as exc:
            raw = exc.read().decode("utf-8")
            ctype = exc.headers.get("Content-Type", "")
            parsed = json.loads(raw) if "application/json" in ctype else raw
            return int(exc.code), parsed, dict(exc.headers)

    def create_clinic(
        self,
        slug: str,
        name: str,
        pin: str = "4829",
        *,
        capacity: int = 20,
        minutes: int = 12,
    ) -> dict:
        status, data, _ = self.req(
            "POST",
            "/api/clinics",
            body={
                "slug": slug,
                "name": name,
                "doctor": "Dr. Test",
                "hours": "9 AM - 1 PM",
                "username": "reception",
                "displayName": "Front Desk",
                "pin": pin,
                "capacity": capacity,
                "minutesPerPatient": minutes,
            },
        )
        assert status == 201, f"Failed creating clinic {slug}: {status} {data}"
        return data  # type: ignore[return-value]


class TestQueueCareTenantIsolation(_LiveServerMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.start_app()

    def tearDown(self) -> None:
        self.stop_app()

    def test_strict_tenant_isolation_across_db_sessions_bookings_and_links(self) -> None:
        a = self.create_clinic("alpha-care", "Alpha Care Clinic", pin="1928")
        b = self.create_clinic("beta-care", "Beta Care Clinic", pin="5647")

        # Separate SQLite files exist
        self.assertTrue((self.tmpdir / "data" / "clinics" / "alpha-care.sqlite3").is_file())
        self.assertTrue((self.tmpdir / "data" / "clinics" / "beta-care.sqlite3").is_file())

        # Create booking in Alpha
        st, bk_a, _ = self.req(
            "POST",
            "/c/alpha-care/api/bookings",
            body={"name": "Aarav", "phone": "9876543210", "reason": "Follow-up"},
        )
        self.assertEqual(st, 201)
        key_a = bk_a["patientKey"]  # type: ignore[index]

        # Same mobile number can book in Beta because clinics are isolated
        st, bk_b, _ = self.req(
            "POST",
            "/c/beta-care/api/bookings",
            body={"name": "Aarav Beta", "phone": "9876543210", "reason": "General consultation"},
        )
        self.assertEqual(st, 201)

        # Patient key from Alpha returns 404 on Beta
        st, _, _ = self.req("GET", f"/c/beta-care/api/patient/{key_a}")
        self.assertEqual(st, 404)
        st, p_a, _ = self.req("GET", f"/c/alpha-care/api/patient/{key_a}")
        self.assertEqual(st, 200)
        self.assertEqual(p_a["booking"]["name"], "Aarav")  # type: ignore[index]

        # Alpha staff session token cannot access Beta dashboard or settings
        st, _, _ = self.req("GET", "/c/beta-care/api/staff/dashboard", token=a["token"])
        self.assertEqual(st, 401)
        st, _, _ = self.req(
            "POST",
            "/c/beta-care/api/staff/settings",
            token=a["token"],
            body={"name": "Hacked", "doctor": "X", "hours": "1-2", "capacity": 5, "minutesPerPatient": 5},
        )
        self.assertEqual(st, 401)

        # Beta dashboard only shows Beta's booking
        st, dash_b, _ = self.req("GET", "/c/beta-care/api/staff/dashboard", token=b["token"])
        self.assertEqual(st, 200)
        self.assertEqual(len(dash_b["requests"]), 1)  # type: ignore[index]
        self.assertEqual(dash_b["requests"][0]["name"], "Aarav Beta")  # type: ignore[index]

        # Public state never leaks phone numbers or pending request details
        st, pub_a, _ = self.req("GET", "/c/alpha-care/api/public/state")
        self.assertEqual(st, 200)
        self.assertNotIn("9876543210", json.dumps(pub_a))
        self.assertEqual(pub_a["summary"]["pendingCount"], 1)  # type: ignore[index]

        # Reserved or invalid slugs rejected
        st, _, _ = self.req("GET", "/c/api/api/public/state")
        self.assertEqual(st, 404)
        st, _, _ = self.req("GET", "/c/../registry/api/public/state")
        self.assertEqual(st, 404)


class TestQueueCareAuthAndSecurity(_LiveServerMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.start_app(session_ttl=300, login_max_attempts=3)

    def tearDown(self) -> None:
        self.stop_app()

    def test_first_run_setup_pin_strength_and_no_default_pin(self) -> None:
        # Unconfigured clinic database created directly without staff account
        unconf_db = self.tmpdir / "data" / "clinics" / "unconf.sqlite3"
        from queuecare.db import ClinicStore

        store = ClinicStore(slug="unconf", db_path=unconf_db)
        store.initialize_schema(clinic_name="Unconfigured Clinic")
        with self.app.registry._connect() as reg:
            reg.execute(
                "INSERT INTO clinics (slug, name, db_filename, created_at, active) VALUES (?, ?, ?, ?, 1)",
                ("unconf", "Unconfigured Clinic", "unconf.sqlite3", int(time.time())),
            )

        # Common default PINs must fail
        for candidate in ("0000", "1234", "123456", "00000000"):
            st, _, _ = self.req(
                "POST", "/c/unconf/api/staff/login", body={"pin": candidate}
            )
            self.assertEqual(st, 409)

        # Weak or invalid-length PINs rejected during setup
        for bad_pin in ("1111", "1234", "4321", "123", "12345678"):
            self.app.rate_limiter.reset("setup:unconf:127.0.0.1")
            st, _, _ = self.req(
                "POST",
                "/c/unconf/api/staff/setup",
                body={"username": "reception", "displayName": "Desk", "pin": bad_pin},
            )
            self.assertEqual(st, 400, f"Expected 400 for bad PIN {bad_pin!r}")

        # Valid 4-digit setup succeeds once, second setup blocked
        st, setup_res, _ = self.req(
            "POST",
            "/c/unconf/api/staff/setup",
            body={"username": "reception", "displayName": "Desk", "pin": "7391"},
        )
        self.assertEqual(st, 201)
        self.assertTrue(setup_res["token"])  # type: ignore[index]

        st, _, _ = self.req(
            "POST",
            "/c/unconf/api/staff/setup",
            body={"username": "attacker", "displayName": "Bad", "pin": "9283"},
        )
        self.assertEqual(st, 409)

    def test_rate_limiting_logout_change_pin_and_session_expiry(self) -> None:
        c = self.create_clinic("secure-clinic", "Secure Clinic", pin="8374")
        token1 = c["token"]

        # Failed logins trigger 429 after 3 attempts
        for _ in range(3):
            st, _, _ = self.req(
                "POST",
                "/c/secure-clinic/api/staff/login",
                body={"username": "reception", "pin": "9898"},
            )
            self.assertEqual(st, 401)
        st, _, headers = self.req(
            "POST",
            "/c/secure-clinic/api/staff/login",
            body={"username": "reception", "pin": "8374"},
        )
        self.assertEqual(st, 429)
        self.assertIn("Retry-After", headers)

        # Clear limiter for login and sign in cleanly as second session
        self.app.rate_limiter.reset("login:secure-clinic:127.0.0.1")
        st, login2, _ = self.req(
            "POST",
            "/c/secure-clinic/api/staff/login",
            body={"username": "reception", "pin": "8374"},
        )
        self.assertEqual(st, 200)
        token2 = login2["token"]  # type: ignore[index]

        # Change PIN with token2 -> revokes token1, keeps token2
        st, _, _ = self.req(
            "POST",
            "/c/secure-clinic/api/staff/change-pin",
            token=token2,
            body={"currentPin": "8374", "newPin": "2938"},
        )
        self.assertEqual(st, 200)
        st, _, _ = self.req("GET", "/c/secure-clinic/api/staff/dashboard", token=token1)
        self.assertEqual(st, 401)
        st, _, _ = self.req("GET", "/c/secure-clinic/api/staff/dashboard", token=token2)
        self.assertEqual(st, 200)

        # Owner can add reception staff account; reception cannot add another staff account
        st, _, _ = self.req(
            "POST",
            "/c/secure-clinic/api/staff/accounts",
            token=token2,
            body={
                "username": "desk2",
                "displayName": "Evening Desk",
                "pin": "5162",
                "role": "reception",
            },
        )
        self.assertEqual(st, 201)
        st, login_desk2, _ = self.req(
            "POST",
            "/c/secure-clinic/api/staff/login",
            body={"username": "desk2", "pin": "5162"},
        )
        self.assertEqual(st, 200)
        st, _, _ = self.req(
            "POST",
            "/c/secure-clinic/api/staff/accounts",
            token=login_desk2["token"],  # type: ignore[index]
            body={"username": "desk3", "displayName": "X", "pin": "1928"},
        )
        self.assertEqual(st, 403)

        # Logout invalidates token
        st, _, _ = self.req(
            "POST",
            "/c/secure-clinic/api/staff/logout",
            token=login_desk2["token"],  # type: ignore[index]
            body={},
        )
        self.assertEqual(st, 200)
        st, _, _ = self.req(
            "GET",
            "/c/secure-clinic/api/staff/dashboard",
            token=login_desk2["token"],  # type: ignore[index]
        )
        self.assertEqual(st, 401)

        # Force session expiry in DB -> verify_session rejects expired token
        store = self.app.registry.get_clinic_store("secure-clinic")
        with store._write() as conn:
            conn.execute("UPDATE sessions SET expires_at = 1")
        st, _, _ = self.req("GET", "/c/secure-clinic/api/staff/dashboard", token=token2)
        self.assertEqual(st, 401)


class TestBookingValidationAndQueueWorkflow(_LiveServerMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.start_app()
        self.clinic = self.create_clinic("city-clinic", "City Clinic", capacity=2, minutes=15)
        self.token = self.clinic["token"]

    def tearDown(self) -> None:
        self.stop_app()

    def test_indian_mobile_validation_and_capacity_and_duplicates(self) -> None:
        invalid_numbers = [
            "5876543210",
            "09876543210",
            "919876543210",
            "+19876543210",
            "987654321",
            "98765432101",
            "98765abcde",
            "",
        ]
        for phone in invalid_numbers:
            st, _, _ = self.req(
                "POST",
                "/c/city-clinic/api/bookings",
                body={"name": "Riya", "phone": phone, "reason": "Follow-up"},
            )
            self.assertEqual(st, 400, f"Expected 400 for phone {phone!r}")

        # Valid 10-digit and +91 accepted
        st, b1, _ = self.req(
            "POST",
            "/c/city-clinic/api/bookings",
            body={"name": "Riya", "phone": "9876543210", "reason": "Follow-up"},
        )
        self.assertEqual(st, 201)

        # Duplicate mobile today rejected
        st, _, _ = self.req(
            "POST",
            "/c/city-clinic/api/bookings",
            body={"name": "Riya Again", "phone": "+91 98765 43210", "reason": "Other"},
        )
        self.assertEqual(st, 409)

        # Second booking fills capacity=2
        st, b2, _ = self.req(
            "POST",
            "/c/city-clinic/api/bookings",
            body={"name": "Kabir", "phone": "+916789012345", "reason": "General consultation"},
        )
        self.assertEqual(st, 201)

        # Third booking rejected due to capacity=2
        st, _, _ = self.req(
            "POST",
            "/c/city-clinic/api/bookings",
            body={"name": "Meera", "phone": "7123456789", "reason": "Other"},
        )
        self.assertEqual(st, 409)

        # Declining b2 frees a capacity slot
        st, _, _ = self.req(
            "POST",
            f"/c/city-clinic/api/staff/bookings/{b2['id']}/action",
            token=self.token,
            body={"action": "reject"},
        )
        self.assertEqual(st, 200)
        st, _, _ = self.req(
            "POST",
            "/c/city-clinic/api/bookings",
            body={"name": "Meera", "phone": "7123456789", "reason": "Other"},
        )
        self.assertEqual(st, 201)

    def test_approval_queue_transitions_and_patient_tracking(self) -> None:
        _, b1, _ = self.req(
            "POST",
            "/c/city-clinic/api/bookings",
            body={"name": "Patient One", "phone": "9811111111", "reason": "General consultation"},
        )
        _, b2, _ = self.req(
            "POST",
            "/c/city-clinic/api/bookings",
            body={"name": "Patient Two", "phone": "9822222222", "reason": "Follow-up"},
        )

        # Cannot call unconfirmed request
        st, _, _ = self.req(
            "POST",
            f"/c/city-clinic/api/staff/bookings/{b1['id']}/action",
            token=self.token,
            body={"action": "call"},
        )
        self.assertEqual(st, 409)

        # Confirm both
        for bid in (b1["id"], b2["id"]):
            st, res, _ = self.req(
                "POST",
                f"/c/city-clinic/api/staff/bookings/{bid}/action",
                token=self.token,
                body={"action": "confirm"},
            )
            self.assertEqual(st, 200)
            self.assertEqual(res["whatsappDelivery"]["status"], "skipped_unconfigured")  # type: ignore[index]

        # Check patient 2 position & approximate wait
        st, p2_state, _ = self.req("GET", f"/c/city-clinic/api/patient/{b2['patientKey']}")
        self.assertEqual(st, 200)
        self.assertEqual(p2_state["queuePosition"]["aheadCount"], 1)  # type: ignore[index]
        self.assertEqual(p2_state["queuePosition"]["approximateWaitMinutes"], 15)  # type: ignore[index]

        # Call next -> calls patient 1
        st, call1, _ = self.req(
            "POST", "/c/city-clinic/api/staff/queue/call-next", token=self.token, body={}
        )
        self.assertEqual(st, 200)
        self.assertEqual(call1["id"], b1["id"])  # type: ignore[index]

        # Cannot call patient 2 while patient 1 is called
        st, _, _ = self.req(
            "POST",
            f"/c/city-clinic/api/staff/bookings/{b2['id']}/action",
            token=self.token,
            body={"action": "call"},
        )
        self.assertEqual(st, 409)

        # Patient 1 cannot self-cancel once called
        st, _, _ = self.req("POST", f"/c/city-clinic/api/patient/{b1['patientKey']}/cancel", body={})
        self.assertEqual(st, 409)

        # Finish patient 1
        st, done1, _ = self.req(
            "POST",
            f"/c/city-clinic/api/staff/bookings/{b1['id']}/action",
            token=self.token,
            body={"action": "done"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(done1["status"], "done")  # type: ignore[index]

        # Terminal booking rejects further transitions
        st, _, _ = self.req(
            "POST",
            f"/c/city-clinic/api/staff/bookings/{b1['id']}/action",
            token=self.token,
            body={"action": "no_show"},
        )
        self.assertEqual(st, 409)

        # Call patient 2, then mark no_show
        st, _, _ = self.req(
            "POST", "/c/city-clinic/api/staff/queue/call-next", token=self.token, body={}
        )
        self.assertEqual(st, 200)
        st, ns2, _ = self.req(
            "POST",
            f"/c/city-clinic/api/staff/bookings/{b2['id']}/action",
            token=self.token,
            body={"action": "no_show"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(ns2["status"], "no_show")  # type: ignore[index]

        # Patient self-cancellation works while confirmed
        _, b3, _ = self.req(
            "POST",
            "/c/city-clinic/api/bookings",
            body={"name": "Patient Three", "phone": "9833333333", "reason": "Other"},
        )
        st, cancel3, _ = self.req(
            "POST", f"/c/city-clinic/api/patient/{b3['patientKey']}/cancel", body={}
        )
        self.assertEqual(st, 200)
        self.assertEqual(cancel3["status"], "cancelled")  # type: ignore[index]

    def test_settings_pause_clear_audit_and_frontend_routes(self) -> None:
        # HTML routes and static assets
        for path in (
            "/",
            "/new-clinic",
            "/c/city-clinic",
            "/c/city-clinic/reception",
            "/c/city-clinic/manifest.webmanifest",
            "/c/city-clinic/icon.svg",
            "/assets/styles.css",
            "/assets/common.js",
            "/assets/reception.js",
        ):
            st, body, headers = self.req("GET", path)
            self.assertEqual(st, 200, f"Expected 200 for {path}")
            self.assertIn("Content-Security-Policy", headers)
            self.assertEqual(headers.get("X-Frame-Options"), "DENY")

        # Advance queue workflow: walk-in 1 -> advance calls 1 -> walk-in 2 -> advance finishes 1 & calls 2 -> advance finishes 2
        st, w1, _ = self.req(
            "POST",
            "/c/city-clinic/api/staff/bookings",
            token=self.token,
            body={"name": "Adv One", "phone": "9810000001", "reason": "Follow-up", "confirm": True},
        )
        self.assertEqual(st, 201)
        st, w2, _ = self.req(
            "POST",
            "/c/city-clinic/api/staff/bookings",
            token=self.token,
            body={"name": "Adv Two", "phone": "9810000002", "reason": "Other", "confirm": True},
        )
        self.assertEqual(st, 201)
        st, adv1, _ = self.req("POST", "/c/city-clinic/api/staff/queue/advance", token=self.token, body={})
        self.assertEqual(st, 200)
        self.assertEqual(adv1["called"]["id"], w1["id"])  # type: ignore[index]
        st, adv2, _ = self.req("POST", "/c/city-clinic/api/staff/queue/advance", token=self.token, body={})
        self.assertEqual(st, 200)
        self.assertEqual(adv2["finished"]["id"], w1["id"])  # type: ignore[index]
        self.assertEqual(adv2["called"]["id"], w2["id"])  # type: ignore[index]
        st, adv3, _ = self.req("POST", "/c/city-clinic/api/staff/queue/advance", token=self.token, body={})
        self.assertEqual(st, 200)
        self.assertEqual(adv3["finished"]["id"], w2["id"])  # type: ignore[index]
        self.assertIsNone(adv3["called"])  # type: ignore[index]
        st, _, _ = self.req("POST", "/c/city-clinic/api/staff/queue/advance", token=self.token, body={})
        self.assertEqual(st, 404)

        # Unknown clinic and asset traversal return 404
        st, _, _ = self.req("GET", "/c/no-such-clinic")
        self.assertEqual(st, 404)
        st, _, _ = self.req("GET", "/assets/../server.py")
        self.assertEqual(st, 404)

        # Create booking, then pause bookings via settings -> new booking rejected 409
        st, bk, _ = self.req(
            "POST",
            "/c/city-clinic/api/bookings",
            body={"name": "Dev", "phone": "9899999999", "reason": "Follow-up"},
        )
        self.assertEqual(st, 201)

        # Legacy patient route /patient/<key>?clinic=<slug> returns 200 HTML
        st, _, _ = self.req("GET", f"/patient/{bk['patientKey']}?clinic=city-clinic")
        self.assertEqual(st, 200)

        st, _, _ = self.req(
            "POST",
            "/c/city-clinic/api/staff/settings",
            token=self.token,
            body={
                "name": "City Clinic Updated",
                "doctor": "Dr. Updated",
                "hours": "10 AM - 2 PM",
                "whatsapp": "9876543210",
                "capacity": 25,
                "minutesPerPatient": 20,
                "timezone": "Asia/Kolkata",
                "isOpen": False,
            },
        )
        self.assertEqual(st, 200)

        st, _, _ = self.req(
            "POST",
            "/c/city-clinic/api/bookings",
            body={"name": "Blocked", "phone": "9877777777", "reason": "Other"},
        )
        self.assertEqual(st, 409)

        # Clear today's queue cancels active booking and logs audit entry
        st, clr, _ = self.req(
            "POST", "/c/city-clinic/api/staff/queue/clear", token=self.token, body={}
        )
        self.assertEqual(st, 200)
        self.assertEqual(clr["clearedCount"], 1)  # type: ignore[index]

        st, dash, _ = self.req("GET", "/c/city-clinic/api/staff/dashboard", token=self.token)
        self.assertEqual(st, 200)
        actions = [a["action"] for a in dash["auditLog"]]  # type: ignore[index]
        self.assertIn("settings_updated", actions)
        self.assertIn("queue_cleared", actions)

        # Numeric Clinic Code lookup works alongside slug lookup, and codes are always auto-generated uniquely
        code = self.clinic["clinicCode"]
        self.assertRegex(code, r"^\d{6}$")
        st, found, _ = self.req("GET", f"/api/clinics/lookup?q={code}")
        self.assertEqual(st, 200)
        self.assertEqual(found["slug"], "city-clinic")  # type: ignore[index]

        st, second, _ = self.req(
            "POST",
            "/api/clinics",
            body={
                "slug": "second-clinic",
                "name": "Second Clinic",
                "doctor": "Dr. Two",
                "hours": "9-1",
                "pin": "5192",
                "clinicCode": code,
            },
        )
        self.assertEqual(st, 201)
        self.assertRegex(second["clinicCode"], r"^\d{6}$")  # type: ignore[index]
        self.assertNotEqual(second["clinicCode"], code)  # type: ignore[index]

        # Staff walk-in / phone booking requires auth, validates mobile, and can auto-confirm
        st, _, _ = self.req(
            "POST",
            "/c/city-clinic/api/staff/bookings",
            body={"name": "Unauth", "phone": "9812345678", "reason": "Other"},
        )
        self.assertEqual(st, 401)
        st, walkin, _ = self.req(
            "POST",
            "/c/city-clinic/api/staff/bookings",
            token=self.token,
            body={"name": "Suresh", "phone": "9812345678", "reason": "Follow-up", "confirm": True},
        )
        self.assertEqual(st, 201)
        self.assertEqual(walkin["status"], "confirmed")  # type: ignore[index]


class TestWhatsAppIntegration(_LiveServerMixin, unittest.TestCase):
    def tearDown(self) -> None:
        self.stop_app()

    def test_whatsapp_delivery_success_and_error_resilience(self) -> None:
        calls: list[dict] = []
        mode = {"behavior": "ok"}

        def fake_transport(req: Request, timeout: int) -> tuple[int, str]:
            calls.append(
                {
                    "url": req.full_url,
                    "auth": req.headers.get("Authorization"),
                    "body": json.loads(req.data.decode("utf-8")),  # type: ignore[union-attr]
                }
            )
            if mode["behavior"] == "ok":
                return 200, json.dumps({"messages": [{"id": "wamid.test.123"}]})
            if mode["behavior"] == "http_err":
                raise HTTPError(
                    req.full_url,
                    400,
                    "Bad Request",
                    {},  # type: ignore[arg-type]
                    io.BytesIO(
                        json.dumps({"error": {"code": 132001, "message": "Template does not exist"}}).encode()
                    ),
                )
            raise URLError("Connection refused")

        wa_cfg = WhatsAppConfig(token="secret-wa-token", phone_number_id="100200300")
        self.start_app(whatsapp_config=wa_cfg, whatsapp_transport=fake_transport)
        clinic = self.create_clinic("wa-clinic", "WA Clinic")
        token = clinic["token"]

        _, bk, _ = self.req(
            "POST",
            "/c/wa-clinic/api/bookings",
            body={"name": "Ananya", "phone": "9845012345", "reason": "Follow-up"},
        )

        # Confirm triggers Meta API call -> succeeds
        st, res1, _ = self.req(
            "POST",
            f"/c/wa-clinic/api/staff/bookings/{bk['id']}/action",
            token=token,
            body={"action": "confirm"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(res1["whatsappDelivery"]["status"], "sent")  # type: ignore[index]
        self.assertEqual(res1["whatsappDelivery"]["messageId"], "wamid.test.123")  # type: ignore[index]
        self.assertEqual(calls[0]["body"]["to"], "919845012345")
        self.assertEqual(calls[0]["body"]["template"]["name"], "queuecare_confirmed")

        # Call triggers Meta API HTTP 400 -> queue transition still succeeds, error recorded
        mode["behavior"] = "http_err"
        st, res2, _ = self.req(
            "POST",
            f"/c/wa-clinic/api/staff/bookings/{bk['id']}/action",
            token=token,
            body={"action": "call"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(res2["status"], "called")  # type: ignore[index]
        self.assertEqual(res2["whatsappDelivery"]["status"], "failed")  # type: ignore[index]
        self.assertIn("132001", res2["whatsappDelivery"]["errorDetail"])  # type: ignore[index]

        # Dashboard surfaces delivery logs and never exposes WHATSAPP_TOKEN
        st, dash, _ = self.req("GET", "/c/wa-clinic/api/staff/dashboard", token=token)
        self.assertEqual(st, 200)
        self.assertEqual(len(dash["notifications"]), 2)  # type: ignore[index]
        self.assertNotIn("secret-wa-token", json.dumps(dash))


class TestLegacyDatabaseMigration(_LiveServerMixin, unittest.TestCase):
    def tearDown(self) -> None:
        self.stop_app()

    def test_preserves_legacy_clinic_bookings_and_pin_hash(self) -> None:
        tmp_legacy_dir = Path(tempfile.mkdtemp(prefix="queuecare-legacy-"))
        try:
            legacy_path = tmp_legacy_dir / "queuecare.sqlite3"
            salt = secrets.token_bytes(16)
            pin_hash = hashlib.scrypt(b"91827364", salt=salt, n=2**14, r=8, p=1)
            now_ts = int(time.time())
            with sqlite3.connect(legacy_path) as conn:
                conn.execute(
                    "CREATE TABLE config(id INTEGER PRIMARY KEY, name TEXT, doctor TEXT, hours TEXT, whatsapp TEXT, slot_capacity INTEGER, minutes_per_patient INTEGER, timezone TEXT)"
                )
                conn.execute(
                    "INSERT INTO config VALUES(1, 'Legacy Care', 'Dr. Legacy', '9-1', '9876543210', 40, 12, 'local')"
                )
                conn.execute(
                    "CREATE TABLE bookings(id INTEGER PRIMARY KEY, token INTEGER, name TEXT, phone TEXT, reason TEXT, status TEXT, created REAL, day TEXT, patient_key TEXT, updated INTEGER)"
                )
                conn.execute(
                    "INSERT INTO bookings VALUES(1, 1, 'Kushagra', '7903266680', 'Follow-up', 'called', ?, '2026-12-30', 'legacy_key_12345678901234567890123456', ?)",
                    (float(now_ts), now_ts),
                )
                conn.execute("CREATE TABLE auth(id INTEGER PRIMARY KEY, salt BLOB, pin_hash BLOB)")
                conn.execute("INSERT INTO auth VALUES(1, ?, ?)", (salt, pin_hash))
                conn.execute("CREATE TABLE sessions(token_hash TEXT PRIMARY KEY, expires INTEGER, created INTEGER)")
                conn.execute("CREATE TABLE audit(id INTEGER PRIMARY KEY, at INTEGER, action TEXT, booking_id INTEGER, detail TEXT)")

            self.start_app(legacy_db_path=legacy_path)

            # Backup created and legacy file untouched
            self.assertTrue(
                (self.tmpdir / "data" / "backups" / "legacy-queuecare-pre-migration.sqlite3").is_file()
            )
            self.assertTrue(legacy_path.is_file())

            # Migrated clinic accessible at greenfield with preserved PIN and patient link
            st, p_res, _ = self.req(
                "GET",
                "/c/greenfield/api/patient/legacy_key_12345678901234567890123456",
            )
            self.assertEqual(st, 200)
            self.assertEqual(p_res["booking"]["name"], "Kushagra")  # type: ignore[index]

            st, login_res, _ = self.req(
                "POST",
                "/c/greenfield/api/staff/login",
                body={"pin": "91827364"},
            )
            self.assertEqual(st, 200)
            self.assertTrue(login_res["token"])  # type: ignore[index]
        finally:
            shutil.rmtree(tmp_legacy_dir, ignore_errors=True)


class TestHardeningAndOperations(_LiveServerMixin, unittest.TestCase):
    def tearDown(self) -> None:
        self.stop_app()

    def test_invite_gate_persistent_rate_limit_proxy_and_cookies_csrf(self) -> None:
        self.start_app(login_max_attempts=3, setup_key="INVITE-9988", trust_proxy=True)

        # Creation policy exposes inviteRequired without leaking setup_key
        st, pol, _ = self.req("GET", "/api/clinics/creation-policy")
        self.assertEqual(st, 200)
        self.assertTrue(pol["inviteRequired"])  # type: ignore[index]
        self.assertNotIn("INVITE-9988", json.dumps(pol))

        # Clinic creation blocked without valid inviteCode
        st, err, _ = self.req(
            "POST",
            "/api/clinics",
            body={
                "slug": "gated-clinic",
                "name": "Gated Clinic",
                "doctor": "Dr. Gate",
                "hours": "9:00 AM – 1:00 PM",
                "pin": "4829",
            },
        )
        self.assertEqual(st, 403)
        self.assertEqual(err["errorCode"], "ERR_INVITE_REQUIRED")  # type: ignore[index]

        # Valid inviteCode succeeds and sets HttpOnly SameSite=Strict cookie scoped to /c/gated-clinic
        st, created, headers = self.req(
            "POST",
            "/api/clinics",
            body={
                "inviteCode": "INVITE-9988",
                "slug": "gated-clinic",
                "name": "Gated Clinic",
                "doctor": "Dr. Gate",
                "hours": "9:00 AM – 1:00 PM",
                "pin": "4829",
            },
        )
        self.assertEqual(st, 201)
        cookie_hdr = headers.get("Set-Cookie", "")
        self.assertIn("HttpOnly", cookie_hdr)
        self.assertIn("SameSite=Strict", cookie_hdr)
        self.assertIn("Path=/c/gated-clinic", cookie_hdr)
        cookie_pair = cookie_hdr.split(";", 1)[0]

        # Cookie GET works; cookie POST without CSRF header fails 401; with X-Requested-With works
        st, _, _ = self.req(
            "GET",
            "/c/gated-clinic/api/staff/dashboard",
            extra_headers={"Cookie": cookie_pair},
        )
        self.assertEqual(st, 200)

        st, csrf_err, _ = self.req(
            "POST",
            "/c/gated-clinic/api/staff/queue/clear",
            body={},
            extra_headers={"Cookie": cookie_pair},
        )
        self.assertEqual(st, 401)
        self.assertEqual(csrf_err["errorCode"], "ERR_CSRF")  # type: ignore[index]

        st, _, _ = self.req(
            "POST",
            "/c/gated-clinic/api/staff/queue/clear",
            body={},
            extra_headers={"Cookie": cookie_pair, "X-Requested-With": "QueueCare"},
        )
        self.assertEqual(st, 200)

        # Trigger persistent lockout from proxy IP 203.0.113.10
        for _ in range(3):
            st, _, _ = self.req(
                "POST",
                "/c/gated-clinic/api/staff/login",
                body={"pin": "9797"},
                extra_headers={"X-Forwarded-For": "203.0.113.10"},
            )
            self.assertEqual(st, 401)
        st, _, _ = self.req(
            "POST",
            "/c/gated-clinic/api/staff/login",
            body={"pin": "4829"},
            extra_headers={"X-Forwarded-For": "203.0.113.10"},
        )
        self.assertEqual(st, 429)

        # Restart server on same tmpdir -> lockout MUST persist in SQLite!
        saved_dir = self.tmpdir
        self.server.shutdown()
        self.server.server_close()
        self.start_app(
            login_max_attempts=3,
            setup_key="INVITE-9988",
            trust_proxy=True,
            reuse_tmpdir=saved_dir,
        )
        st, _, _ = self.req(
            "POST",
            "/c/gated-clinic/api/staff/login",
            body={"pin": "4829"},
            extra_headers={"X-Forwarded-For": "203.0.113.10"},
        )
        self.assertEqual(st, 429)

        # Different proxy IP is NOT locked out
        st, _, _ = self.req(
            "POST",
            "/c/gated-clinic/api/staff/login",
            body={"pin": "4829"},
            extra_headers={"X-Forwarded-For": "198.51.100.22"},
        )
        self.assertEqual(st, 200)

    def test_shifts_stale_cleanup_csv_injection_backup_and_qr(self) -> None:
        self.start_app()
        c = self.create_clinic("rural-clinic", "Rural Care", pin="6291")
        token = c["token"]

        # Shift booking + formula injection test in patient name
        st, bk, _ = self.req(
            "POST",
            "/c/rural-clinic/api/bookings",
            body={"name": "=CMD()", "phone": "9811223344", "reason": "Follow-up", "shift": "evening"},
        )
        self.assertEqual(st, 201)
        self.assertEqual(bk["shift"], "evening")  # type: ignore[index]

        # Insert a stale yesterday active booking directly and verify auto-closure
        store = self.app.registry.get_clinic_store("rural-clinic")
        with store._write() as conn:
            conn.execute(
                """
                INSERT INTO bookings (token, name, phone, reason, status, day, shift, patient_key, created_at, updated_at)
                VALUES (99, 'Old Stale', '+919800000000', 'Other', 'requested', '2020-01-01', 'all', 'stale_key_1234567890123456789012345678', 1577836800, 1577836800)
                """
            )
        st, dash, _ = self.req("GET", "/c/rural-clinic/api/staff/dashboard", token=token)
        self.assertEqual(st, 200)
        with store._read() as conn:
            stale_row = conn.execute(
                "SELECT status, notes FROM bookings WHERE day = '2020-01-01'"
            ).fetchone()
        self.assertEqual(stale_row["status"], "cancelled")
        self.assertIn("Auto-closed", stale_row["notes"])

        # CSV export escapes formula prefixes safely
        st, csv_text, hdrs = self.req("GET", "/c/rural-clinic/api/staff/export.csv", token=token)
        self.assertEqual(st, 200)
        self.assertIn("attachment;", hdrs.get("Content-Disposition", ""))
        self.assertIn("'=CMD()", csv_text)  # type: ignore[arg-type]

        # Owner SQLite backup download returns valid SQLite 3 database bytes
        st, snap, _ = self.req("GET", "/c/rural-clinic/api/staff/backup.sqlite3", token=token)
        self.assertEqual(st, 200)
        self.assertTrue(bytes(snap).startswith(b"SQLite format 3\x00"))  # type: ignore[arg-type]

        # QR SVG & Printable Poster routes work
        st, qr_svg, _ = self.req("GET", "/c/rural-clinic/qr.svg")
        self.assertEqual(st, 200)
        self.assertIn("<svg", qr_svg)  # type: ignore[arg-type]
        self.assertIn("<rect", qr_svg)  # type: ignore[arg-type]

        st, poster_html, _ = self.req("GET", "/c/rural-clinic/poster")
        self.assertEqual(st, 200)
        self.assertIn("Print QR Poster", poster_html)  # type: ignore[arg-type]

        st, tv_html, _ = self.req("GET", "/c/rural-clinic/display")
        self.assertEqual(st, 200)
        self.assertIn("NOW SERVING", tv_html)  # type: ignore[arg-type]


class TestAdvancedFeatures(_LiveServerMixin, unittest.TestCase):
    def tearDown(self) -> None:
        self.stop_app()

    def test_multiday_holidays_shift_waits_fees_sse_sms_and_backup_script(self) -> None:
        from datetime import date, timedelta

        sms_calls: list[dict] = []

        def fake_sms(req: Request, timeout: int) -> tuple[int, str]:
            sms_calls.append(json.loads(req.data.decode("utf-8")))  # type: ignore[union-attr]
            return 200, json.dumps({"id": "sms-msg-1"})

        self.start_app(
            sms_config=SmsConfig(webhook_url="https://sms.example.test/send", api_key="sms-key"),
            sms_transport=fake_sms,
        )
        c = self.create_clinic("adv-clinic", "Advance Clinic", pin="7482", minutes=10)
        token = c["token"]

        st, pub, _ = self.req("GET", "/c/adv-clinic/api/public/state")
        self.assertEqual(st, 200)
        today_str = str(pub["today"])  # type: ignore[index]
        tomorrow_str = (date.fromisoformat(today_str) + timedelta(days=1)).isoformat()
        too_far_str = (date.fromisoformat(today_str) + timedelta(days=10)).isoformat()

        # Out-of-range date rejected
        st, err, _ = self.req(
            "POST",
            "/c/adv-clinic/api/bookings",
            body={"name": "Too Far", "phone": "9811110000", "day": too_far_str},
        )
        self.assertEqual(st, 400)
        self.assertEqual(err["errorCode"], "ERR_DATE_OUT_OF_RANGE")  # type: ignore[index]

        # Holiday blocks tomorrow booking, removing holiday allows it
        st, _, _ = self.req(
            "POST",
            "/c/adv-clinic/api/staff/holidays",
            token=token,
            body={"action": "add", "day": tomorrow_str, "reason": "Doctor on leave"},
        )
        self.assertEqual(st, 201)
        st, h_err, _ = self.req(
            "POST",
            "/c/adv-clinic/api/bookings",
            body={"name": "Tomorrow Patient", "phone": "9811110001", "day": tomorrow_str},
        )
        self.assertEqual(st, 409)
        self.assertEqual(h_err["errorCode"], "ERR_CLINIC_HOLIDAY")  # type: ignore[index]

        st, _, _ = self.req(
            "POST",
            "/c/adv-clinic/api/staff/holidays",
            token=token,
            body={"action": "remove", "day": tomorrow_str},
        )
        self.assertEqual(st, 200)

        st, tom_bk, _ = self.req(
            "POST",
            "/c/adv-clinic/api/bookings",
            body={"name": "Tomorrow Patient", "phone": "9811110001", "day": tomorrow_str},
        )
        self.assertEqual(st, 201)
        # Staff can confirm tomorrow's request, but cannot call tomorrow's booking today
        st, _, _ = self.req(
            "POST",
            f"/c/adv-clinic/api/staff/bookings/{tom_bk['id']}/action",
            token=token,
            body={"action": "confirm"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(len(sms_calls), 1)
        self.assertEqual(sms_calls[0]["to"], "+919811110001")

        st, wrong_day_err, _ = self.req(
            "POST",
            f"/c/adv-clinic/api/staff/bookings/{tom_bk['id']}/action",
            token=token,
            body={"action": "call"},
        )
        self.assertEqual(st, 409)
        self.assertEqual(wrong_day_err["errorCode"], "ERR_WRONG_DAY")  # type: ignore[index]

        # Shift-scoped wait estimates: 2 morning confirmed, 1 evening confirmed -> evening patient has 0 ahead!
        _, m1, _ = self.req(
            "POST",
            "/c/adv-clinic/api/staff/bookings",
            token=token,
            body={"name": "M1", "phone": "9820000001", "shift": "morning", "confirm": True},
        )
        _, m2, _ = self.req(
            "POST",
            "/c/adv-clinic/api/staff/bookings",
            token=token,
            body={"name": "M2", "phone": "9820000002", "shift": "morning", "confirm": True},
        )
        _, e1, _ = self.req(
            "POST",
            "/c/adv-clinic/api/staff/bookings",
            token=token,
            body={"name": "E1", "phone": "9820000003", "shift": "evening", "confirm": True},
        )
        st, e1_view, _ = self.req("GET", f"/c/adv-clinic/api/patient/{e1['patientKey']}")
        self.assertEqual(st, 200)
        self.assertEqual(e1_view["queuePosition"]["aheadCount"], 0)  # type: ignore[index]
        st, m2_view, _ = self.req("GET", f"/c/adv-clinic/api/patient/{m2['patientKey']}")
        self.assertEqual(st, 200)
        self.assertEqual(m2_view["queuePosition"]["aheadCount"], 1)  # type: ignore[index]

        # Update fee status & note -> visible in CSV export
        st, _, _ = self.req(
            "POST",
            f"/c/adv-clinic/api/staff/bookings/{m1['id']}/details",
            token=token,
            body={"feeStatus": "paid", "note": "Review in 5 days"},
        )
        self.assertEqual(st, 200)
        st, csv_out, _ = self.req("GET", "/c/adv-clinic/api/staff/export.csv", token=token)
        self.assertEqual(st, 200)
        self.assertIn("paid", csv_out)  # type: ignore[arg-type]
        self.assertIn("Review in 5 days", csv_out)  # type: ignore[arg-type]

        # SSE stream pushes update immediately when booking is created
        with urlopen(self.base_url + "/c/adv-clinic/api/events", timeout=5) as sse_resp:
            first_line = sse_resp.readline().decode("utf-8")
            self.assertIn("event: ready", first_line)
            sse_resp.readline()  # data: {}
            sse_resp.readline()  # blank line
            st, _, _ = self.req(
                "POST",
                "/c/adv-clinic/api/bookings",
                body={"name": "Live Push", "phone": "9830000001"},
            )
            self.assertEqual(st, 201)
            evt_line = sse_resp.readline().decode("utf-8")
            self.assertIn("event: update", evt_line)

        # Automated backup script creates verified snapshot & prunes old backups
        from scripts.backup_clinics import run_backup

        backups_out = self.tmpdir / "scheduled_backups"
        snap_dir = run_backup(self.tmpdir / "data", backups_out, keep=2)
        self.assertTrue((snap_dir / "registry.sqlite3").is_file())
        self.assertTrue((snap_dir / "clinics" / "adv-clinic.sqlite3").is_file())


if __name__ == "__main__":
    unittest.main()
