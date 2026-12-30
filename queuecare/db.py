"""Isolated multi-clinic SQLite registry and per-tenant clinic database store."""

from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
import csv
from datetime import datetime
import io
from pathlib import Path
import secrets
import sqlite3
import tempfile
import threading
import time
from typing import Iterator
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .security import (
    hash_secret,
    hash_session_token,
    new_patient_key,
    new_session_token,
    verify_secret,
)
from .sms import SmsResult
from .validation import (
    ValidationError,
    normalize_indian_mobile,
    validate_booking_day,
    validate_clinic_lookup,
    validate_fee_status,
    validate_pin,
    validate_shift,
    validate_slug,
    validate_username,
)
from .whatsapp import WhatsAppResult


class StoreError(Exception):
    """Base error for domain/database failures."""

    status_code: int = 400
    default_code: str = "ERR_STORE"

    def __init__(self, message: str, error_code: str | None = None) -> None:
        super().__init__(message)
        self.error_code = error_code or self.default_code


class NotFoundError(StoreError):
    status_code = 404
    default_code = "ERR_NOT_FOUND"


class ConflictError(StoreError):
    status_code = 409
    default_code = "ERR_CONFLICT"


class AuthError(StoreError):
    status_code = 401
    default_code = "ERR_AUTH"


ALLOWED_TRANSITIONS: dict[str, dict[str, str]] = {
    "requested": {
        "confirm": "confirmed",
        "reject": "rejected",
        "cancel": "cancelled",
    },
    "confirmed": {
        "call": "called",
        "cancel": "cancelled",
        "no_show": "no_show",
    },
    "called": {
        "done": "done",
        "no_show": "no_show",
        "cancel": "cancelled",
    },
}

ACTIVE_STATUSES = ("requested", "confirmed", "called")


def _now() -> int:
    return int(time.time())


def _clinic_today(tz_name: str) -> str:
    try:
        tz = ZoneInfo(tz_name)
        return datetime.now(tz).strftime("%Y-%m-%d")
    except (ZoneInfoNotFoundError, Exception):
        return time.strftime("%Y-%m-%d")


class ClinicStore:
    """Strictly isolated database store for a single clinic tenant."""

    def __init__(
        self,
        *,
        slug: str,
        db_path: Path,
        session_ttl_seconds: int = 28800,
        default_timezone: str = "Asia/Kolkata",
    ) -> None:
        self.slug = slug
        self.db_path = db_path
        self.session_ttl_seconds = session_ttl_seconds
        self.default_timezone = default_timezone
        self._lock = threading.RLock()
        self._schema_upgraded = False

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=15000")
        return conn

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                yield conn
                conn.execute("COMMIT")
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            finally:
                conn.close()

    def initialize_schema(
        self,
        *,
        clinic_name: str,
        doctor: str = "Clinic team",
        hours: str = "9:00 AM – 1:00 PM",
        whatsapp: str = "",
        capacity: int = 50,
        minutes_per_patient: int = 10,
        timezone_name: str | None = None,
    ) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        tz = timezone_name or self.default_timezone
        now_ts = _now()
        with self._write() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS clinic_config (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    name TEXT NOT NULL,
                    doctor TEXT NOT NULL,
                    hours TEXT NOT NULL,
                    whatsapp TEXT NOT NULL DEFAULT '',
                    slot_capacity INTEGER NOT NULL DEFAULT 50,
                    minutes_per_patient INTEGER NOT NULL DEFAULT 10,
                    timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata',
                    is_open INTEGER NOT NULL DEFAULT 1,
                    updated_at INTEGER NOT NULL
                )
                """
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO clinic_config
                (id, name, doctor, hours, whatsapp, slot_capacity, minutes_per_patient, timezone, is_open, updated_at)
                VALUES (1, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (clinic_name, doctor, hours, whatsapp, capacity, minutes_per_patient, tz, now_ts),
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS staff_accounts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE,
                    display_name TEXT NOT NULL,
                    role TEXT NOT NULL CHECK (role IN ('owner', 'reception')),
                    salt BLOB NOT NULL,
                    pin_hash BLOB NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1,
                    created_at INTEGER NOT NULL,
                    last_login_at INTEGER
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY,
                    staff_id INTEGER NOT NULL REFERENCES staff_accounts(id) ON DELETE CASCADE,
                    created_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions(expires_at)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bookings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    token INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    phone TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (
                        status IN ('requested','confirmed','called','done','no_show','cancelled','rejected')
                    ),
                    day TEXT NOT NULL,
                    shift TEXT NOT NULL DEFAULT 'all',
                    patient_key TEXT NOT NULL UNIQUE,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    decided_by INTEGER REFERENCES staff_accounts(id),
                    notes TEXT NOT NULL DEFAULT '',
                    fee_status TEXT NOT NULL DEFAULT '',
                    UNIQUE(day, token)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_bookings_day_status_token ON bookings(day, status, token)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS clinic_holidays (
                    day TEXT PRIMARY KEY,
                    reason TEXT NOT NULL DEFAULT '',
                    created_at INTEGER NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    at INTEGER NOT NULL,
                    actor_type TEXT NOT NULL,
                    actor_id INTEGER,
                    actor_name TEXT NOT NULL DEFAULT '',
                    action TEXT NOT NULL,
                    booking_id INTEGER,
                    detail TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS notification_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    at INTEGER NOT NULL,
                    booking_id INTEGER REFERENCES bookings(id) ON DELETE SET NULL,
                    channel TEXT NOT NULL DEFAULT 'whatsapp',
                    event_type TEXT NOT NULL,
                    recipient_phone TEXT NOT NULL,
                    template_name TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('sent','failed','skipped_unconfigured')),
                    provider_message_id TEXT NOT NULL DEFAULT '',
                    http_status INTEGER,
                    error_detail TEXT NOT NULL DEFAULT ''
                )
                """
            )

    def _audit(
        self,
        conn: sqlite3.Connection,
        *,
        actor_type: str,
        action: str,
        actor_id: int | None = None,
        actor_name: str = "",
        booking_id: int | None = None,
        detail: str = "",
    ) -> None:
        conn.execute(
            """
            INSERT INTO audit_log (at, actor_type, actor_id, actor_name, action, booking_id, detail)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (_now(), actor_type, actor_id, actor_name[:60], action, booking_id, detail[:250]),
        )

    def _get_config_row(self, conn: sqlite3.Connection) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM clinic_config WHERE id = 1").fetchone()
        if not row:
            raise NotFoundError("Clinic configuration is missing.")
        return row

    def get_clinic_meta(self) -> dict[str, object]:
        with self._read() as conn:
            cfg = self._get_config_row(conn)
            return {
                "name": str(cfg["name"]),
                "doctor": str(cfg["doctor"]),
                "hours": str(cfg["hours"]),
                "whatsapp": str(cfg["whatsapp"]),
            }

    def is_configured(self) -> bool:
        with self._read() as conn:
            row = conn.execute(
                "SELECT 1 FROM staff_accounts WHERE active = 1 LIMIT 1"
            ).fetchone()
            return bool(row)

    def setup_first_staff(
        self, *, username: str, display_name: str, pin: str
    ) -> dict[str, object]:
        now_ts = _now()
        salt, pin_hash = hash_secret(pin)
        raw_token, token_hash = new_session_token()
        expires_at = now_ts + self.session_ttl_seconds

        with self._write() as conn:
            existing = conn.execute("SELECT 1 FROM staff_accounts LIMIT 1").fetchone()
            if existing:
                raise ConflictError("Staff setup is already complete for this clinic.")
            cur = conn.execute(
                """
                INSERT INTO staff_accounts
                (username, display_name, role, salt, pin_hash, active, created_at, last_login_at)
                VALUES (?, ?, 'owner', ?, ?, 1, ?, ?)
                """,
                (username, display_name, salt, pin_hash, now_ts, now_ts),
            )
            staff_id = int(cur.lastrowid)
            conn.execute(
                "INSERT INTO sessions (token_hash, staff_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                (token_hash, staff_id, now_ts, expires_at),
            )
            self._audit(
                conn,
                actor_type="staff",
                actor_id=staff_id,
                actor_name=username,
                action="clinic_setup",
                detail="Initial clinic owner account configured",
            )
        return {
            "token": raw_token,
            "expiresIn": self.session_ttl_seconds,
            "expiresAt": expires_at,
            "staff": {"id": staff_id, "username": username, "displayName": display_name, "role": "owner"},
        }

    def authenticate_staff(self, *, username: str | None, pin: str) -> dict[str, object]:
        now_ts = _now()
        with self._read() as conn:
            active_accounts = conn.execute(
                "SELECT * FROM staff_accounts WHERE active = 1 ORDER BY id"
            ).fetchall()
            if not active_accounts:
                raise ConflictError("Clinic staff setup has not been completed yet.")

            account: sqlite3.Row | None = None
            if username:
                norm_user = username.strip().lower()
                for row in active_accounts:
                    if row["username"] == norm_user:
                        account = row
                        break
            elif len(active_accounts) == 1:
                account = active_accounts[0]

            if not account or not verify_secret(pin, account["salt"], account["pin_hash"]):
                # Record failed attempt in audit log inside short write transaction
                with self._write() as wconn:
                    self._audit(
                        wconn,
                        actor_type="staff",
                        actor_name=(username or "unknown").strip().lower()[:60],
                        action="staff_login_failed",
                        detail="Invalid credentials",
                    )
                raise AuthError("Staff credentials did not match.")

        raw_token, token_hash = new_session_token()
        expires_at = now_ts + self.session_ttl_seconds
        with self._write() as conn:
            conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now_ts,))
            conn.execute(
                "INSERT INTO sessions (token_hash, staff_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                (token_hash, account["id"], now_ts, expires_at),
            )
            conn.execute(
                "UPDATE staff_accounts SET last_login_at = ? WHERE id = ?",
                (now_ts, account["id"]),
            )
            self._audit(
                conn,
                actor_type="staff",
                actor_id=int(account["id"]),
                actor_name=str(account["username"]),
                action="staff_login_success",
            )

        return {
            "token": raw_token,
            "expiresIn": self.session_ttl_seconds,
            "expiresAt": expires_at,
            "staff": {
                "id": int(account["id"]),
                "username": str(account["username"]),
                "displayName": str(account["display_name"]),
                "role": str(account["role"]),
            },
        }

    def verify_session(self, raw_token: str) -> dict[str, object] | None:
        if not raw_token:
            return None
        digest = hash_session_token(raw_token)
        now_ts = _now()
        with self._read() as conn:
            row = conn.execute(
                """
                SELECT s.expires_at, a.id AS staff_id, a.username, a.display_name, a.role, a.active
                FROM sessions s
                JOIN staff_accounts a ON a.id = s.staff_id
                WHERE s.token_hash = ?
                """,
                (digest,),
            ).fetchone()
        if not row:
            return None
        if int(row["expires_at"]) <= now_ts or int(row["active"]) != 1:
            with self._write() as wconn:
                wconn.execute("DELETE FROM sessions WHERE token_hash = ?", (digest,))
            return None
        return {
            "id": int(row["staff_id"]),
            "username": str(row["username"]),
            "displayName": str(row["display_name"]),
            "role": str(row["role"]),
            "expiresAt": int(row["expires_at"]),
        }

    def logout(self, raw_token: str, staff: dict[str, object] | None = None) -> None:
        if not raw_token:
            return
        digest = hash_session_token(raw_token)
        with self._write() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (digest,))
            if staff:
                self._audit(
                    conn,
                    actor_type="staff",
                    actor_id=int(staff["id"]),  # type: ignore[arg-type]
                    actor_name=str(staff["username"]),
                    action="staff_logout",
                )

    def create_staff_account(
        self,
        *,
        actor: dict[str, object],
        username: str,
        display_name: str,
        pin: str,
        role: str = "reception",
    ) -> dict[str, object]:
        if role not in ("owner", "reception"):
            raise ValidationError("Invalid staff role.")
        now_ts = _now()
        salt, pin_hash = hash_secret(pin)
        with self._write() as conn:
            if conn.execute(
                "SELECT 1 FROM staff_accounts WHERE username = ?", (username,)
            ).fetchone():
                raise ConflictError("A staff account with that username already exists.")
            cur = conn.execute(
                """
                INSERT INTO staff_accounts
                (username, display_name, role, salt, pin_hash, active, created_at)
                VALUES (?, ?, ?, ?, ?, 1, ?)
                """,
                (username, display_name, role, salt, pin_hash, now_ts),
            )
            staff_id = int(cur.lastrowid)
            self._audit(
                conn,
                actor_type="staff",
                actor_id=int(actor["id"]),  # type: ignore[arg-type]
                actor_name=str(actor["username"]),
                action="staff_account_created",
                detail=f"Created {role} account '{username}'",
            )
        return {
            "id": staff_id,
            "username": username,
            "displayName": display_name,
            "role": role,
        }

    def change_staff_pin(
        self,
        *,
        staff: dict[str, object],
        current_pin: str,
        new_pin: str,
        keep_token: str,
    ) -> None:
        staff_id = int(staff["id"])  # type: ignore[arg-type]
        keep_hash = hash_session_token(keep_token) if keep_token else ""
        with self._write() as conn:
            row = conn.execute(
                "SELECT salt, pin_hash FROM staff_accounts WHERE id = ? AND active = 1",
                (staff_id,),
            ).fetchone()
            if not row or not verify_secret(current_pin, row["salt"], row["pin_hash"]):
                raise AuthError("Current staff PIN did not match.")
            new_salt, new_hash = hash_secret(new_pin)
            conn.execute(
                "UPDATE staff_accounts SET salt = ?, pin_hash = ? WHERE id = ?",
                (new_salt, new_hash, staff_id),
            )
            conn.execute(
                "DELETE FROM sessions WHERE staff_id = ? AND token_hash != ?",
                (staff_id, keep_hash),
            )
            self._audit(
                conn,
                actor_type="staff",
                actor_id=staff_id,
                actor_name=str(staff["username"]),
                action="staff_pin_changed",
                detail="PIN updated; other sessions revoked",
            )

    def _ensure_schema_and_cleanup(self, today: str | None = None) -> None:
        if not self._schema_upgraded:
            with self._read() as conn:
                bcols = {r["name"] for r in conn.execute("PRAGMA table_info(bookings)")}
                ncols = {r["name"] for r in conn.execute("PRAGMA table_info(notification_logs)")}
                has_holidays = bool(
                    conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='clinic_holidays'"
                    ).fetchone()
                )
            with self._write() as wconn:
                if "shift" not in bcols:
                    wconn.execute("ALTER TABLE bookings ADD COLUMN shift TEXT NOT NULL DEFAULT 'all'")
                if "fee_status" not in bcols:
                    wconn.execute("ALTER TABLE bookings ADD COLUMN fee_status TEXT NOT NULL DEFAULT ''")
                if "channel" not in ncols:
                    wconn.execute("ALTER TABLE notification_logs ADD COLUMN channel TEXT NOT NULL DEFAULT 'whatsapp'")
                if not has_holidays:
                    wconn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS clinic_holidays (
                            day TEXT PRIMARY KEY,
                            reason TEXT NOT NULL DEFAULT '',
                            created_at INTEGER NOT NULL
                        )
                        """
                    )
            self._schema_upgraded = True

        if today:
            with self._read() as conn:
                stale = conn.execute(
                    "SELECT 1 FROM bookings WHERE day < ? AND status IN ('requested','confirmed','called') LIMIT 1",
                    (today,),
                ).fetchone()
            if stale:
                now_ts = _now()
                with self._write() as wconn:
                    cur = wconn.execute(
                        """
                        UPDATE bookings
                        SET status = 'cancelled', updated_at = ?,
                            notes = CASE WHEN notes = '' THEN 'Auto-closed (past date)' ELSE notes END
                        WHERE day < ? AND status IN ('requested','confirmed','called')
                        """,
                        (now_ts, today),
                    )
                    count = int(cur.rowcount or 0)
                    if count:
                        self._audit(
                            wconn,
                            actor_type="system",
                            actor_name="auto-close",
                            action="auto_closed_past_bookings",
                            detail=f"Auto-closed {count} past booking(s) before {today}",
                        )

    def get_public_state(
        self, *, target_day: str | None = None, shift_filter: str = "all"
    ) -> dict[str, object]:
        with self._read() as conn:
            cfg = self._get_config_row(conn)
            today = _clinic_today(str(cfg["timezone"]))
        self._ensure_schema_and_cleanup(today)
        day_str = validate_booking_day(target_day, today_str=today)
        shift_val = validate_shift(shift_filter)
        with self._read() as conn:
            cfg = self._get_config_row(conn)
            all_confirmed = conn.execute(
                """
                SELECT id, token, name, reason, status, day, shift, created_at, updated_at
                FROM bookings
                WHERE day = ? AND status = 'confirmed'
                ORDER BY token ASC
                """,
                (day_str,),
            ).fetchall()
            current = conn.execute(
                """
                SELECT id, token, name, reason, status, day, shift, created_at, updated_at
                FROM bookings
                WHERE day = ? AND status = 'called'
                ORDER BY updated_at DESC LIMIT 1
                """,
                (day_str,),
            ).fetchone()
            pending_rows = conn.execute(
                "SELECT shift FROM bookings WHERE day = ? AND status = 'requested'",
                (day_str,),
            ).fetchall()
            active_count = conn.execute(
                "SELECT COUNT(*) AS n FROM bookings WHERE day = ? AND status IN ('requested','confirmed','called')",
                (day_str,),
            ).fetchone()["n"]
            holidays_rows = conn.execute(
                "SELECT day, reason FROM clinic_holidays WHERE day >= ? ORDER BY day ASC",
                (today,),
            ).fetchall()
            holiday_today = conn.execute(
                "SELECT reason FROM clinic_holidays WHERE day = ?", (day_str,)
            ).fetchone()
            configured = bool(
                conn.execute("SELECT 1 FROM staff_accounts WHERE active = 1 LIMIT 1").fetchone()
            )
            staff_count = conn.execute(
                "SELECT COUNT(*) AS n FROM staff_accounts WHERE active = 1"
            ).fetchone()["n"]

        minutes_per = int(cfg["minutes_per_patient"])
        capacity = int(cfg["slot_capacity"])
        confirmed = [
            r
            for r in all_confirmed
            if shift_val == "all" or str(r["shift"]) in (shift_val, "all")
        ]
        waiting_count = len(confirmed)

        def _shift_summary(sh: str) -> dict[str, int]:
            w = sum(1 for r in all_confirmed if str(r["shift"]) in (sh, "all"))
            p = sum(1 for r in pending_rows if str(r["shift"]) in (sh, "all"))
            return {
                "waitingCount": w,
                "pendingCount": p,
                "approximateWaitMinutes": w * minutes_per,
            }

        return {
            "slug": self.slug,
            "today": today,
            "selectedDay": day_str,
            "selectedShift": shift_val,
            "configured": configured,
            "staffCount": int(staff_count),
            "holiday": {
                "isHoliday": bool(holiday_today),
                "reason": str(holiday_today["reason"]) if holiday_today else "",
            },
            "holidays": [
                {"day": str(h["day"]), "reason": str(h["reason"])} for h in holidays_rows
            ],
            "config": {
                "name": str(cfg["name"]),
                "doctor": str(cfg["doctor"]),
                "hours": str(cfg["hours"]),
                "whatsapp": str(cfg["whatsapp"]),
                "capacity": capacity,
                "minutesPerPatient": minutes_per,
                "timezone": str(cfg["timezone"]),
                "isOpen": bool(cfg["is_open"]),
            },
            "summary": {
                "waitingCount": waiting_count,
                "pendingCount": len(pending_rows),
                "activeUsed": int(active_count),
                "remainingCapacity": max(0, capacity - int(active_count)),
                "approximateWaitMinutes": waiting_count * minutes_per,
                "waitEstimateLabel": f"~{waiting_count * minutes_per} min (approx.)"
                if waiting_count
                else "No confirmed queue wait",
            },
            "shiftSummaries": {
                "morning": _shift_summary("morning"),
                "evening": _shift_summary("evening"),
            },
            "nowServing": _public_booking_dict(current) if current else None,
            "queue": [_public_booking_dict(r) for r in confirmed],
        }

    def get_staff_dashboard(
        self,
        whatsapp_status: dict[str, object],
        *,
        sms_status: dict[str, object] | None = None,
        target_day: str | None = None,
        shift_filter: str = "all",
    ) -> dict[str, object]:
        with self._read() as conn:
            cfg = self._get_config_row(conn)
            today = _clinic_today(str(cfg["timezone"]))
        self._ensure_schema_and_cleanup(today)
        day_str = validate_booking_day(target_day, today_str=today)
        shift_val = validate_shift(shift_filter)
        with self._read() as conn:
            cfg = self._get_config_row(conn)
            rows = conn.execute(
                """
                SELECT id, token, name, phone, reason, status, day, shift, created_at, updated_at, notes, fee_status
                FROM bookings
                WHERE day = ?
                ORDER BY token ASC
                """,
                (day_str,),
            ).fetchall()
            holidays_rows = conn.execute(
                "SELECT day, reason FROM clinic_holidays WHERE day >= ? ORDER BY day ASC",
                (today,),
            ).fetchall()
            staff_rows = conn.execute(
                """
                SELECT id, username, display_name, role, active, created_at, last_login_at
                FROM staff_accounts
                ORDER BY id ASC
                """
            ).fetchall()
            audit_rows = conn.execute(
                """
                SELECT id, at, actor_type, actor_name, action, booking_id, detail
                FROM audit_log
                ORDER BY id DESC LIMIT 40
                """
            ).fetchall()
            notif_rows = conn.execute(
                """
                SELECT id, at, booking_id, channel, event_type, recipient_phone, template_name, status, provider_message_id, http_status, error_detail
                FROM notification_logs
                ORDER BY id DESC LIMIT 30
                """
            ).fetchall()

        requests = []
        queue = []
        current = None
        history = []
        active_total_on_day = 0
        for r in rows:
            item = _staff_booking_dict(r)
            st = item["status"]
            if st in ACTIVE_STATUSES:
                active_total_on_day += 1
            if shift_val != "all" and item["shift"] not in (shift_val, "all"):
                continue
            if st == "requested":
                requests.append(item)
            elif st == "confirmed":
                queue.append(item)
            elif st == "called":
                current = item
            else:
                history.append(item)

        minutes_per = int(cfg["minutes_per_patient"])
        capacity = int(cfg["slot_capacity"])
        return {
            "slug": self.slug,
            "today": today,
            "selectedDay": day_str,
            "selectedShift": shift_val,
            "holidays": [
                {"day": str(h["day"]), "reason": str(h["reason"])} for h in holidays_rows
            ],
            "config": {
                "name": str(cfg["name"]),
                "doctor": str(cfg["doctor"]),
                "hours": str(cfg["hours"]),
                "whatsapp": str(cfg["whatsapp"]),
                "capacity": capacity,
                "minutesPerPatient": minutes_per,
                "timezone": str(cfg["timezone"]),
                "isOpen": bool(cfg["is_open"]),
            },
            "summary": {
                "waitingCount": len(queue),
                "pendingCount": len(requests),
                "activeUsed": active_total_on_day,
                "remainingCapacity": max(0, capacity - active_total_on_day),
                "approximateWaitMinutes": len(queue) * minutes_per,
            },
            "current": current,
            "requests": requests,
            "queue": queue,
            "history": list(reversed(history)),
            "staffAccounts": [
                {
                    "id": int(s["id"]),
                    "username": str(s["username"]),
                    "displayName": str(s["display_name"]),
                    "role": str(s["role"]),
                    "active": bool(s["active"]),
                    "createdAt": int(s["created_at"]),
                    "lastLoginAt": int(s["last_login_at"]) if s["last_login_at"] else None,
                }
                for s in staff_rows
            ],
            "auditLog": [
                {
                    "id": int(a["id"]),
                    "at": int(a["at"]),
                    "actorType": str(a["actor_type"]),
                    "actorName": str(a["actor_name"]),
                    "action": str(a["action"]),
                    "bookingId": a["booking_id"],
                    "detail": str(a["detail"]),
                }
                for a in audit_rows
            ],
            "whatsapp": whatsapp_status,
            "sms": sms_status or {"configured": False, "provider": "unconfigured", "senderId": ""},
            "notifications": [
                {
                    "id": int(n["id"]),
                    "at": int(n["at"]),
                    "bookingId": n["booking_id"],
                    "channel": str(n["channel"]),
                    "eventType": str(n["event_type"]),
                    "recipientPhone": str(n["recipient_phone"]),
                    "templateName": str(n["template_name"]),
                    "status": str(n["status"]),
                    "messageId": str(n["provider_message_id"]),
                    "httpStatus": n["http_status"],
                    "errorDetail": str(n["error_detail"]),
                }
                for n in notif_rows
            ],
        }

    def create_booking(
        self,
        *,
        name: str,
        phone: str,
        reason: str,
        shift: str = "all",
        visit_day: str | None = None,
        auto_confirm: bool = False,
        staff: dict[str, object] | None = None,
    ) -> dict[str, object]:
        self._ensure_schema_and_cleanup()
        now_ts = _now()
        patient_key = new_patient_key()
        initial_status = "confirmed" if auto_confirm else "requested"
        with self._write() as conn:
            cfg = self._get_config_row(conn)
            if not bool(cfg["is_open"]) and not staff:
                raise ConflictError(
                    "Bookings are currently paused by the clinic.",
                    "ERR_CLINIC_PAUSED",
                )
            today = _clinic_today(str(cfg["timezone"]))
            day_str = validate_booking_day(visit_day, today_str=today)
            holiday = conn.execute(
                "SELECT reason FROM clinic_holidays WHERE day = ?", (day_str,)
            ).fetchone()
            if holiday and not staff:
                reason_text = str(holiday["reason"] or "Clinic is closed on this date.")
                raise ConflictError(
                    f"Clinic is closed on {day_str}: {reason_text}",
                    "ERR_CLINIC_HOLIDAY",
                )
            active_count = conn.execute(
                """
                SELECT COUNT(*) AS n FROM bookings
                WHERE day = ? AND status IN ('requested', 'confirmed', 'called')
                """,
                (day_str,),
            ).fetchone()["n"]
            if int(active_count) >= int(cfg["slot_capacity"]):
                raise ConflictError(
                    "Booking capacity for this date is full. Please contact the clinic.",
                    "ERR_CAPACITY_FULL",
                )
            dup = conn.execute(
                """
                SELECT 1 FROM bookings
                WHERE day = ? AND phone = ? AND status IN ('requested', 'confirmed', 'called')
                """,
                (day_str, phone),
            ).fetchone()
            if dup:
                raise ConflictError(
                    "An active booking for this mobile number already exists for this date.",
                    "ERR_DUPLICATE_BOOKING",
                )
            next_token = conn.execute(
                "SELECT COALESCE(MAX(token), 0) + 1 AS n FROM bookings WHERE day = ?",
                (day_str,),
            ).fetchone()["n"]
            cur = conn.execute(
                """
                INSERT INTO bookings
                (token, name, phone, reason, status, day, shift, patient_key, created_at, updated_at, decided_by)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(next_token),
                    name,
                    phone,
                    reason,
                    initial_status,
                    day_str,
                    shift,
                    patient_key,
                    now_ts,
                    now_ts,
                    int(staff["id"]) if staff and auto_confirm else None,
                ),
            )
            booking_id = int(cur.lastrowid)
            self._audit(
                conn,
                actor_type="staff" if staff else "patient",
                actor_id=int(staff["id"]) if staff else None,  # type: ignore[arg-type]
                actor_name=str(staff["username"]) if staff else name,
                action="staff_booking_created" if staff else "booking_requested",
                booking_id=booking_id,
                detail=f"Token #{int(next_token):02d} ({day_str}, shift={shift}, {reason}) [{initial_status}]",
            )
        return {
            "id": booking_id,
            "token": int(next_token),
            "name": name,
            "phone": phone,
            "shift": shift,
            "status": initial_status,
            "day": day_str,
            "patientKey": patient_key,
            "patientUrl": f"/c/{self.slug}/patient/{patient_key}",
        }

    def export_bookings_csv(self, day_str: str | None = None) -> tuple[str, bytes]:
        self._ensure_schema_and_cleanup()
        with self._read() as conn:
            cfg = self._get_config_row(conn)
            target_day = day_str or _clinic_today(str(cfg["timezone"]))
            rows = conn.execute(
                """
                SELECT token, name, phone, reason, shift, status, day, created_at, updated_at, fee_status, notes
                FROM bookings
                WHERE day = ?
                ORDER BY token ASC
                """,
                (target_day,),
            ).fetchall()

        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            ["Token", "Name", "Phone", "Reason", "Shift", "Status", "Day", "CreatedAt", "UpdatedAt", "FeeStatus", "Notes"]
        )
        for r in rows:
            writer.writerow([
                r["token"],
                _safe_csv_cell(str(r["name"])),
                _safe_csv_cell(str(r["phone"])),
                _safe_csv_cell(str(r["reason"])),
                _safe_csv_cell(str(r["shift"])),
                _safe_csv_cell(str(r["status"])),
                str(r["day"]),
                datetime.fromtimestamp(int(r["created_at"])).isoformat(timespec="seconds"),
                datetime.fromtimestamp(int(r["updated_at"])).isoformat(timespec="seconds"),
                _safe_csv_cell(str(r["fee_status"])),
                _safe_csv_cell(str(r["notes"])),
            ])
        return target_day, buf.getvalue().encode("utf-8-sig")

    def create_backup_snapshot(self) -> bytes:
        with tempfile.TemporaryDirectory(prefix="qc-snap-") as tmp:
            snap_path = Path(tmp) / f"{self.slug}.sqlite3"
            with self._lock:
                src = self._connect()
                try:
                    dst = sqlite3.connect(snap_path)
                    try:
                        src.backup(dst)
                    finally:
                        dst.close()
                finally:
                    src.close()
            return snap_path.read_bytes()

    def get_patient_booking(self, patient_key: str) -> dict[str, object]:
        self._ensure_schema_and_cleanup()
        with self._read() as conn:
            cfg = self._get_config_row(conn)
            row = conn.execute(
                "SELECT * FROM bookings WHERE patient_key = ?",
                (patient_key,),
            ).fetchone()
            if not row:
                raise NotFoundError("Booking not found for this clinic.")

            row_shift = str(row["shift"]) if "shift" in row.keys() else "all"
            ahead_count = 0
            if row["status"] == "confirmed":
                if row_shift in ("morning", "evening"):
                    ahead_count = conn.execute(
                        """
                        SELECT COUNT(*) AS n FROM bookings
                        WHERE day = ? AND status = 'confirmed' AND token < ? AND shift IN (?, 'all')
                        """,
                        (row["day"], row["token"], row_shift),
                    ).fetchone()["n"]
                else:
                    ahead_count = conn.execute(
                        """
                        SELECT COUNT(*) AS n FROM bookings
                        WHERE day = ? AND status = 'confirmed' AND token < ?
                        """,
                        (row["day"], row["token"]),
                    ).fetchone()["n"]
            elif row["status"] == "requested":
                if row_shift in ("morning", "evening"):
                    ahead_count = conn.execute(
                        """
                        SELECT COUNT(*) AS n FROM bookings
                        WHERE day = ? AND status = 'confirmed' AND shift IN (?, 'all')
                        """,
                        (row["day"], row_shift),
                    ).fetchone()["n"]
                else:
                    ahead_count = conn.execute(
                        """
                        SELECT COUNT(*) AS n FROM bookings
                        WHERE day = ? AND status = 'confirmed'
                        """,
                        (row["day"],),
                    ).fetchone()["n"]

            current = conn.execute(
                """
                SELECT token, name FROM bookings
                WHERE day = ? AND status = 'called'
                ORDER BY updated_at DESC LIMIT 1
                """,
                (row["day"],),
            ).fetchone()

        minutes_per = int(cfg["minutes_per_patient"])
        est_minutes = (int(ahead_count) + (1 if current and row["status"] != "called" else 0)) * minutes_per
        return {
            "slug": self.slug,
            "clinic": {
                "name": str(cfg["name"]),
                "doctor": str(cfg["doctor"]),
                "hours": str(cfg["hours"]),
                "whatsapp": str(cfg["whatsapp"]),
                "minutesPerPatient": minutes_per,
            },
            "booking": {
                "id": int(row["id"]),
                "token": int(row["token"]),
                "name": str(row["name"]),
                "reason": str(row["reason"]),
                "shift": row_shift,
                "status": str(row["status"]),
                "day": str(row["day"]),
                "createdAt": int(row["created_at"]),
                "updatedAt": int(row["updated_at"]),
                "feeStatus": str(row["fee_status"]) if "fee_status" in row.keys() else "",
                "notes": str(row["notes"]),
            },
            "queuePosition": {
                "aheadCount": int(ahead_count),
                "approximateWaitMinutes": est_minutes if row["status"] in ("requested", "confirmed") else 0,
                "nowServingToken": int(current["token"]) if current else None,
            },
        }

    def patient_cancel_booking(self, patient_key: str) -> dict[str, object]:
        now_ts = _now()
        with self._write() as conn:
            row = conn.execute(
                "SELECT * FROM bookings WHERE patient_key = ?", (patient_key,)
            ).fetchone()
            if not row:
                raise NotFoundError("Booking not found for this clinic.")
            if row["status"] not in ("requested", "confirmed"):
                raise ConflictError(
                    f"Cannot cancel a booking that is already '{row['status']}'."
                )
            conn.execute(
                "UPDATE bookings SET status = 'cancelled', updated_at = ? WHERE id = ?",
                (now_ts, row["id"]),
            )
            self._audit(
                conn,
                actor_type="patient",
                actor_name=str(row["name"]),
                action="patient_cancelled",
                booking_id=int(row["id"]),
                detail=f"Patient cancelled token #{int(row['token']):02d}",
            )
        return {"ok": True, "status": "cancelled", "id": int(row["id"])}

    def transition_booking(
        self,
        *,
        booking_id: int,
        action: str,
        staff: dict[str, object],
        note: str = "",
        fee_status: str | None = None,
    ) -> dict[str, object]:
        self._ensure_schema_and_cleanup()
        now_ts = _now()
        clean_fee = validate_fee_status(fee_status) if fee_status is not None else None
        with self._write() as conn:
            cfg = self._get_config_row(conn)
            today = _clinic_today(str(cfg["timezone"]))
            row = conn.execute(
                "SELECT * FROM bookings WHERE id = ? AND day >= ?",
                (booking_id, today),
            ).fetchone()
            if not row:
                raise NotFoundError("Booking not found for today or upcoming days.")

            if action in ("call", "done", "no_show") and str(row["day"]) != today:
                raise ConflictError(
                    "Only today's bookings can be called, finished, or marked no-show.",
                    "ERR_WRONG_DAY",
                )

            current_status = str(row["status"])
            allowed = ALLOWED_TRANSITIONS.get(current_status, {})
            if action not in allowed:
                raise ConflictError(
                    f"Action '{action}' is not allowed when booking status is '{current_status}'."
                )
            next_status = allowed[action]

            if action == "call":
                active_called = conn.execute(
                    "SELECT id, token FROM bookings WHERE day = ? AND status = 'called'",
                    (today,),
                ).fetchone()
                if active_called:
                    raise ConflictError(
                        f"Patient #{int(active_called['token']):02d} is currently called. Finish or mark them first."
                    )

            clean_note = note.strip()[:160]
            conn.execute(
                """
                UPDATE bookings
                SET status = ?, updated_at = ?, decided_by = ?,
                    notes = CASE WHEN ? != '' THEN ? ELSE notes END,
                    fee_status = CASE WHEN ? IS NOT NULL THEN ? ELSE fee_status END
                WHERE id = ?
                """,
                (next_status, now_ts, int(staff["id"]), clean_note, clean_note, clean_fee, clean_fee or "", booking_id),
            )
            self._audit(
                conn,
                actor_type="staff",
                actor_id=int(staff["id"]),  # type: ignore[arg-type]
                actor_name=str(staff["username"]),
                action=f"booking_{action}",
                booking_id=booking_id,
                detail=f"Token #{int(row['token']):02d}: {current_status} -> {next_status}",
            )

        return {
            "id": int(row["id"]),
            "token": int(row["token"]),
            "name": str(row["name"]),
            "phone": str(row["phone"]),
            "day": str(row["day"]),
            "clinicName": str(cfg["name"]),
            "previousStatus": current_status,
            "status": next_status,
        }

    def update_booking_details(
        self,
        *,
        booking_id: int,
        staff: dict[str, object],
        note: str,
        fee_status: str,
    ) -> dict[str, object]:
        self._ensure_schema_and_cleanup()
        clean_fee = validate_fee_status(fee_status)
        clean_note = note.strip()[:160]
        now_ts = _now()
        with self._write() as conn:
            row = conn.execute("SELECT id, token FROM bookings WHERE id = ?", (booking_id,)).fetchone()
            if not row:
                raise NotFoundError("Booking not found.")
            conn.execute(
                "UPDATE bookings SET notes = ?, fee_status = ?, updated_at = ? WHERE id = ?",
                (clean_note, clean_fee, now_ts, booking_id),
            )
            self._audit(
                conn,
                actor_type="staff",
                actor_id=int(staff["id"]),  # type: ignore[arg-type]
                actor_name=str(staff["username"]),
                action="booking_note_updated",
                booking_id=booking_id,
                detail=f"Token #{int(row['token']):02d}: fee={clean_fee or 'unset'}",
            )
        return {"ok": True, "id": booking_id, "feeStatus": clean_fee, "notes": clean_note}

    def add_holiday(self, *, staff: dict[str, object], day_str: str, reason: str) -> dict[str, object]:
        self._ensure_schema_and_cleanup()
        with self._read() as conn:
            cfg = self._get_config_row(conn)
            today = _clinic_today(str(cfg["timezone"]))
        valid_day = validate_booking_day(day_str, today_str=today, max_ahead_days=60)
        clean_reason = reason.strip()[:100] or "Clinic closed"
        with self._write() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO clinic_holidays (day, reason, created_at) VALUES (?, ?, ?)",
                (valid_day, clean_reason, _now()),
            )
            self._audit(
                conn,
                actor_type="staff",
                actor_id=int(staff["id"]),  # type: ignore[arg-type]
                actor_name=str(staff["username"]),
                action="holiday_added",
                detail=f"{valid_day}: {clean_reason}",
            )
        return {"day": valid_day, "reason": clean_reason}

    def remove_holiday(self, *, staff: dict[str, object], day_str: str) -> None:
        self._ensure_schema_and_cleanup()
        with self._write() as conn:
            conn.execute("DELETE FROM clinic_holidays WHERE day = ?", (day_str,))
            self._audit(
                conn,
                actor_type="staff",
                actor_id=int(staff["id"]),  # type: ignore[arg-type]
                actor_name=str(staff["username"]),
                action="holiday_removed",
                detail=day_str,
            )

    def call_next_patient(self, *, staff: dict[str, object]) -> dict[str, object]:
        with self._read() as conn:
            cfg = self._get_config_row(conn)
            today = _clinic_today(str(cfg["timezone"]))
            active_called = conn.execute(
                "SELECT token FROM bookings WHERE day = ? AND status = 'called'", (today,)
            ).fetchone()
            if active_called:
                raise ConflictError(
                    f"Patient #{int(active_called['token']):02d} is currently called. Finish or mark them first."
                )
            nxt = conn.execute(
                """
                SELECT id FROM bookings
                WHERE day = ? AND status = 'confirmed'
                ORDER BY token ASC LIMIT 1
                """,
                (today,),
            ).fetchone()
            if not nxt:
                raise NotFoundError("No confirmed patients are waiting in the queue.")
        return self.transition_booking(
            booking_id=int(nxt["id"]), action="call", staff=staff
        )

    def advance_queue(self, *, staff: dict[str, object]) -> dict[str, object]:
        """Finish the currently called patient (if any) and call the next confirmed patient."""
        now_ts = _now()
        with self._write() as conn:
            cfg = self._get_config_row(conn)
            today = _clinic_today(str(cfg["timezone"]))
            active_called = conn.execute(
                "SELECT * FROM bookings WHERE day = ? AND status = 'called' ORDER BY updated_at DESC LIMIT 1",
                (today,),
            ).fetchone()
            nxt = conn.execute(
                "SELECT * FROM bookings WHERE day = ? AND status = 'confirmed' ORDER BY token ASC LIMIT 1",
                (today,),
            ).fetchone()
            if not active_called and not nxt:
                raise NotFoundError("No confirmed patients are waiting in the queue.")

            finished = None
            if active_called:
                conn.execute(
                    "UPDATE bookings SET status = 'done', updated_at = ?, decided_by = ? WHERE id = ?",
                    (now_ts, int(staff["id"]), active_called["id"]),
                )
                self._audit(
                    conn,
                    actor_type="staff",
                    actor_id=int(staff["id"]),  # type: ignore[arg-type]
                    actor_name=str(staff["username"]),
                    action="booking_done",
                    booking_id=int(active_called["id"]),
                    detail=f"Token #{int(active_called['token']):02d}: called -> done",
                )
                finished = {
                    "id": int(active_called["id"]),
                    "token": int(active_called["token"]),
                    "name": str(active_called["name"]),
                }

            called = None
            if nxt:
                conn.execute(
                    "UPDATE bookings SET status = 'called', updated_at = ?, decided_by = ? WHERE id = ?",
                    (now_ts, int(staff["id"]), nxt["id"]),
                )
                self._audit(
                    conn,
                    actor_type="staff",
                    actor_id=int(staff["id"]),  # type: ignore[arg-type]
                    actor_name=str(staff["username"]),
                    action="booking_call",
                    booking_id=int(nxt["id"]),
                    detail=f"Token #{int(nxt['token']):02d}: confirmed -> called",
                )
                called = {
                    "id": int(nxt["id"]),
                    "token": int(nxt["token"]),
                    "name": str(nxt["name"]),
                    "phone": str(nxt["phone"]),
                    "day": str(nxt["day"]),
                    "status": "called",
                }
        return {"finished": finished, "called": called}

    def clear_today_queue(self, *, staff: dict[str, object]) -> int:
        now_ts = _now()
        with self._write() as conn:
            cfg = self._get_config_row(conn)
            today = _clinic_today(str(cfg["timezone"]))
            cur = conn.execute(
                """
                UPDATE bookings
                SET status = 'cancelled', updated_at = ?, decided_by = ?
                WHERE day = ? AND status IN ('requested', 'confirmed', 'called')
                """,
                (now_ts, int(staff["id"]), today),
            )
            count = int(cur.rowcount or 0)
            self._audit(
                conn,
                actor_type="staff",
                actor_id=int(staff["id"]),  # type: ignore[arg-type]
                actor_name=str(staff["username"]),
                action="queue_cleared",
                detail=f"Cancelled {count} active booking(s) for {today}",
            )
            return count

    def update_settings(
        self,
        *,
        staff: dict[str, object],
        name: str,
        doctor: str,
        hours: str,
        whatsapp: str,
        capacity: int,
        minutes_per_patient: int,
        timezone_name: str,
        is_open: bool,
    ) -> None:
        now_ts = _now()
        with self._write() as conn:
            conn.execute(
                """
                UPDATE clinic_config
                SET name = ?, doctor = ?, hours = ?, whatsapp = ?,
                    slot_capacity = ?, minutes_per_patient = ?, timezone = ?,
                    is_open = ?, updated_at = ?
                WHERE id = 1
                """,
                (
                    name,
                    doctor,
                    hours,
                    whatsapp,
                    capacity,
                    minutes_per_patient,
                    timezone_name,
                    1 if is_open else 0,
                    now_ts,
                ),
            )
            self._audit(
                conn,
                actor_type="staff",
                actor_id=int(staff["id"]),  # type: ignore[arg-type]
                actor_name=str(staff["username"]),
                action="settings_updated",
                detail=f"capacity={capacity}, approx_min={minutes_per_patient}, open={is_open}",
            )

    def record_notification(self, *, booking_id: int, event_type: str, result: WhatsAppResult) -> None:
        self._ensure_schema_and_cleanup()
        with self._write() as conn:
            conn.execute(
                """
                INSERT INTO notification_logs
                (at, booking_id, channel, event_type, recipient_phone, template_name, status, provider_message_id, http_status, error_detail)
                VALUES (?, ?, 'whatsapp', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    _now(),
                    booking_id,
                    event_type,
                    result.recipient,
                    result.template_name,
                    result.status,
                    result.message_id,
                    result.http_status,
                    result.error_detail,
                ),
            )
            self._audit(
                conn,
                actor_type="system",
                action=f"whatsapp_{result.status}",
                booking_id=booking_id,
                detail=result.error_detail or f"template={result.template_name} id={result.message_id}",
            )

    def record_sms_notification(self, *, booking_id: int, event_type: str, result: SmsResult) -> None:
        self._ensure_schema_and_cleanup()
        with self._write() as conn:
            conn.execute(
                """
                INSERT INTO notification_logs
                (at, booking_id, channel, event_type, recipient_phone, template_name, status, provider_message_id, http_status, error_detail)
                VALUES (?, ?, 'sms', ?, ?, 'sms', ?, ?, ?, ?)
                """,
                (
                    _now(),
                    booking_id,
                    event_type,
                    result.recipient,
                    result.status,
                    result.message_id,
                    result.http_status,
                    result.error_detail,
                ),
            )
            self._audit(
                conn,
                actor_type="system",
                action=f"sms_{result.status}",
                booking_id=booking_id,
                detail=result.error_detail or f"id={result.message_id}",
            )


class RegistryStore:
    """Manages multi-clinic registry and strictly isolated per-clinic SQLite files."""

    def __init__(
        self,
        *,
        registry_path: Path,
        clinics_dir: Path,
        data_dir: Path,
        legacy_db_path: Path | None = None,
        session_ttl_seconds: int = 28800,
        default_timezone: str = "Asia/Kolkata",
    ) -> None:
        self.registry_path = registry_path
        self.clinics_dir = clinics_dir.resolve()
        self.data_dir = data_dir.resolve()
        self.legacy_db_path = legacy_db_path
        self.session_ttl_seconds = session_ttl_seconds
        self.default_timezone = default_timezone
        self._lock = threading.RLock()
        self._stores: OrderedDict[str, ClinicStore] = OrderedDict()

    def initialize(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.clinics_dir.mkdir(parents=True, exist_ok=True)
        self.registry_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS clinics (
                    slug TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    db_filename TEXT NOT NULL UNIQUE,
                    clinic_code TEXT,
                    created_at INTEGER NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS registry_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(clinics)")}
            if "clinic_code" not in cols:
                conn.execute("ALTER TABLE clinics ADD COLUMN clinic_code TEXT")
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_clinics_code ON clinics(clinic_code) WHERE clinic_code IS NOT NULL"
            )
        self._migrate_legacy_if_needed()
        self._ensure_clinic_codes()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.registry_path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=15000")
        return conn

    def _safe_clinic_db_path(self, db_filename: str) -> Path:
        candidate = (self.clinics_dir / db_filename).resolve()
        if candidate.parent != self.clinics_dir:
            raise StoreError("Invalid clinic database path.")
        return candidate

    def _migrate_legacy_if_needed(self) -> None:
        if not self.legacy_db_path or not self.legacy_db_path.exists():
            return
        slug = "greenfield"
        target_db = self._safe_clinic_db_path(f"{slug}.sqlite3")
        with self._lock:
            with self._connect() as reg:
                done = reg.execute(
                    "SELECT value FROM registry_meta WHERE key = 'legacy_migration_done'"
                ).fetchone()
                if done and done["value"] == "1":
                    return
                existing = reg.execute(
                    "SELECT 1 FROM clinics WHERE slug = ?", (slug,)
                ).fetchone()
            if existing or target_db.exists():
                with self._connect() as reg:
                    reg.execute(
                        "INSERT OR IGNORE INTO registry_meta (key, value) VALUES ('legacy_migration_done', '1')"
                    )
                return

            backup_dir = self.data_dir / "backups"
            backup_dir.mkdir(parents=True, exist_ok=True)
            backup_path = backup_dir / "legacy-queuecare-pre-migration.sqlite3"
            if not backup_path.exists():
                src = sqlite3.connect(f"file:{self.legacy_db_path}?mode=ro", uri=True)
                try:
                    dst = sqlite3.connect(backup_path)
                    try:
                        src.backup(dst)
                    finally:
                        dst.close()
                finally:
                    src.close()

            src = sqlite3.connect(f"file:{self.legacy_db_path}?mode=ro", uri=True)
            src.row_factory = sqlite3.Row
            try:
                cfg = src.execute("SELECT * FROM config WHERE id = 1").fetchone()
                clinic_name = str(cfg["name"]) if cfg else "Greenfield Family Clinic"
                doctor = str(cfg["doctor"]) if cfg else "Clinic team"
                hours = str(cfg["hours"]) if cfg else "9:00 AM – 1:00 PM"
                raw_wa = str(cfg["whatsapp"]) if cfg else ""
                try:
                    whatsapp = normalize_indian_mobile(raw_wa) if raw_wa.strip() else ""
                except ValidationError:
                    whatsapp = ""
                capacity = int(cfg["slot_capacity"]) if cfg else 50
                mins = int(cfg["minutes_per_patient"]) if cfg else 10
                tz = self.default_timezone

                store = ClinicStore(
                    slug=slug,
                    db_path=target_db,
                    session_ttl_seconds=self.session_ttl_seconds,
                    default_timezone=self.default_timezone,
                )
                store.initialize_schema(
                    clinic_name=clinic_name,
                    doctor=doctor,
                    hours=hours,
                    whatsapp=whatsapp,
                    capacity=capacity,
                    minutes_per_patient=mins,
                    timezone_name=tz,
                )

                auth_row = src.execute("SELECT salt, pin_hash FROM auth WHERE id = 1").fetchone()
                bookings_rows = src.execute("SELECT * FROM bookings ORDER BY id ASC").fetchall()
                session_rows = src.execute("SELECT * FROM sessions").fetchall()
                audit_rows = src.execute("SELECT * FROM audit ORDER BY id ASC").fetchall()

                with store._write() as dst:
                    staff_id: int | None = None
                    if auth_row:
                        cur = dst.execute(
                            """
                            INSERT INTO staff_accounts
                            (username, display_name, role, salt, pin_hash, active, created_at)
                            VALUES ('reception', 'Receptionist', 'owner', ?, ?, 1, ?)
                            """,
                            (auth_row["salt"], auth_row["pin_hash"], _now()),
                        )
                        staff_id = int(cur.lastrowid)

                    if staff_id is not None:
                        for s in session_rows:
                            if int(s["expires"]) > _now():
                                dst.execute(
                                    """
                                    INSERT OR IGNORE INTO sessions (token_hash, staff_id, created_at, expires_at)
                                    VALUES (?, ?, ?, ?)
                                    """,
                                    (s["token_hash"], staff_id, int(s["created"]), int(s["expires"])),
                                )

                    for b in bookings_rows:
                        try:
                            phone = normalize_indian_mobile(str(b["phone"]))
                        except ValidationError:
                            phone = str(b["phone"])
                        status = str(b["status"])
                        if status == "waiting":
                            status = "requested"
                        dst.execute(
                            """
                            INSERT INTO bookings
                            (id, token, name, phone, reason, status, day, patient_key, created_at, updated_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                int(b["id"]),
                                int(b["token"]),
                                str(b["name"]),
                                phone,
                                str(b["reason"]),
                                status,
                                str(b["day"]),
                                str(b["patient_key"]),
                                int(float(b["created"])),
                                int(float(b["updated"])),
                            ),
                        )

                    for a in audit_rows:
                        dst.execute(
                            """
                            INSERT INTO audit_log (at, actor_type, actor_name, action, booking_id, detail)
                            VALUES (?, 'system', 'migrated', ?, ?, ?)
                            """,
                            (int(a["at"]), str(a["action"]), a["booking_id"], str(a["detail"])),
                        )
                    store._audit(
                        dst,
                        actor_type="system",
                        actor_name="migration",
                        action="legacy_migrated",
                        detail="Migrated from legacy queuecare.sqlite3",
                    )

                with self._connect() as reg:
                    reg.execute(
                        """
                        INSERT INTO clinics (slug, name, db_filename, created_at, active)
                        VALUES (?, ?, ?, ?, 1)
                        """,
                        (slug, clinic_name, target_db.name, _now()),
                    )
                    reg.execute(
                        "INSERT OR REPLACE INTO registry_meta (key, value) VALUES ('legacy_migration_done', '1')"
                    )
            finally:
                src.close()

    def _generate_unique_code(self, conn: sqlite3.Connection, preferred: str = "") -> str:
        if preferred:
            exists = conn.execute(
                "SELECT 1 FROM clinics WHERE clinic_code = ?", (preferred,)
            ).fetchone()
            if not exists:
                return preferred
        for _ in range(50):
            candidate = str(100000 + secrets.randbelow(900000))
            if not conn.execute(
                "SELECT 1 FROM clinics WHERE clinic_code = ?", (candidate,)
            ).fetchone():
                return candidate
        raise StoreError("Could not allocate a unique clinic code.")

    def _ensure_clinic_codes(self) -> None:
        with self._lock:
            with self._connect() as conn:
                missing = conn.execute(
                    "SELECT slug FROM clinics WHERE clinic_code IS NULL OR clinic_code = ''"
                ).fetchall()
                for row in missing:
                    slug = str(row["slug"])
                    code = self._generate_unique_code(
                        conn, preferred="1001" if slug == "greenfield" else ""
                    )
                    conn.execute(
                        "UPDATE clinics SET clinic_code = ? WHERE slug = ?", (code, slug)
                    )

    def lookup_clinic(self, query_raw: str) -> dict[str, object] | None:
        kind, value = validate_clinic_lookup(query_raw)
        with self._connect() as conn:
            if kind == "code":
                row = conn.execute(
                    "SELECT slug, name, clinic_code, created_at FROM clinics WHERE clinic_code = ? AND active = 1",
                    (value,),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT slug, name, clinic_code, created_at FROM clinics WHERE slug = ? AND active = 1",
                    (value,),
                ).fetchone()
        if not row:
            return None
        return {
            "slug": str(row["slug"]),
            "name": str(row["name"]),
            "clinicCode": str(row["clinic_code"] or ""),
            "url": f"/c/{row['slug']}",
            "receptionUrl": f"/c/{row['slug']}/reception",
            "createdAt": int(row["created_at"]),
        }

    def get_clinic_code(self, slug: str) -> str:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT clinic_code FROM clinics WHERE slug = ? AND active = 1", (slug,)
            ).fetchone()
        return str(row["clinic_code"] or "") if row else ""

    def list_default_hint(self) -> dict[str, object] | None:
        """Return only the migrated default clinic summary for the local portal shortcut if present."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT slug, name, clinic_code FROM clinics WHERE slug = 'greenfield' AND active = 1"
            ).fetchone()
        if not row:
            return None
        return {
            "slug": str(row["slug"]),
            "name": str(row["name"]),
            "clinicCode": str(row["clinic_code"] or ""),
            "url": f"/c/{row['slug']}",
            "receptionUrl": f"/c/{row['slug']}/reception",
        }

    def create_clinic(
        self,
        *,
        slug_raw: str,
        clinic_name: str,
        doctor: str,
        hours: str,
        owner_username: str,
        owner_display_name: str,
        pin: str,
        whatsapp: str = "",
        capacity: int = 50,
        minutes_per_patient: int = 10,
    ) -> dict[str, object]:
        slug = validate_slug(slug_raw)
        username = validate_username(owner_username)
        validated_pin = validate_pin(pin)
        db_filename = f"{slug}.sqlite3"
        db_path = self._safe_clinic_db_path(db_filename)

        with self._lock:
            with self._connect() as reg:
                if reg.execute("SELECT 1 FROM clinics WHERE slug = ?", (slug,)).fetchone():
                    raise ConflictError("That clinic URL slug is already in use.")
                clinic_code = self._generate_unique_code(reg)

            if db_path.exists():
                raise ConflictError("That clinic storage already exists.")

            store = ClinicStore(
                slug=slug,
                db_path=db_path,
                session_ttl_seconds=self.session_ttl_seconds,
                default_timezone=self.default_timezone,
            )
            try:
                store.initialize_schema(
                    clinic_name=clinic_name,
                    doctor=doctor,
                    hours=hours,
                    whatsapp=whatsapp,
                    capacity=capacity,
                    minutes_per_patient=minutes_per_patient,
                    timezone_name=self.default_timezone,
                )
                auth_result = store.setup_first_staff(
                    username=username,
                    display_name=owner_display_name,
                    pin=validated_pin,
                )
                with self._connect() as reg:
                    reg.execute(
                        """
                        INSERT INTO clinics (slug, name, db_filename, clinic_code, created_at, active)
                        VALUES (?, ?, ?, ?, ?, 1)
                        """,
                        (slug, clinic_name, db_filename, clinic_code, _now()),
                    )
                self._stores[slug] = store
            except Exception:
                for p in (
                    db_path,
                    db_path.with_name(db_path.name + "-wal"),
                    db_path.with_name(db_path.name + "-shm"),
                ):
                    if p.exists():
                        try:
                            p.unlink()
                        except OSError:
                            pass
                raise

        return {
            "slug": slug,
            "name": clinic_name,
            "clinicCode": clinic_code,
            "url": f"/c/{slug}",
            "receptionUrl": f"/c/{slug}/reception",
            **auth_result,
        }

    def update_clinic_name_in_registry(self, slug: str, name: str) -> None:
        with self._lock:
            with self._connect() as reg:
                reg.execute("UPDATE clinics SET name = ? WHERE slug = ?", (name, slug))

    def get_clinic_store(self, slug_raw: str) -> ClinicStore:
        try:
            slug = validate_slug(slug_raw)
        except ValidationError as exc:
            raise NotFoundError(str(exc)) from exc

        with self._lock:
            cached = self._stores.get(slug)
            if cached and cached.db_path.exists():
                self._stores.move_to_end(slug)
                return cached
            with self._connect() as reg:
                row = reg.execute(
                    "SELECT db_filename FROM clinics WHERE slug = ? AND active = 1",
                    (slug,),
                ).fetchone()
            if not row:
                raise NotFoundError("Clinic not found.")
            db_path = self._safe_clinic_db_path(str(row["db_filename"]))
            if not db_path.exists():
                raise NotFoundError("Clinic database is unavailable.")
            store = ClinicStore(
                slug=slug,
                db_path=db_path,
                session_ttl_seconds=self.session_ttl_seconds,
                default_timezone=self.default_timezone,
            )
            self._stores[slug] = store
            while len(self._stores) > 128:
                self._stores.popitem(last=False)
            return store


def _safe_csv_cell(value: str) -> str:
    """Neutralize spreadsheet formula prefixes (=, +, -, @, tab, CR)."""
    if value and value[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def _public_booking_dict(row: sqlite3.Row) -> dict[str, object]:
    return {
        "id": int(row["id"]),
        "token": int(row["token"]),
        "name": str(row["name"]),
        "reason": str(row["reason"]),
        "shift": str(row["shift"]) if "shift" in row.keys() else "all",
        "status": str(row["status"]),
        "day": str(row["day"]),
        "createdAt": int(row["created_at"]),
        "updatedAt": int(row["updated_at"]),
    }


def _staff_booking_dict(row: sqlite3.Row) -> dict[str, object]:
    d = _public_booking_dict(row)
    d["phone"] = str(row["phone"])
    d["notes"] = str(row["notes"])
    d["feeStatus"] = str(row["fee_status"]) if "fee_status" in row.keys() else ""
    return d
