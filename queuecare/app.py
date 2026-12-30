"""HTTP router, security headers, persistent rate limiting, cookies, and API endpoints."""

from __future__ import annotations

import hmac
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import queue as queue_mod
import re
import traceback
from typing import Any
from urllib.parse import parse_qs, urlparse

from .config import AppConfig
from .db import (
    AuthError,
    ClinicStore,
    ConflictError,
    NotFoundError,
    RegistryStore,
    StoreError,
)
from .events import ClinicEventBroker
from .pg_db import PgRateLimiter, PgRegistryStore
from .qr import render_qr_svg
from .security import SlidingWindowRateLimiter
from .sms import SmsClient
from .validation import (
    ValidationError,
    clean_text,
    normalize_indian_mobile,
    validate_fee_status,
    validate_int_range,
    validate_optional_clinic_whatsapp,
    validate_patient_key,
    validate_pin,
    validate_reason,
    validate_shift,
    validate_timezone,
    validate_username,
)
from .whatsapp import WhatsAppClient

MAX_BODY_BYTES = 32_768

CSP_HEADER = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "manifest-src 'self'; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self'"
)

ASSET_MIME_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".webmanifest": "application/manifest+json; charset=utf-8",
}


class QueueCareHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, RequestHandlerClass, *, on_close=None) -> None:
        self._on_close = on_close
        super().__init__(server_address, RequestHandlerClass)

    def server_close(self) -> None:
        if self._on_close:
            try:
                self._on_close()
            except Exception:
                pass
        super().server_close()


class QueueCareApplication:
    """Self-contained QueueCare HTTP application."""

    def __init__(
        self,
        config: AppConfig,
        *,
        whatsapp_client: WhatsAppClient | None = None,
        sms_client: SmsClient | None = None,
        registry: object | None = None,
        rate_limiter: object | None = None,
    ) -> None:
        self.config = config
        self.static_dir = (config.root_dir / "static").resolve()
        if registry is not None:
            self.registry = registry  # type: ignore[assignment]
        elif config.database_url:
            self.registry = PgRegistryStore(
                dsn=config.database_url,
                session_ttl_seconds=config.session_ttl_seconds,
                default_timezone=config.default_timezone,
            )
        else:
            self.registry = RegistryStore(
                registry_path=config.registry_path,
                clinics_dir=config.clinics_dir,
                data_dir=config.data_dir,
                legacy_db_path=config.legacy_db_path,
                session_ttl_seconds=config.session_ttl_seconds,
                default_timezone=config.default_timezone,
            )
        self.registry.initialize()
        self.whatsapp = whatsapp_client or WhatsAppClient(config.whatsapp)
        self.sms = sms_client or SmsClient(config.sms)
        self.events = ClinicEventBroker()
        if rate_limiter is not None:
            self.rate_limiter = rate_limiter  # type: ignore[assignment]
        elif config.database_url:
            self.rate_limiter = PgRateLimiter(
                config.database_url,
                config.rate_limit_window_seconds,
            )
        else:
            self.rate_limiter = SlidingWindowRateLimiter(
                config.rate_limit_window_seconds, db_path=config.registry_path
            )

    def make_handler(self) -> type[BaseHTTPRequestHandler]:
        app = self

        class QueueCareHandler(BaseHTTPRequestHandler):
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
                app.handle_request(self, "GET")

            def do_POST(self) -> None:
                app.handle_request(self, "POST")

        return QueueCareHandler

    def create_server(self, host: str | None = None, port: int | None = None) -> ThreadingHTTPServer:
        bind_host = self.config.host if host is None else host
        bind_port = self.config.port if port is None else port
        return QueueCareHTTPServer(
            (bind_host, bind_port),
            self.make_handler(),
            on_close=self.events.close_all,
        )

    def handle_request(self, handler: BaseHTTPRequestHandler, method: str) -> None:
        parsed = urlparse(handler.path)
        path = parsed.path or "/"
        query = parse_qs(parsed.query)

        try:
            if method == "GET":
                self._route_get(handler, path, query)
            elif method == "POST":
                self._route_post(handler, path)
            else:
                self._send_json(
                    handler, 405, {"error": "Method not allowed.", "errorCode": "ERR_METHOD"}
                )
        except ValidationError as exc:
            self._send_json(handler, 400, {"error": str(exc), "errorCode": exc.error_code})
        except AuthError as exc:
            self._send_json(handler, 401, {"error": str(exc), "errorCode": exc.error_code})
        except NotFoundError as exc:
            if path.startswith("/api/") or "/api/" in path:
                self._send_json(handler, 404, {"error": str(exc), "errorCode": exc.error_code})
            else:
                self._send_not_found_html(handler, str(exc))
        except ConflictError as exc:
            self._send_json(handler, 409, {"error": str(exc), "errorCode": exc.error_code})
        except StoreError as exc:
            self._send_json(
                handler, exc.status_code, {"error": str(exc), "errorCode": exc.error_code}
            )
        except Exception:
            traceback.print_exc()
            self._send_json(
                handler,
                500,
                {"error": "Unexpected internal server error.", "errorCode": "ERR_INTERNAL"},
            )

    def _route_get(
        self,
        handler: BaseHTTPRequestHandler,
        path: str,
        query: dict[str, list[str]],
    ) -> None:
        if path in ("/", "/index.html"):
            return self._send_static(handler, "index.html", "text/html; charset=utf-8")
        if path in ("/new-clinic", "/new-clinic.html"):
            return self._send_static(handler, "new-clinic.html", "text/html; charset=utf-8")
        if path == "/sw.js":
            return self._send_asset(
                handler,
                "sw.js",
                cache_control="no-cache",
                extra_headers={"Service-Worker-Allowed": "/"},
            )
        if path.startswith("/assets/"):
            rel = path.removeprefix("/assets/")
            return self._send_asset(handler, rel)
        if path == "/api/health":
            return self._send_json(
                handler,
                200,
                {
                    "ok": True,
                    "service": "QueueCare",
                    "whatsappConfigured": self.whatsapp.is_configured,
                    "smsConfigured": self.sms.is_configured,
                    "inviteRequired": bool(self.config.setup_key),
                    "sseEnabled": self.config.sse_enabled,
                },
            )
        if path == "/api/clinics/creation-policy":
            return self._send_json(
                handler, 200, {"inviteRequired": bool(self.config.setup_key)}
            )
        if path == "/api/clinics/default":
            return self._send_json(
                handler, 200, {"clinic": self.registry.list_default_hint()}
            )
        if path == "/api/clinics/lookup":
            query_raw = (query.get("q") or query.get("slug") or [""])[0]
            info = self.registry.lookup_clinic(query_raw)
            if not info:
                raise NotFoundError(
                    "No active clinic found for that Clinic Code or link.",
                    "ERR_CLINIC_NOT_FOUND",
                )
            return self._send_json(handler, 200, info)

        # Backwards-compatible patient status link: /patient/<key>?clinic=<slug>
        m_legacy_patient = re.fullmatch(r"/patient/([A-Za-z0-9_-]{30,80})", path)
        if m_legacy_patient:
            slug_raw = (query.get("clinic") or ["greenfield"])[0]
            self.registry.get_clinic_store(slug_raw)
            return self._send_static(handler, "patient.html", "text/html; charset=utf-8")

        # Clinic-scoped PWA manifest & monogram icon & QR SVG
        m_manifest = re.fullmatch(r"/c/([^/]+)/manifest\.webmanifest", path)
        if m_manifest:
            store = self.registry.get_clinic_store(m_manifest.group(1))
            meta = store.get_clinic_meta()
            clinic_name = str(meta["name"])
            manifest = {
                "name": clinic_name,
                "short_name": clinic_name[:18],
                "start_url": f"/c/{store.slug}",
                "scope": f"/c/{store.slug}",
                "display": "standalone",
                "background_color": "#eff4f4",
                "theme_color": "#0e7c7b",
                "icons": [
                    {
                        "src": f"/c/{store.slug}/icon.svg",
                        "sizes": "any",
                        "type": "image/svg+xml",
                        "purpose": "any maskable",
                    }
                ],
            }
            return self._send_bytes(
                handler,
                200,
                json.dumps(manifest, ensure_ascii=False).encode("utf-8"),
                "application/manifest+json; charset=utf-8",
                cache_control="public, max-age=3600",
            )

        m_icon = re.fullmatch(r"/c/([^/]+)/icon\.svg", path)
        if m_icon:
            store = self.registry.get_clinic_store(m_icon.group(1))
            meta = store.get_clinic_meta()
            clinic_name = str(meta["name"])
            letter = re.sub(r"[^A-Za-z0-9]", "", clinic_name)[:1].upper() or "Q"
            svg = (
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">'
                '<rect width="128" height="128" rx="28" fill="#0e7c7b"/>'
                f'<text x="64" y="84" text-anchor="middle" fill="#ffffff" '
                'font-family="system-ui, sans-serif" font-size="68" font-weight="800">'
                f"{letter}</text></svg>"
            )
            return self._send_bytes(
                handler, 200, svg.encode("utf-8"), "image/svg+xml", cache_control="public, max-age=3600"
            )

        m_qr = re.fullmatch(r"/c/([^/]+)/qr\.svg", path)
        if m_qr:
            store = self.registry.get_clinic_store(m_qr.group(1))
            target_url = self._clinic_public_url(handler, store.slug)
            svg = render_qr_svg(target_url)
            return self._send_bytes(
                handler, 200, svg.encode("utf-8"), "image/svg+xml", cache_control="public, max-age=300"
            )

        # Clinic-scoped HTML pages
        m_clinic = re.fullmatch(r"/c/([^/]+)/?", path)
        if m_clinic:
            self.registry.get_clinic_store(m_clinic.group(1))
            return self._send_static(handler, "clinic.html", "text/html; charset=utf-8")

        m_reception = re.fullmatch(r"/c/([^/]+)/reception/?", path)
        if m_reception:
            self.registry.get_clinic_store(m_reception.group(1))
            return self._send_static(handler, "reception.html", "text/html; charset=utf-8")

        m_poster = re.fullmatch(r"/c/([^/]+)/poster/?", path)
        if m_poster:
            self.registry.get_clinic_store(m_poster.group(1))
            return self._send_static(handler, "poster.html", "text/html; charset=utf-8")

        m_display = re.fullmatch(r"/c/([^/]+)/display/?", path)
        if m_display:
            self.registry.get_clinic_store(m_display.group(1))
            return self._send_static(handler, "display.html", "text/html; charset=utf-8")

        m_patient = re.fullmatch(r"/c/([^/]+)/patient/([A-Za-z0-9_-]{30,80})/?", path)
        if m_patient:
            self.registry.get_clinic_store(m_patient.group(1))
            return self._send_static(handler, "patient.html", "text/html; charset=utf-8")

        # Clinic-scoped GET APIs
        m_api = re.fullmatch(r"/c/([^/]+)/api(/.*)", path)
        if m_api:
            store = self.registry.get_clinic_store(m_api.group(1))
            subpath = m_api.group(2)
            return self._handle_clinic_get(handler, store, subpath, query)

        if path.startswith("/api/"):
            raise NotFoundError("API endpoint not found.", "ERR_NOT_FOUND")
        raise NotFoundError("Page not found.", "ERR_NOT_FOUND")

    def _route_post(self, handler: BaseHTTPRequestHandler, path: str) -> None:
        if path == "/api/clinics":
            ip = self._client_ip(handler)
            allowed, retry_after = self.rate_limiter.check_and_record(
                f"create-clinic:{ip}", max_attempts=self.config.clinic_create_max_attempts
            )
            if not allowed:
                return self._send_rate_limited(
                    handler,
                    "Too many clinic creation attempts. Try again later.",
                    retry_after,
                )
            data = self._read_json(handler)
            if self.config.setup_key:
                provided = str(data.get("inviteCode") or "").strip()
                if not provided or not hmac.compare_digest(provided, self.config.setup_key):
                    return self._send_json(
                        handler,
                        403,
                        {
                            "error": "Valid clinic registration invite code is required.",
                            "errorCode": "ERR_INVITE_REQUIRED",
                        },
                    )
            clinic_name = clean_text(data.get("name"), "Clinic name", min_len=2, max_len=80)
            doctor = clean_text(
                data.get("doctor") or "Clinic team", "Doctor / service", min_len=2, max_len=100
            )
            hours = clean_text(
                data.get("hours") or "9:00 AM – 1:00 PM",
                "Opening hours",
                min_len=2,
                max_len=80,
            )
            whatsapp = validate_optional_clinic_whatsapp(data.get("whatsapp", ""))
            capacity = validate_int_range(
                data.get("capacity", 50), "Daily capacity", minimum=1, maximum=500
            )
            minutes = validate_int_range(
                data.get("minutesPerPatient", 10),
                "Approximate minutes per patient",
                minimum=1,
                maximum=180,
            )
            owner_username = validate_username(data.get("username"), default="reception")
            owner_display_name = clean_text(
                data.get("displayName") or "Clinic Admin",
                "Staff display name",
                min_len=2,
                max_len=60,
            )
            pin = validate_pin(data.get("pin"))
            created = self.registry.create_clinic(
                slug_raw=str(data.get("slug", "")),
                clinic_name=clinic_name,
                doctor=doctor,
                hours=hours,
                owner_username=owner_username,
                owner_display_name=owner_display_name,
                pin=pin,
                whatsapp=whatsapp,
                capacity=capacity,
                minutes_per_patient=minutes,
            )
            cookie_header = self._build_staff_cookie(
                handler, str(created["slug"]), str(created["token"])
            )
            return self._send_json(
                handler, 201, created, extra_headers={"Set-Cookie": cookie_header}
            )

        m_api = re.fullmatch(r"/c/([^/]+)/api(/.*)", path)
        if m_api:
            store = self.registry.get_clinic_store(m_api.group(1))
            subpath = m_api.group(2)
            return self._handle_clinic_post(handler, store, subpath)

        raise NotFoundError("API endpoint not found.", "ERR_NOT_FOUND")

    def _handle_clinic_get(
        self,
        handler: BaseHTTPRequestHandler,
        store: ClinicStore,
        subpath: str,
        query: dict[str, list[str]],
    ) -> None:
        if subpath == "/events":
            return self._send_sse(handler, store.slug)

        if subpath == "/public/state":
            day_param = (query.get("day") or [""])[0].strip() or None
            shift_param = (query.get("shift") or ["all"])[0].strip() or "all"
            state = store.get_public_state(target_day=day_param, shift_filter=shift_param)
            state["clinicCode"] = self.registry.get_clinic_code(store.slug)
            return self._send_json(handler, 200, state)

        m_patient = re.fullmatch(r"/patient/([^/]+)", subpath)
        if m_patient:
            key = validate_patient_key(m_patient.group(1))
            return self._send_json(handler, 200, store.get_patient_booking(key))

        if subpath == "/staff/dashboard":
            self._require_staff(handler, store, require_csrf=False)
            day_param = (query.get("day") or [""])[0].strip() or None
            shift_param = (query.get("shift") or ["all"])[0].strip() or "all"
            dash = store.get_staff_dashboard(
                self.whatsapp.status_summary(),
                sms_status=self.sms.status_summary(),
                target_day=day_param,
                shift_filter=shift_param,
            )
            dash["clinicCode"] = self.registry.get_clinic_code(store.slug)
            return self._send_json(handler, 200, dash)

        if subpath == "/staff/export.csv":
            self._require_staff(handler, store, require_csrf=False)
            day_param = (query.get("day") or [""])[0].strip()
            if day_param and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day_param):
                raise ValidationError("Date must be YYYY-MM-DD.", "ERR_INVALID_TEXT")
            target_day, csv_bytes = store.export_bookings_csv(day_param or None)
            fname = f"{store.slug}-{target_day}.csv"
            return self._send_bytes(
                handler,
                200,
                csv_bytes,
                "text/csv; charset=utf-8",
                extra_headers={"Content-Disposition": f'attachment; filename="{fname}"'},
            )

        if subpath == "/staff/backup.sqlite3":
            staff = self._require_staff(handler, store, require_csrf=False)
            if staff.get("role") != "owner":
                return self._send_json(
                    handler,
                    403,
                    {
                        "error": "Only the clinic owner account can download backups.",
                        "errorCode": "ERR_OWNER_ONLY",
                    },
                )
            snap_bytes = store.create_backup_snapshot()
            fname = f"{store.slug}-backup.sqlite3"
            return self._send_bytes(
                handler,
                200,
                snap_bytes,
                "application/octet-stream",
                extra_headers={"Content-Disposition": f'attachment; filename="{fname}"'},
            )

        raise NotFoundError("Clinic API endpoint not found.", "ERR_NOT_FOUND")

    def _handle_clinic_post(
        self,
        handler: BaseHTTPRequestHandler,
        store: ClinicStore,
        subpath: str,
    ) -> None:
        ip = self._client_ip(handler)

        if subpath == "/bookings":
            allowed, retry_after = self.rate_limiter.check_and_record(
                f"book:{store.slug}:{ip}", max_attempts=self.config.booking_max_attempts
            )
            if not allowed:
                return self._send_rate_limited(
                    handler,
                    "Too many booking requests from this connection. Please wait a few minutes.",
                    retry_after,
                )
            data = self._read_json(handler)
            name = clean_text(data.get("name"), "Patient name", min_len=2, max_len=60)
            phone = normalize_indian_mobile(data.get("phone"))
            reason = validate_reason(data.get("reason"))
            shift = validate_shift(data.get("shift"))
            visit_day = str(data.get("day") or "").strip() or None
            booking = store.create_booking(
                name=name, phone=phone, reason=reason, shift=shift, visit_day=visit_day
            )
            self.events.publish(store.slug, "booking_requested")
            return self._send_json(handler, 201, booking)

        m_patient_cancel = re.fullmatch(r"/patient/([^/]+)/cancel", subpath)
        if m_patient_cancel:
            key = validate_patient_key(m_patient_cancel.group(1))
            res = store.patient_cancel_booking(key)
            self.events.publish(store.slug, "patient_cancelled")
            return self._send_json(handler, 200, res)

        if subpath == "/staff/setup":
            allowed, retry_after = self.rate_limiter.check_and_record(
                f"setup:{store.slug}:{ip}", max_attempts=self.config.login_max_attempts
            )
            if not allowed:
                return self._send_rate_limited(
                    handler,
                    "Too many setup attempts. Try again later.",
                    retry_after,
                )
            data = self._read_json(handler)
            username = validate_username(data.get("username"), default="reception")
            display_name = clean_text(
                data.get("displayName") or "Receptionist",
                "Staff display name",
                min_len=2,
                max_len=60,
            )
            pin = validate_pin(data.get("pin"))
            res = store.setup_first_staff(
                username=username, display_name=display_name, pin=pin
            )
            cookie_header = self._build_staff_cookie(handler, store.slug, str(res["token"]))
            return self._send_json(
                handler, 201, res, extra_headers={"Set-Cookie": cookie_header}
            )

        if subpath == "/staff/login":
            ip_key = f"login:{store.slug}:{ip}"
            clinic_key = f"login_clinic:{store.slug}"
            limited_ip, retry_ip = self.rate_limiter.is_limited(
                ip_key, max_attempts=self.config.login_max_attempts
            )
            if limited_ip:
                return self._send_rate_limited(
                    handler,
                    "Too many failed sign-in attempts. Try again in a few minutes.",
                    retry_ip,
                )
            limited_clinic, retry_clinic = self.rate_limiter.is_limited(
                clinic_key,
                max_attempts=self.config.clinic_login_max_attempts,
                window_seconds=self.config.rate_limit_window_seconds * 3,
            )
            if limited_clinic:
                return self._send_rate_limited(
                    handler,
                    "Sign-in temporarily paused for this clinic due to repeated failed attempts.",
                    retry_clinic,
                )

            data = self._read_json(handler)
            username_raw = data.get("username")
            username = (
                str(username_raw).strip()
                if isinstance(username_raw, str) and username_raw.strip()
                else None
            )
            pin = str(data.get("pin") or "")
            if not pin:
                self.rate_limiter.record_failure(
                    ip_key, max_attempts=self.config.login_max_attempts
                )
                raise ValidationError("Enter your staff PIN.", "ERR_INVALID_PIN")
            try:
                res = store.authenticate_staff(username=username, pin=pin)
            except AuthError:
                self.rate_limiter.record_failure(
                    ip_key, max_attempts=self.config.login_max_attempts
                )
                self.rate_limiter.record_failure(
                    clinic_key,
                    max_attempts=self.config.clinic_login_max_attempts,
                    window_seconds=self.config.rate_limit_window_seconds * 3,
                )
                raise
            self.rate_limiter.reset(ip_key)
            self.rate_limiter.reset(clinic_key)
            cookie_header = self._build_staff_cookie(handler, store.slug, str(res["token"]))
            return self._send_json(
                handler, 200, res, extra_headers={"Set-Cookie": cookie_header}
            )

        if subpath == "/staff/logout":
            raw_token, from_cookie = self._extract_token(handler, store.slug)
            if from_cookie and not self._has_csrf_header(handler):
                raise AuthError("Missing CSRF protection header.", "ERR_CSRF")
            staff = store.verify_session(raw_token) if raw_token else None
            store.logout(raw_token, staff)
            return self._send_json(
                handler,
                200,
                {"ok": True},
                extra_headers={"Set-Cookie": self._clear_staff_cookie(handler, store.slug)},
            )

        # Authenticated staff routes
        staff = self._require_staff(handler, store, require_csrf=True)

        if subpath == "/staff/bookings":
            data = self._read_json(handler)
            name = clean_text(data.get("name"), "Patient name", min_len=2, max_len=60)
            phone = normalize_indian_mobile(data.get("phone"))
            reason = validate_reason(data.get("reason"))
            shift = validate_shift(data.get("shift"))
            visit_day = str(data.get("day") or "").strip() or None
            auto_confirm = bool(data.get("confirm", True))
            booking = store.create_booking(
                name=name,
                phone=phone,
                reason=reason,
                shift=shift,
                visit_day=visit_day,
                auto_confirm=auto_confirm,
                staff=staff,
            )
            pub_cfg = store.get_public_state()["config"]
            booking_with_clinic = {**booking, "clinicName": str(pub_cfg["name"])}  # type: ignore[index]
            delivery = (
                self._dispatch_whatsapp(store, "confirm", booking_with_clinic)
                if auto_confirm
                else None
            )
            sms_delivery = (
                self._dispatch_sms(store, "confirm", booking_with_clinic)
                if auto_confirm
                else None
            )
            self.events.publish(store.slug, "staff_booking_created")
            return self._send_json(
                handler,
                201,
                {**booking, "whatsappDelivery": delivery, "smsDelivery": sms_delivery},
            )

        m_booking_details = re.fullmatch(r"/staff/bookings/(\d+)/details", subpath)
        if m_booking_details:
            booking_id = int(m_booking_details.group(1))
            data = self._read_json(handler)
            note = str(data.get("note") or "")
            fee_status = validate_fee_status(data.get("feeStatus", ""))
            res = store.update_booking_details(
                booking_id=booking_id, staff=staff, note=note, fee_status=fee_status
            )
            self.events.publish(store.slug, "booking_details")
            return self._send_json(handler, 200, res)

        m_booking_action = re.fullmatch(r"/staff/bookings/(\d+)/action", subpath)
        if m_booking_action:
            booking_id = int(m_booking_action.group(1))
            data = self._read_json(handler)
            action = str(data.get("action") or "").strip()
            note = str(data.get("note") or "")
            fee_raw = data.get("feeStatus")
            fee_status = str(fee_raw) if fee_raw is not None else None
            if action not in ("confirm", "reject", "call", "done", "no_show", "cancel"):
                raise ValidationError("Unknown booking action.", "ERR_INVALID_ACTION")
            res = store.transition_booking(
                booking_id=booking_id,
                action=action,
                staff=staff,
                note=note,
                fee_status=fee_status,
            )
            delivery = self._dispatch_whatsapp(store, action, res)
            sms_delivery = self._dispatch_sms(store, action, res)
            self.events.publish(store.slug, f"booking_{action}")
            return self._send_json(
                handler,
                200,
                {**res, "whatsappDelivery": delivery, "smsDelivery": sms_delivery},
            )

        if subpath == "/staff/queue/call-next":
            res = store.call_next_patient(staff=staff)
            delivery = self._dispatch_whatsapp(store, "call", res)
            sms_delivery = self._dispatch_sms(store, "call", res)
            self.events.publish(store.slug, "queue_call_next")
            return self._send_json(
                handler,
                200,
                {**res, "whatsappDelivery": delivery, "smsDelivery": sms_delivery},
            )

        if subpath == "/staff/queue/advance":
            res = store.advance_queue(staff=staff)
            called = res.get("called")
            if isinstance(called, dict):
                pub_cfg = store.get_public_state()["config"]
                called_with_clinic = {**called, "clinicName": str(pub_cfg["name"])}  # type: ignore[index]
                delivery = self._dispatch_whatsapp(store, "call", called_with_clinic)
                sms_delivery = self._dispatch_sms(store, "call", called_with_clinic)
            else:
                delivery = None
                sms_delivery = None
            self.events.publish(store.slug, "queue_advance")
            return self._send_json(
                handler,
                200,
                {**res, "whatsappDelivery": delivery, "smsDelivery": sms_delivery},
            )

        if subpath == "/staff/queue/clear":
            count = store.clear_today_queue(staff=staff)
            self.events.publish(store.slug, "queue_clear")
            return self._send_json(handler, 200, {"ok": True, "clearedCount": count})

        if subpath == "/staff/holidays":
            data = self._read_json(handler)
            action = str(data.get("action") or "add").strip()
            day_str = str(data.get("day") or "").strip()
            if action == "remove":
                store.remove_holiday(staff=staff, day_str=day_str)
                self.events.publish(store.slug, "holiday_removed")
                return self._send_json(handler, 200, {"ok": True})
            reason = str(data.get("reason") or "Clinic closed")
            created_h = store.add_holiday(staff=staff, day_str=day_str, reason=reason)
            self.events.publish(store.slug, "holiday_added")
            return self._send_json(handler, 201, created_h)

        if subpath == "/staff/settings":
            data = self._read_json(handler)
            name = clean_text(data.get("name"), "Clinic name", min_len=2, max_len=80)
            doctor = clean_text(data.get("doctor"), "Doctor / service", min_len=2, max_len=100)
            hours = clean_text(data.get("hours"), "Opening hours", min_len=2, max_len=80)
            whatsapp = validate_optional_clinic_whatsapp(data.get("whatsapp", ""))
            capacity = validate_int_range(
                data.get("capacity", 50), "Daily capacity", minimum=1, maximum=500
            )
            minutes = validate_int_range(
                data.get("minutesPerPatient", 10),
                "Approximate minutes per patient",
                minimum=1,
                maximum=180,
            )
            tz = validate_timezone(data.get("timezone"), default=self.config.default_timezone)
            is_open = bool(data.get("isOpen", True))
            store.update_settings(
                staff=staff,
                name=name,
                doctor=doctor,
                hours=hours,
                whatsapp=whatsapp,
                capacity=capacity,
                minutes_per_patient=minutes,
                timezone_name=tz,
                is_open=is_open,
            )
            self.registry.update_clinic_name_in_registry(store.slug, name)
            self.events.publish(store.slug, "settings_updated")
            return self._send_json(handler, 200, {"ok": True})

        if subpath == "/staff/accounts":
            if staff.get("role") != "owner":
                return self._send_json(
                    handler,
                    403,
                    {
                        "error": "Only the clinic owner account can add staff.",
                        "errorCode": "ERR_OWNER_ONLY",
                    },
                )
            data = self._read_json(handler)
            username = validate_username(data.get("username"), default="")
            if not username:
                raise ValidationError("Enter a staff username.", "ERR_INVALID_USERNAME")
            display_name = clean_text(
                data.get("displayName"), "Staff display name", min_len=2, max_len=60
            )
            pin = validate_pin(data.get("pin"))
            role = str(data.get("role") or "reception").strip()
            created = store.create_staff_account(
                actor=staff,
                username=username,
                display_name=display_name,
                pin=pin,
                role=role,
            )
            return self._send_json(handler, 201, created)

        if subpath == "/staff/change-pin":
            data = self._read_json(handler)
            current_pin = str(data.get("currentPin") or "")
            new_pin = validate_pin(data.get("newPin"))
            raw_token, _ = self._extract_token(handler, store.slug)
            store.change_staff_pin(
                staff=staff,
                current_pin=current_pin,
                new_pin=new_pin,
                keep_token=raw_token,
            )
            return self._send_json(handler, 200, {"ok": True})

        raise NotFoundError("Clinic API endpoint not found.", "ERR_NOT_FOUND")

    def _dispatch_whatsapp(
        self, store: ClinicStore, action: str, booking: dict[str, object]
    ) -> dict[str, object] | None:
        if action not in ("confirm", "call", "cancel"):
            return None
        result = self.whatsapp.send_booking_event(
            event_type=action,
            recipient_phone=str(booking["phone"]),
            patient_name=str(booking["name"]),
            token_number=int(booking["token"]),  # type: ignore[arg-type]
            visit_day=str(booking["day"]),
        )
        store.record_notification(
            booking_id=int(booking["id"]),  # type: ignore[arg-type]
            event_type=action,
            result=result,
        )
        return {
            "status": result.status,
            "templateName": result.template_name,
            "messageId": result.message_id,
            "errorDetail": result.error_detail,
        }

    def _dispatch_sms(
        self, store: ClinicStore, action: str, booking: dict[str, object]
    ) -> dict[str, object] | None:
        if action not in ("confirm", "call", "cancel"):
            return None
        if not self.sms.is_configured:
            return {"status": "skipped_unconfigured", "errorDetail": "SMS gateway not configured"}
        result = self.sms.send_booking_event(
            event_type=action,
            recipient_phone=str(booking["phone"]),
            clinic_name=str(booking.get("clinicName") or store.slug),
            patient_name=str(booking["name"]),
            token_number=int(booking["token"]),  # type: ignore[arg-type]
            visit_day=str(booking["day"]),
        )
        store.record_sms_notification(
            booking_id=int(booking["id"]),  # type: ignore[arg-type]
            event_type=action,
            result=result,
        )
        return {
            "status": result.status,
            "messageId": result.message_id,
            "errorDetail": result.error_detail,
        }

    def _send_sse(self, handler: BaseHTTPRequestHandler, slug: str) -> None:
        if not self.config.sse_enabled:
            self._send_bytes(handler, 204, b"", "text/plain; charset=utf-8")
            return
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
        handler.send_header("Cache-Control", "no-cache")
        handler.send_header("Connection", "keep-alive")
        handler.send_header("X-Accel-Buffering", "no")
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.end_headers()
        q = self.events.subscribe(slug)
        try:
            try:
                handler.request.settimeout(30)
            except OSError:
                pass
            handler.wfile.write(b"event: ready\ndata: {}\n\n")
            handler.wfile.flush()
            while not self.events.shutdown_event.is_set():
                try:
                    msg = q.get(timeout=10)
                except queue_mod.Empty:
                    handler.wfile.write(b": heartbeat\n\n")
                    handler.wfile.flush()
                    continue
                if not msg:
                    break
                handler.wfile.write(f"event: update\ndata: {msg}\n\n".encode("utf-8"))
                handler.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            self.events.unsubscribe(slug, q)

    def _require_staff(
        self, handler: BaseHTTPRequestHandler, store: ClinicStore, *, require_csrf: bool
    ) -> dict[str, object]:
        token, from_cookie = self._extract_token(handler, store.slug)
        if not token:
            raise AuthError("Reception sign-in required or session expired.", "ERR_AUTH_REQUIRED")
        if from_cookie and require_csrf and not self._has_csrf_header(handler):
            raise AuthError("Missing CSRF protection header.", "ERR_CSRF")
        staff = store.verify_session(token)
        if not staff:
            raise AuthError("Reception sign-in required or session expired.", "ERR_AUTH_REQUIRED")
        return staff

    @staticmethod
    def _cookie_name(slug: str) -> str:
        return "qc_staff_" + re.sub(r"[^a-z0-9]", "_", slug)

    def _extract_token(self, handler: BaseHTTPRequestHandler, slug: str) -> tuple[str, bool]:
        auth = handler.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            tok = auth[7:].strip()
            if tok:
                return tok, False
        raw_cookie = handler.headers.get("Cookie", "")
        if raw_cookie:
            jar = SimpleCookie()
            try:
                jar.load(raw_cookie)
                morsel = jar.get(self._cookie_name(slug))
                if morsel and morsel.value:
                    return morsel.value.strip(), True
            except Exception:
                pass
        return "", False

    @staticmethod
    def _has_csrf_header(handler: BaseHTTPRequestHandler) -> bool:
        return handler.headers.get("X-Requested-With", "").strip() == "QueueCare"

    def _is_https_request(self, handler: BaseHTTPRequestHandler) -> bool:
        if self.config.secure_cookies:
            return True
        if self.config.trust_proxy:
            return handler.headers.get("X-Forwarded-Proto", "").strip().lower() == "https"
        return False

    def _build_staff_cookie(
        self, handler: BaseHTTPRequestHandler, slug: str, token: str
    ) -> str:
        parts = [
            f"{self._cookie_name(slug)}={token}",
            f"Path=/c/{slug}",
            f"Max-Age={self.config.session_ttl_seconds}",
            "HttpOnly",
            "SameSite=Strict",
        ]
        if self._is_https_request(handler):
            parts.append("Secure")
        return "; ".join(parts)

    def _clear_staff_cookie(self, handler: BaseHTTPRequestHandler, slug: str) -> str:
        parts = [
            f"{self._cookie_name(slug)}=",
            f"Path=/c/{slug}",
            "Max-Age=0",
            "HttpOnly",
            "SameSite=Strict",
        ]
        if self._is_https_request(handler):
            parts.append("Secure")
        return "; ".join(parts)

    def _clinic_public_url(self, handler: BaseHTTPRequestHandler, slug: str) -> str:
        host = handler.headers.get("Host", "").strip()
        if not re.fullmatch(r"[A-Za-z0-9.:-]{1,100}", host):
            host = f"{self.config.host}:{self.config.port}"
        scheme = "https" if self._is_https_request(handler) else "http"
        return f"{scheme}://{host}/c/{slug}"

    def _client_ip(self, handler: BaseHTTPRequestHandler) -> str:
        if self.config.trust_proxy:
            xff = handler.headers.get("X-Forwarded-For", "").strip()
            if xff:
                first = xff.split(",")[0].strip()
                if first and len(first) <= 64:
                    return first
            real_ip = handler.headers.get("X-Real-IP", "").strip()
            if real_ip and len(real_ip) <= 64:
                return real_ip
        return str(handler.client_address[0] if handler.client_address else "unknown")

    @staticmethod
    def _read_json(handler: BaseHTTPRequestHandler) -> dict[str, Any]:
        raw_len = handler.headers.get("Content-Length", "0").strip()
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise ValidationError("Invalid Content-Length header.", "ERR_INVALID_JSON") from exc
        if length < 0 or length > MAX_BODY_BYTES:
            raise ValidationError("Request body is too large.", "ERR_BODY_TOO_LARGE")
        raw = handler.rfile.read(length) if length else b"{}"
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise ValidationError("Request body must be valid JSON.", "ERR_INVALID_JSON") from exc
        if not isinstance(parsed, dict):
            raise ValidationError("JSON body must be an object.", "ERR_INVALID_JSON")
        return parsed

    def _send_asset(
        self,
        handler: BaseHTTPRequestHandler,
        rel_path: str,
        *,
        cache_control: str = "public, max-age=3600, stale-while-revalidate=86400",
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        if not rel_path or "/" in rel_path or "\\" in rel_path or rel_path.startswith("."):
            raise NotFoundError("Asset not found.", "ERR_NOT_FOUND")
        target = (self.static_dir / rel_path).resolve()
        if target.parent != self.static_dir or not target.is_file():
            raise NotFoundError("Asset not found.", "ERR_NOT_FOUND")
        mime = ASSET_MIME_TYPES.get(target.suffix.lower())
        if not mime:
            raise NotFoundError("Asset type not allowed.", "ERR_NOT_FOUND")
        self._send_bytes(
            handler,
            200,
            target.read_bytes(),
            mime,
            cache_control=cache_control,
            extra_headers=extra_headers,
        )

    def _send_static(
        self, handler: BaseHTTPRequestHandler, filename: str, content_type: str
    ) -> None:
        target = (self.static_dir / filename).resolve()
        if target.parent != self.static_dir or not target.is_file():
            raise NotFoundError("Page not found.", "ERR_NOT_FOUND")
        self._send_bytes(
            handler,
            200,
            target.read_bytes(),
            content_type,
            cache_control="public, max-age=300, stale-while-revalidate=3600",
        )

    def _send_not_found_html(self, handler: BaseHTTPRequestHandler, message: str) -> None:
        safe_msg = (
            message.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )
        html = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>Not Found | QueueCare</title>
  <link rel="stylesheet" href="/assets/styles.css">
</head>
<body>
  <div class="wrap narrow">
    <header class="nav">
      <a class="logo" href="/"><span class="mark">&#10035;</span><span>QueueCare</span></a>
    </header>
    <main class="card center-card">
      <h1>Page or clinic not found</h1>
      <p class="muted">{safe_msg}</p>
      <div class="actions-row">
        <a class="btn primary" href="/">Go to QueueCare Portal</a>
        <a class="btn soft" href="/new-clinic">Create a clinic</a>
      </div>
    </main>
  </div>
</body>
</html>"""
        self._send_bytes(handler, 404, html.encode("utf-8"), "text/html; charset=utf-8")

    def _send_rate_limited(
        self, handler: BaseHTTPRequestHandler, message: str, retry_after: int
    ) -> None:
        self._send_json(
            handler,
            429,
            {
                "error": message,
                "errorCode": "ERR_RATE_LIMITED",
                "retryAfterSeconds": retry_after,
            },
            extra_headers={"Retry-After": str(retry_after)},
        )

    def _send_json(
        self,
        handler: BaseHTTPRequestHandler,
        status: int,
        payload: dict[str, object],
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(
            handler,
            status,
            body,
            "application/json; charset=utf-8",
            extra_headers=extra_headers,
        )

    def _send_bytes(
        self,
        handler: BaseHTTPRequestHandler,
        status: int,
        body: bytes,
        content_type: str,
        *,
        cache_control: str = "no-store",
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        handler.send_response(status)
        handler.send_header("Content-Type", content_type)
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("Cache-Control", cache_control)
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.send_header("X-Frame-Options", "DENY")
        handler.send_header("Referrer-Policy", "no-referrer")
        handler.send_header("Content-Security-Policy", CSP_HEADER)
        if extra_headers:
            for k, v in extra_headers.items():
                handler.send_header(k, v)
        handler.end_headers()
        handler.wfile.write(body)
