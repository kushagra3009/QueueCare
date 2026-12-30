"""Real headless Chrome E2E browser tests via Chrome DevTools Protocol (CDP)."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from urllib.request import urlopen

import websocket

from queuecare.app import QueueCareApplication
from queuecare.config import AppConfig, WhatsAppConfig

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CHROME_CANDIDATES = (
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
)


def _find_browser() -> Path | None:
    for p in CHROME_CANDIDATES:
        if p.is_file():
            return p
    return None


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _CdpClient:
    """Minimal synchronous CDP WebSocket client for headless browser testing."""

    def __init__(self, ws_url: str) -> None:
        self.ws = websocket.create_connection(ws_url, timeout=10)
        self._id = 0
        self.exceptions: list[str] = []

    def close(self) -> None:
        try:
            self.ws.close()
        except Exception:
            pass

    def call(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        req_id = self._id
        self.ws.send(json.dumps({"id": req_id, "method": method, "params": params or {}}))
        deadline = time.time() + 10
        while time.time() < deadline:
            raw = self.ws.recv()
            msg = json.loads(raw)
            if msg.get("method") == "Runtime.exceptionThrown":
                details = msg.get("params", {}).get("exceptionDetails", {})
                self.exceptions.append(details.get("text") or json.dumps(details))
            if msg.get("id") == req_id:
                if "error" in msg:
                    raise RuntimeError(f"CDP error on {method}: {msg['error']}")
                return msg.get("result", {})
        raise TimeoutError(f"Timed out waiting for CDP {method}")

    def eval_js(self, expr: str):
        res = self.call(
            "Runtime.evaluate",
            {"expression": expr, "returnByValue": True, "awaitPromise": True},
        )
        if "exceptionDetails" in res:
            raise AssertionError(f"JS evaluation error: {res['exceptionDetails']}")
        return res.get("result", {}).get("value")

    def wait_for(self, predicate_js: str, timeout: float = 6.0) -> None:
        end = time.time() + timeout
        while time.time() < end:
            if self.eval_js(predicate_js):
                return
            time.sleep(0.1)
        raise AssertionError(f"Timed out waiting for condition: {predicate_js}")

    def navigate(self, url: str) -> None:
        self.call("Page.navigate", {"url": url})
        self.wait_for("document.readyState === 'complete'")


@unittest.skipUnless(_find_browser() is not None, "Chrome/Edge executable not installed")
class TestBrowserE2E(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = Path(tempfile.mkdtemp(prefix="queuecare-e2e-"))
        data_dir = self.tmpdir / "data"
        cfg = AppConfig(
            root_dir=PROJECT_ROOT,
            data_dir=data_dir,
            registry_path=data_dir / "registry.sqlite3",
            clinics_dir=data_dir / "clinics",
            legacy_db_path=None,
            host="127.0.0.1",
            port=0,
            session_ttl_seconds=3600,
            rate_limit_window_seconds=300,
            login_max_attempts=5,
            clinic_login_max_attempts=20,
            clinic_create_max_attempts=20,
            booking_max_attempts=50,
            default_timezone="Asia/Kolkata",
            whatsapp=WhatsAppConfig(token="", phone_number_id=""),
        )
        self.app = QueueCareApplication(cfg)
        self.server = self.app.create_server("127.0.0.1", 0)
        port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{port}"
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()

        browser_exe = _find_browser()
        assert browser_exe is not None
        self.chrome_profile = self.tmpdir / "chrome-profile"
        self.chrome_profile.mkdir(parents=True, exist_ok=True)
        cdp_port = _free_port()
        self.chrome_proc = subprocess.Popen(
            [
                str(browser_exe),
                "--headless=new",
                "--disable-gpu",
                "--no-sandbox",
                f"--remote-debugging-port={cdp_port}",
                f"--user-data-dir={self.chrome_profile}",
                "about:blank",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        ws_url = ""
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                targets = json.loads(urlopen(f"http://127.0.0.1:{cdp_port}/json/list", timeout=1).read())
                page_targets = [t for t in targets if t.get("type") == "page"]
                if page_targets:
                    ws_url = page_targets[0]["webSocketDebuggerUrl"]
                    break
            except Exception:
                time.sleep(0.15)
        if not ws_url:
            raise RuntimeError("Headless browser failed to start CDP.")
        self.cdp = _CdpClient(ws_url)
        self.cdp.call("Page.enable")
        self.cdp.call("Runtime.enable")

    def tearDown(self) -> None:
        if getattr(self, "cdp", None):
            self.cdp.close()
        if getattr(self, "chrome_proc", None):
            self.chrome_proc.terminate()
            try:
                self.chrome_proc.wait(timeout=5)
            except Exception:
                self.chrome_proc.kill()
        if getattr(self, "server", None):
            self.server.shutdown()
            self.server.server_close()
        if getattr(self, "tmpdir", None) and self.tmpdir.exists():
            shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_full_clinic_creation_patient_booking_hindi_reception_and_poster(self) -> None:
        # 1. Create clinic via /new-clinic using hours dropdown + evening toggle + 4-digit PIN
        self.cdp.navigate(f"{self.base_url}/new-clinic")
        self.cdp.wait_for("!!document.querySelector('#cHoursPicker .h-start1')")
        self.cdp.eval_js(
            """
            (() => {
              document.getElementById('cName').value = 'Village Care Clinic';
              document.getElementById('cName').dispatchEvent(new Event('input'));
              document.getElementById('cDoctor').value = 'Dr. Meera Devi';
              document.querySelector('#cHoursPicker .h-slot2-toggle').click();
              document.getElementById('cPin').value = '4829';
              document.getElementById('cPinConfirm').value = '4829';
              document.getElementById('createClinicForm').requestSubmit();
            })()
            """
        )
        # Should redirect into /c/village-care-clinic/reception with HttpOnly cookie unlocked!
        self.cdp.wait_for("location.pathname === '/c/village-care-clinic/reception'")
        self.cdp.wait_for("!document.getElementById('workspaceSection').classList.contains('hidden')")
        # HttpOnly cookie is hidden from JS document.cookie
        self.assertEqual(self.cdp.eval_js("document.cookie"), "")

        # 2. Switch to Patient Booking page at mobile viewport (375x812), check overflow & Hindi toggle
        self.cdp.call(
            "Emulation.setDeviceMetricsOverride",
            {"width": 375, "height": 812, "deviceScaleFactor": 2, "mobile": True},
        )
        self.cdp.navigate(f"{self.base_url}/c/village-care-clinic")
        self.cdp.wait_for("document.getElementById('clinicName').textContent === 'Village Care Clinic'")
        self.assertTrue(
            self.cdp.eval_js("document.documentElement.scrollWidth <= window.innerWidth"),
            "Mobile booking page should not overflow horizontally",
        )
        # Two shifts must reveal the shift selector
        self.assertFalse(self.cdp.eval_js("document.getElementById('shiftField').classList.contains('hidden')"))

        # Toggle Hindi
        self.cdp.eval_js("document.getElementById('langToggleBtn').click()")
        self.assertEqual(
            self.cdp.eval_js("document.getElementById('formHeading').textContent"),
            "अपना टोकन बुक करें",
        )

        # Submit patient booking
        self.cdp.eval_js(
            """
            (() => {
              document.getElementById('patientName').value = 'Ramesh Kumar';
              const ph = document.getElementById('patientPhone');
              ph.value = '9876543210';
              ph.dispatchEvent(new Event('input'));
              document.getElementById('patientShift').value = 'evening';
              document.getElementById('bookingForm').requestSubmit();
            })()
            """
        )
        self.cdp.wait_for("!document.getElementById('bookingResult').classList.contains('hidden')")
        self.assertIn("01", self.cdp.eval_js("document.getElementById('bookingResult').textContent"))

        # Reload page -> saved device booking recovery banner appears automatically
        self.cdp.navigate(f"{self.base_url}/c/village-care-clinic")
        self.cdp.wait_for("!document.getElementById('savedDeviceBooking').classList.contains('hidden')")

        # 3. Back to Reception Console: open + New token modal, issue walk-in, approve request, click Next ▶
        self.cdp.navigate(f"{self.base_url}/c/village-care-clinic/reception")
        self.cdp.wait_for("document.querySelectorAll('#requestsList .person').length === 1")

        # Confirm online patient request
        self.cdp.eval_js("document.querySelector('#requestsList button[data-act=\"confirm\"]').click()")
        self.cdp.wait_for("document.querySelectorAll('#confirmedList .person').length === 1")

        # Open + New token modal & add walk-in patient
        self.cdp.eval_js("document.getElementById('openNewTokenBtn').click()")
        self.cdp.wait_for("document.getElementById('newTokenModal').classList.contains('show')")
        self.cdp.eval_js(
            """
            (() => {
              document.getElementById('wName').value = 'Sunita Devi';
              const wp = document.getElementById('wPhone');
              wp.value = '9812345678';
              wp.dispatchEvent(new Event('input'));
              document.getElementById('walkinForm').requestSubmit();
            })()
            """
        )
        self.cdp.wait_for("document.querySelectorAll('#confirmedList .person').length === 2")

        # Click Next ▶ -> NOW SERVING ring becomes 1
        self.cdp.eval_js("document.getElementById('nextPatientBtn').click()")
        self.cdp.wait_for("document.getElementById('rCurrentToken').textContent === '1'")

        # 4. Open printable QR poster -> image loads cleanly
        self.cdp.navigate(f"{self.base_url}/c/village-care-clinic/poster")
        self.cdp.wait_for(
            "document.getElementById('posterClinicName').textContent === 'Village Care Clinic' && "
            "document.getElementById('posterQrImg').complete && "
            "document.getElementById('posterQrImg').naturalWidth > 0"
        )

        # 5. Open Waiting Room TV Display -> shows Now Serving 1, QR image, and sound toggle works
        self.cdp.navigate(f"{self.base_url}/c/village-care-clinic/display")
        self.cdp.wait_for(
            "document.getElementById('tvClinicName').textContent === 'Village Care Clinic' && "
            "document.getElementById('tvToken').textContent === '1' && "
            "document.getElementById('tvQrImg').complete && "
            "document.getElementById('tvQrImg').naturalWidth > 0"
        )
        self.cdp.eval_js("document.getElementById('soundToggleBtn').click()")

        # Ensure zero uncaught JS exceptions
        self.assertEqual(self.cdp.exceptions, [])


if __name__ == "__main__":
    unittest.main()
