"""PostgreSQL schema-per-tenant storage backend (Neon / Supabase compatible)."""

from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
import csv
from datetime import datetime
import io
from pathlib import Path
import queue
import re
import secrets
import sqlite3
import tempfile
import threading
import time
from typing import Any, Callable, Iterator

from .db import (
    ACTIVE_STATUSES,
    ALLOWED_TRANSITIONS,
    AuthError,
    ConflictError,
    NotFoundError,
    StoreError,
    _clinic_today,
    _now,
    _safe_csv_cell,
)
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
    validate_booking_day,
    validate_clinic_lookup,
    validate_fee_status,
    validate_pin,
    validate_shift,
    validate_slug,
    validate_username,
)
from .whatsapp import WhatsAppResult

ConnectorFn = Callable[[str], Any]


def _default_pg_connector(dsn: str) -> Any:
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise RuntimeError(
            "PostgreSQL backend requires 'psycopg[binary]'. Run: pip install -r requirements.txt"
        ) from exc
    return psycopg.connect(
        dsn,
        row_factory=dict_row,
        connect_timeout=10,
        prepare_threshold=None,
    )


class _PgConnectionPool:
    """Thread-safe LIFO pool reusing warm psycopg connections for Neon/PgBouncer."""

    def __init__(self, dsn: str, max_size: int = 6) -> None:
        self._dsn = dsn
        self._pool: queue.LifoQueue[tuple[Any, float]] = queue.LifoQueue(maxsize=max_size)

    @staticmethod
    def _is_poolable(conn: Any) -> bool:
        return hasattr(conn, "broken") and hasattr(conn, "closed")

    @staticmethod
    def _close_quietly(conn: Any) -> None:
        try:
            conn.close()
        except Exception:
            pass

    @contextmanager
    def borrow(self, connector: ConnectorFn) -> Iterator[Any]:
        conn = None
        while True:
            try:
                candidate, last_used = self._pool.get_nowait()
            except queue.Empty:
                break
            if getattr(candidate, "closed", False) or getattr(candidate, "broken", False):
                self._close_quietly(candidate)
                continue
            if (time.monotonic() - last_used) > 90.0:
                try:
                    with candidate.cursor() as cur:
                        cur.execute("SELECT 1")
                    candidate.commit()
                    conn = candidate
                    break
                except Exception:
                    self._close_quietly(candidate)
                    continue
            conn = candidate
            break

        if conn is None:
            conn = connector(self._dsn)

        discard = False
        try:
            yield conn
        except Exception as exc:
            # Keep connection if it was only an application-level domain error rolled back by `with conn:`
            if not isinstance(exc, (StoreError, ValidationError)):
                discard = True
            raise
        finally:
            if (
                discard
                or not self._is_poolable(conn)
                or getattr(conn, "closed", False)
                or getattr(conn, "broken", False)
            ):
                self._close_quietly(conn)
            else:
                try:
                    self._pool.put_nowait((conn, time.monotonic()))
                except queue.Full:
                    self._close_quietly(conn)


_POOL_LOCK = threading.Lock()
_POOLS: dict[str, _PgConnectionPool] = {}


def _get_pool(dsn: str) -> _PgConnectionPool:
    with _POOL_LOCK:
        pool = _POOLS.get(dsn)
        if pool is None:
            pool = _PgConnectionPool(dsn)
            _POOLS[dsn] = pool
        return pool


@contextmanager
def _open_pg_conn(dsn: str, connector: ConnectorFn | None) -> Iterator[Any]:
    if connector is not None:
        conn = connector(dsn)
        try:
            yield conn
        finally:
            conn.close()
        return
    with _get_pool(dsn).borrow(_default_pg_connector) as conn:
        yield conn


def _schema_for_slug(slug: str) -> str:
    safe = "clinic_" + re.sub(r"[^a-z0-9]", "_", slug)
    if not re.fullmatch(r"clinic_[a-z0-9_]{2,42}", safe):
        raise StoreError("Invalid clinic schema identifier.")
    return safe


def _quote_ident(ident: str) -> str:
    if not re.fullmatch(r"[a-z_][a-z0-9_]{1,62}", ident):
        raise StoreError("Unsafe SQL identifier.")
    return f'"{ident}"'


def _as_bytes(val: Any) -> bytes:
    if isinstance(val, bytes):
        return val
    if isinstance(val, (bytearray, memoryview)):
        return bytes(val)
    return bytes(val)


def _public_booking_dict(row: dict[str, Any]) -> dict[str, object]:
    return {
        "id": int(row["id"]),
        "token": int(row["token"]),
        "name": str(row["name"]),
        "reason": str(row["reason"]),
        "shift": str(row.get("shift") or "all"),
        "status": str(row["status"]),
        "day": str(row["day"]),
        "createdAt": int(row["created_at"]),
        "updatedAt": int(row["updated_at"]),
    }


def _staff_booking_dict(row: dict[str, Any]) -> dict[str, object]:
    d = _public_booking_dict(row)
    d["phone"] = str(row["phone"])
    d["notes"] = str(row["notes"])
    d["feeStatus"] = str(row.get("fee_status") or "")
    return d


class PgRateLimiter:
    """PostgreSQL-backed sliding-window rate limiter with progressive lockouts."""

    def __init__(
        self,
        dsn: str,
        window_seconds: int = 300,
        connector: ConnectorFn | None = None,
    ) -> None:
        self._dsn = dsn
        self._window = window_seconds
        self._connector = connector
        self._lock = threading.Lock()
        self._init_tables()

    def _init_tables(self) -> None:
        with _open_pg_conn(self._dsn, self._connector) as conn:
            with conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "CREATE TABLE IF NOT EXISTS public.rate_limits (key TEXT NOT NULL, ts DOUBLE PRECISION NOT NULL)"
                    )
                    cur.execute(
                        "CREATE INDEX IF NOT EXISTS idx_pg_rate_limits_key_ts ON public.rate_limits(key, ts)"
                    )
                    cur.execute(
                        "CREATE TABLE IF NOT EXISTS public.rate_lockouts (key TEXT PRIMARY KEY, until_ts DOUBLE PRECISION NOT NULL, strikes INTEGER NOT NULL DEFAULT 0)"
                    )

    def check_and_record(
        self,
        key: str,
        *,
        max_attempts: int,
        record: bool = True,
        window_seconds: int | None = None,
    ) -> tuple[bool, int]:
        win = window_seconds or self._window
        now = time.time()
        cutoff = now - win
        with self._lock:
            with _open_pg_conn(self._dsn, self._connector) as conn:
                with conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            "SELECT until_ts FROM public.rate_lockouts WHERE key = %s",
                            (key,),
                        )
                        lock_row = cur.fetchone()
                        if lock_row and float(lock_row["until_ts"]) > now:
                            return False, max(1, int(float(lock_row["until_ts"]) - now) + 1)
                        cur.execute(
                            "DELETE FROM public.rate_limits WHERE key = %s AND ts <= %s",
                            (key, cutoff),
                        )
                        cur.execute(
                            "SELECT ts FROM public.rate_limits WHERE key = %s ORDER BY ts ASC",
                            (key,),
                        )
                        rows = cur.fetchall()
                        if len(rows) >= max_attempts:
                            oldest = float(rows[0]["ts"])
                            retry_after = max(1, int(win - (now - oldest)) + 1)
                            return False, retry_after
                        if record:
                            cur.execute(
                                "INSERT INTO public.rate_limits (key, ts) VALUES (%s, %s)",
                                (key, now),
                            )
                        return True, 0

    def is_limited(
        self, key: str, *, max_attempts: int, window_seconds: int | None = None
    ) -> tuple[bool, int]:
        allowed, retry_after = self.check_and_record(
            key, max_attempts=max_attempts, record=False, window_seconds=window_seconds
        )
        return (not allowed), retry_after

    def record_failure(
        self,
        key: str,
        *,
        max_attempts: int,
        window_seconds: int | None = None,
        max_lockout_seconds: int = 1800,
    ) -> tuple[bool, int]:
        win = window_seconds or self._window
        now = time.time()
        cutoff = now - win
        with self._lock:
            with _open_pg_conn(self._dsn, self._connector) as conn:
                with conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            "DELETE FROM public.rate_limits WHERE key = %s AND ts <= %s",
                            (key, cutoff),
                        )
                        cur.execute(
                            "INSERT INTO public.rate_limits (key, ts) VALUES (%s, %s)",
                            (key, now),
                        )
                        cur.execute(
                            "SELECT COUNT(*) AS n FROM public.rate_limits WHERE key = %s",
                            (key,),
                        )
                        count = int(cur.fetchone()["n"])
                        if count >= max_attempts:
                            cur.execute(
                                "SELECT strikes FROM public.rate_lockouts WHERE key = %s",
                                (key,),
                            )
                            row = cur.fetchone()
                            strikes = (int(row["strikes"]) if row else 0) + 1
                            lock_duration = min(
                                max_lockout_seconds, win * (2 ** min(3, strikes - 1))
                            )
                            until_ts = now + lock_duration
                            cur.execute(
                                """
                                INSERT INTO public.rate_lockouts (key, until_ts, strikes)
                                VALUES (%s, %s, %s)
                                ON CONFLICT (key) DO UPDATE
                                SET until_ts = EXCLUDED.until_ts, strikes = EXCLUDED.strikes
                                """,
                                (key, until_ts, strikes),
                            )
                            return True, int(lock_duration)
                        return False, 0

    def record(self, key: str) -> None:
        self.check_and_record(key, max_attempts=10**9, record=True)

    def reset(self, key: str) -> None:
        with self._lock:
            with _open_pg_conn(self._dsn, self._connector) as conn:
                with conn:
                    with conn.cursor() as cur:
                        cur.execute("DELETE FROM public.rate_limits WHERE key = %s", (key,))
                        cur.execute("DELETE FROM public.rate_lockouts WHERE key = %s", (key,))


class PgClinicStore:
    """Strictly isolated PostgreSQL schema store for a single clinic tenant."""

    def __init__(
        self,
        *,
        slug: str,
        dsn: str,
        schema_name: str,
        session_ttl_seconds: int = 28800,
        default_timezone: str = "Asia/Kolkata",
        connector: ConnectorFn | None = None,
    ) -> None:
        self.slug = slug
        self._dsn = dsn
        self.schema_name = schema_name
        self._quoted_schema = _quote_ident(schema_name)
        self.session_ttl_seconds = session_ttl_seconds
        self.default_timezone = default_timezone
        self._connector = connector
        self._lock = threading.RLock()
        self._meta_cache: tuple[dict[str, object], float] | None = None
        self._auto_close_cache: tuple[str, float] | None = None

    @contextmanager
    def _tx(self) -> Iterator[Any]:
        with _open_pg_conn(self._dsn, self._connector) as conn:
            with conn:
                with conn.cursor() as cur:
                    cur.execute(f"SET LOCAL search_path TO {self._quoted_schema}")
                    yield cur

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
        tz = timezone_name or self.default_timezone
        now_ts = _now()
        with _open_pg_conn(self._dsn, self._connector) as conn:
            with conn:
                with conn.cursor() as cur:
                    cur.execute(f"CREATE SCHEMA IF NOT EXISTS {self._quoted_schema}")
                    cur.execute(f"SET LOCAL search_path TO {self._quoted_schema}")
                    cur.execute(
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
                            updated_at BIGINT NOT NULL
                        )
                        """
                    )
                    cur.execute(
                        """
                        INSERT INTO clinic_config
                        (id, name, doctor, hours, whatsapp, slot_capacity, minutes_per_patient, timezone, is_open, updated_at)
                        VALUES (1, %s, %s, %s, %s, %s, %s, %s, 1, %s)
                        ON CONFLICT (id) DO NOTHING
                        """,
                        (clinic_name, doctor, hours, whatsapp, capacity, minutes_per_patient, tz, now_ts),
                    )
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS staff_accounts (
                            id SERIAL PRIMARY KEY,
                            username TEXT NOT NULL UNIQUE,
                            display_name TEXT NOT NULL,
                            role TEXT NOT NULL CHECK (role IN ('owner', 'reception')),
                            salt BYTEA NOT NULL,
                            pin_hash BYTEA NOT NULL,
                            active INTEGER NOT NULL DEFAULT 1,
                            created_at BIGINT NOT NULL,
                            last_login_at BIGINT
                        )
                        """
                    )
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS sessions (
                            token_hash TEXT PRIMARY KEY,
                            staff_id INTEGER NOT NULL REFERENCES staff_accounts(id) ON DELETE CASCADE,
                            created_at BIGINT NOT NULL,
                            expires_at BIGINT NOT NULL
                        )
                        """
                    )
                    cur.execute(
                        "CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions(expires_at)"
                    )
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS bookings (
                            id SERIAL PRIMARY KEY,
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
                            created_at BIGINT NOT NULL,
                            updated_at BIGINT NOT NULL,
                            decided_by INTEGER REFERENCES staff_accounts(id),
                            notes TEXT NOT NULL DEFAULT '',
                            fee_status TEXT NOT NULL DEFAULT '',
                            UNIQUE(day, token)
                        )
                        """
                    )
                    cur.execute(
                        "CREATE INDEX IF NOT EXISTS idx_bookings_day_status_token ON bookings(day, status, token)"
                    )
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS clinic_holidays (
                            day TEXT PRIMARY KEY,
                            reason TEXT NOT NULL DEFAULT '',
                            created_at BIGINT NOT NULL
                        )
                        """
                    )
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS audit_log (
                            id SERIAL PRIMARY KEY,
                            at BIGINT NOT NULL,
                            actor_type TEXT NOT NULL,
                            actor_id INTEGER,
                            actor_name TEXT NOT NULL DEFAULT '',
                            action TEXT NOT NULL,
                            booking_id INTEGER,
                            detail TEXT NOT NULL DEFAULT ''
                        )
                        """
                    )
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS notification_logs (
                            id SERIAL PRIMARY KEY,
                            at BIGINT NOT NULL,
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
        cur: Any,
        *,
        actor_type: str,
        action: str,
        actor_id: int | None = None,
        actor_name: str = "",
        booking_id: int | None = None,
        detail: str = "",
    ) -> None:
        cur.execute(
            """
            INSERT INTO audit_log (at, actor_type, actor_id, actor_name, action, booking_id, detail)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (_now(), actor_type, actor_id, actor_name[:60], action, booking_id, detail[:250]),
        )

    def _get_config_row(self, cur: Any) -> dict[str, Any]:
        cur.execute("SELECT * FROM clinic_config WHERE id = 1")
        row = cur.fetchone()
        if not row:
            raise NotFoundError("Clinic configuration is missing.")
        return row

    def _auto_close_past(self, cur: Any, today: str, *, force: bool = False) -> None:
        now_mono = time.monotonic()
        if (
            not force
            and self._auto_close_cache is not None
            and self._auto_close_cache[0] == today
            and (now_mono - self._auto_close_cache[1]) < 300.0
        ):
            return
        cur.execute(
            """
            UPDATE bookings
            SET status = 'cancelled', updated_at = %s,
                notes = CASE WHEN notes = '' THEN 'Auto-closed (past date)' ELSE notes END
            WHERE day < %s AND status IN ('requested', 'confirmed', 'called')
            """,
            (_now(), today),
        )
        count = int(getattr(cur, "rowcount", 0) or 0)
        if count:
            self._audit(
                cur,
                actor_type="system",
                actor_name="auto-close",
                action="auto_closed_past_bookings",
                detail=f"Auto-closed {count} past booking(s) before {today}",
            )
        self._auto_close_cache = (today, now_mono)

    def get_clinic_meta(self) -> dict[str, object]:
        now_mono = time.monotonic()
        if self._meta_cache and (now_mono - self._meta_cache[1]) < 60.0:
            return dict(self._meta_cache[0])
        with self._tx() as cur:
            cur.execute("SELECT name, doctor, hours, whatsapp FROM clinic_config WHERE id = 1")
            row = cur.fetchone()
            if not row:
                raise NotFoundError("Clinic configuration is missing.")
            meta: dict[str, object] = {
                "name": str(row["name"]),
                "doctor": str(row["doctor"]),
                "hours": str(row["hours"]),
                "whatsapp": str(row["whatsapp"]),
            }
        self._meta_cache = (meta, now_mono)
        return dict(meta)

    def is_configured(self) -> bool:
        with self._tx() as cur:
            cur.execute("SELECT 1 FROM staff_accounts WHERE active = 1 LIMIT 1")
            return bool(cur.fetchone())

    def setup_first_staff(
        self, *, username: str, display_name: str, pin: str
    ) -> dict[str, object]:
        now_ts = _now()
        salt, pin_hash = hash_secret(pin)
        raw_token, token_hash = new_session_token()
        expires_at = now_ts + self.session_ttl_seconds

        with self._tx() as cur:
            cur.execute("SELECT 1 FROM staff_accounts LIMIT 1")
            if cur.fetchone():
                raise ConflictError("Staff setup is already complete for this clinic.")
            cur.execute(
                """
                INSERT INTO staff_accounts
                (username, display_name, role, salt, pin_hash, active, created_at, last_login_at)
                VALUES (%s, %s, 'owner', %s, %s, 1, %s, %s)
                RETURNING id
                """,
                (username, display_name, salt, pin_hash, now_ts, now_ts),
            )
            staff_id = int(cur.fetchone()["id"])
            cur.execute(
                "INSERT INTO sessions (token_hash, staff_id, created_at, expires_at) VALUES (%s, %s, %s, %s)",
                (token_hash, staff_id, now_ts, expires_at),
            )
            self._audit(
                cur,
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
        with self._tx() as cur:
            cur.execute("SELECT * FROM staff_accounts WHERE active = 1 ORDER BY id")
            active_accounts = cur.fetchall()
            if not active_accounts:
                raise ConflictError("Clinic staff setup has not been completed yet.")

            account = None
            if username:
                norm_user = username.strip().lower()
                for row in active_accounts:
                    if row["username"] == norm_user:
                        account = row
                        break
            elif len(active_accounts) == 1:
                account = active_accounts[0]

            if not account or not verify_secret(
                pin, _as_bytes(account["salt"]), _as_bytes(account["pin_hash"])
            ):
                self._audit(
                    cur,
                    actor_type="staff",
                    actor_name=(username or "unknown").strip().lower()[:60],
                    action="staff_login_failed",
                    detail="Invalid credentials",
                )
                raise AuthError("Staff credentials did not match.")

            raw_token, token_hash = new_session_token()
            expires_at = now_ts + self.session_ttl_seconds
            cur.execute("DELETE FROM sessions WHERE expires_at <= %s", (now_ts,))
            cur.execute(
                "INSERT INTO sessions (token_hash, staff_id, created_at, expires_at) VALUES (%s, %s, %s, %s)",
                (token_hash, account["id"], now_ts, expires_at),
            )
            cur.execute(
                "UPDATE staff_accounts SET last_login_at = %s WHERE id = %s",
                (now_ts, account["id"]),
            )
            self._audit(
                cur,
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
        with self._tx() as cur:
            cur.execute(
                """
                SELECT s.expires_at, a.id AS staff_id, a.username, a.display_name, a.role, a.active
                FROM sessions s
                JOIN staff_accounts a ON a.id = s.staff_id
                WHERE s.token_hash = %s
                """,
                (digest,),
            )
            row = cur.fetchone()
            if not row:
                return None
            if int(row["expires_at"]) <= now_ts or int(row["active"]) != 1:
                cur.execute("DELETE FROM sessions WHERE token_hash = %s", (digest,))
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
        with self._tx() as cur:
            cur.execute("DELETE FROM sessions WHERE token_hash = %s", (digest,))
            if staff:
                self._audit(
                    cur,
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
        with self._tx() as cur:
            cur.execute("SELECT 1 FROM staff_accounts WHERE username = %s", (username,))
            if cur.fetchone():
                raise ConflictError("A staff account with that username already exists.")
            cur.execute(
                """
                INSERT INTO staff_accounts
                (username, display_name, role, salt, pin_hash, active, created_at)
                VALUES (%s, %s, %s, %s, %s, 1, %s)
                RETURNING id
                """,
                (username, display_name, role, salt, pin_hash, now_ts),
            )
            staff_id = int(cur.fetchone()["id"])
            self._audit(
                cur,
                actor_type="staff",
                actor_id=int(actor["id"]),  # type: ignore[arg-type]
                actor_name=str(actor["username"]),
                action="staff_account_created",
                detail=f"Created {role} account '{username}'",
            )
        return {"id": staff_id, "username": username, "displayName": display_name, "role": role}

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
        with self._tx() as cur:
            cur.execute(
                "SELECT salt, pin_hash FROM staff_accounts WHERE id = %s AND active = 1",
                (staff_id,),
            )
            row = cur.fetchone()
            if not row or not verify_secret(
                current_pin, _as_bytes(row["salt"]), _as_bytes(row["pin_hash"])
            ):
                raise AuthError("Current staff PIN did not match.")
            new_salt, new_hash = hash_secret(new_pin)
            cur.execute(
                "UPDATE staff_accounts SET salt = %s, pin_hash = %s WHERE id = %s",
                (new_salt, new_hash, staff_id),
            )
            cur.execute(
                "DELETE FROM sessions WHERE staff_id = %s AND token_hash != %s",
                (staff_id, keep_hash),
            )
            self._audit(
                cur,
                actor_type="staff",
                actor_id=staff_id,
                actor_name=str(staff["username"]),
                action="staff_pin_changed",
                detail="PIN updated; other sessions revoked",
            )

    def get_public_state(
        self, *, target_day: str | None = None, shift_filter: str = "all"
    ) -> dict[str, object]:
        shift_val = validate_shift(shift_filter)
        with self._tx() as cur:
            cfg = self._get_config_row(cur)
            today = _clinic_today(str(cfg["timezone"]))
            self._auto_close_past(cur, today)
            day_str = validate_booking_day(target_day, today_str=today)
            cur.execute(
                """
                SELECT id, token, name, reason, status, day, shift, created_at, updated_at
                FROM bookings
                WHERE day = %s AND status = 'confirmed'
                ORDER BY token ASC
                """,
                (day_str,),
            )
            all_confirmed = cur.fetchall()
            cur.execute(
                """
                SELECT id, token, name, reason, status, day, shift, created_at, updated_at
                FROM bookings
                WHERE day = %s AND status = 'called'
                ORDER BY updated_at DESC LIMIT 1
                """,
                (day_str,),
            )
            current = cur.fetchone()
            cur.execute(
                "SELECT shift FROM bookings WHERE day = %s AND status = 'requested'",
                (day_str,),
            )
            pending_rows = cur.fetchall()
            cur.execute(
                "SELECT COUNT(*) AS n FROM bookings WHERE day = %s AND status IN ('requested','confirmed','called')",
                (day_str,),
            )
            active_count = int(cur.fetchone()["n"])
            cur.execute(
                "SELECT day, reason FROM clinic_holidays WHERE day >= %s ORDER BY day ASC",
                (today,),
            )
            holidays_rows = cur.fetchall()
            cur.execute(
                "SELECT reason FROM clinic_holidays WHERE day = %s", (day_str,)
            )
            holiday_today = cur.fetchone()
            cur.execute("SELECT COUNT(*) AS n FROM staff_accounts WHERE active = 1")
            staff_count = int(cur.fetchone()["n"])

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
            "configured": staff_count > 0,
            "staffCount": staff_count,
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
                "activeUsed": active_count,
                "remainingCapacity": max(0, capacity - active_count),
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
        shift_val = validate_shift(shift_filter)
        with self._tx() as cur:
            cfg = self._get_config_row(cur)
            today = _clinic_today(str(cfg["timezone"]))
            self._auto_close_past(cur, today)
            day_str = validate_booking_day(target_day, today_str=today)
            cur.execute(
                """
                SELECT id, token, name, phone, reason, status, day, shift, created_at, updated_at, notes, fee_status
                FROM bookings
                WHERE day = %s
                ORDER BY token ASC
                """,
                (day_str,),
            )
            rows = cur.fetchall()
            cur.execute(
                "SELECT day, reason FROM clinic_holidays WHERE day >= %s ORDER BY day ASC",
                (today,),
            )
            holidays_rows = cur.fetchall()
            cur.execute(
                """
                SELECT id, username, display_name, role, active, created_at, last_login_at
                FROM staff_accounts
                ORDER BY id ASC
                """
            )
            staff_rows = cur.fetchall()
            cur.execute(
                """
                SELECT id, at, actor_type, actor_name, action, booking_id, detail
                FROM audit_log
                ORDER BY id DESC LIMIT 40
                """
            )
            audit_rows = cur.fetchall()
            cur.execute(
                """
                SELECT id, at, booking_id, channel, event_type, recipient_phone, template_name, status, provider_message_id, http_status, error_detail
                FROM notification_logs
                ORDER BY id DESC LIMIT 30
                """
            )
            notif_rows = cur.fetchall()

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
        now_ts = _now()
        patient_key = new_patient_key()
        initial_status = "confirmed" if auto_confirm else "requested"
        with self._tx() as cur:
            cfg = self._get_config_row(cur)
            if not bool(cfg["is_open"]) and not staff:
                raise ConflictError("Bookings are currently paused by the clinic.", "ERR_CLINIC_PAUSED")
            today = _clinic_today(str(cfg["timezone"]))
            self._auto_close_past(cur, today)
            day_str = validate_booking_day(visit_day, today_str=today)
            cur.execute("SELECT reason FROM clinic_holidays WHERE day = %s", (day_str,))
            holiday = cur.fetchone()
            if holiday and not staff:
                reason_text = str(holiday["reason"] or "Clinic is closed on this date.")
                raise ConflictError(
                    f"Clinic is closed on {day_str}: {reason_text}",
                    "ERR_CLINIC_HOLIDAY",
                )
            cur.execute(
                "SELECT COUNT(*) AS n FROM bookings WHERE day = %s AND status IN ('requested', 'confirmed', 'called')",
                (day_str,),
            )
            active_count = int(cur.fetchone()["n"])
            if active_count >= int(cfg["slot_capacity"]):
                raise ConflictError(
                    "Booking capacity for this date is full. Please contact the clinic.",
                    "ERR_CAPACITY_FULL",
                )
            cur.execute(
                "SELECT 1 FROM bookings WHERE day = %s AND phone = %s AND status IN ('requested', 'confirmed', 'called')",
                (day_str, phone),
            )
            if cur.fetchone():
                raise ConflictError(
                    "An active booking for this mobile number already exists for this date.",
                    "ERR_DUPLICATE_BOOKING",
                )
            # Lock bookings table for this transaction so token allocation is race-free in PostgreSQL
            cur.execute(
                "LOCK TABLE bookings IN SHARE ROW EXCLUSIVE MODE"
            )
            cur.execute(
                "SELECT COALESCE(MAX(token), 0) + 1 AS n FROM bookings WHERE day = %s",
                (day_str,),
            )
            next_token = int(cur.fetchone()["n"])
            cur.execute(
                """
                INSERT INTO bookings
                (token, name, phone, reason, status, day, shift, patient_key, created_at, updated_at, decided_by)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    next_token,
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
            booking_id = int(cur.fetchone()["id"])
            self._audit(
                cur,
                actor_type="staff" if staff else "patient",
                actor_id=int(staff["id"]) if staff else None,  # type: ignore[arg-type]
                actor_name=str(staff["username"]) if staff else name,
                action="staff_booking_created" if staff else "booking_requested",
                booking_id=booking_id,
                detail=f"Token #{next_token:02d} ({day_str}, shift={shift}, {reason}) [{initial_status}]",
            )
        return {
            "id": booking_id,
            "token": next_token,
            "name": name,
            "phone": phone,
            "shift": shift,
            "status": initial_status,
            "day": day_str,
            "patientKey": patient_key,
            "patientUrl": f"/c/{self.slug}/patient/{patient_key}",
        }

    def export_bookings_csv(self, day_str: str | None = None) -> tuple[str, bytes]:
        with self._tx() as cur:
            cfg = self._get_config_row(cur)
            target_day = day_str or _clinic_today(str(cfg["timezone"]))
            cur.execute(
                """
                SELECT token, name, phone, reason, shift, status, day, created_at, updated_at, fee_status, notes
                FROM bookings
                WHERE day = %s
                ORDER BY token ASC
                """,
                (target_day,),
            )
            rows = cur.fetchall()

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
        """Export this clinic's schema into a portable SQLite3 backup file."""
        with self._tx() as cur:
            cfg = self._get_config_row(cur)
            cur.execute("SELECT * FROM bookings ORDER BY id ASC")
            bookings = cur.fetchall()
            cur.execute("SELECT * FROM clinic_holidays ORDER BY day ASC")
            holidays = cur.fetchall()
            cur.execute("SELECT * FROM audit_log ORDER BY id ASC")
            audits = cur.fetchall()
            cur.execute("SELECT * FROM notification_logs ORDER BY id ASC")
            notifs = cur.fetchall()

        with tempfile.TemporaryDirectory(prefix="qc-pg-snap-") as tmp:
            snap_path = Path(tmp) / f"{self.slug}.sqlite3"
            from .db import ClinicStore

            tmp_store = ClinicStore(slug=self.slug, db_path=snap_path)
            tmp_store.initialize_schema(
                clinic_name=str(cfg["name"]),
                doctor=str(cfg["doctor"]),
                hours=str(cfg["hours"]),
                whatsapp=str(cfg["whatsapp"]),
                capacity=int(cfg["slot_capacity"]),
                minutes_per_patient=int(cfg["minutes_per_patient"]),
                timezone_name=str(cfg["timezone"]),
            )
            with tmp_store._write() as dst:
                for b in bookings:
                    dst.execute(
                        """
                        INSERT INTO bookings (id, token, name, phone, reason, status, day, shift, patient_key, created_at, updated_at, notes, fee_status)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            int(b["id"]),
                            int(b["token"]),
                            str(b["name"]),
                            str(b["phone"]),
                            str(b["reason"]),
                            str(b["status"]),
                            str(b["day"]),
                            str(b["shift"]),
                            str(b["patient_key"]),
                            int(b["created_at"]),
                            int(b["updated_at"]),
                            str(b["notes"]),
                            str(b["fee_status"]),
                        ),
                    )
                for h in holidays:
                    dst.execute(
                        "INSERT INTO clinic_holidays (day, reason, created_at) VALUES (?, ?, ?)",
                        (str(h["day"]), str(h["reason"]), int(h["created_at"])),
                    )
                for a in audits:
                    dst.execute(
                        "INSERT INTO audit_log (id, at, actor_type, actor_name, action, booking_id, detail) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (int(a["id"]), int(a["at"]), str(a["actor_type"]), str(a["actor_name"]), str(a["action"]), a["booking_id"], str(a["detail"])),
                    )
                for n in notifs:
                    dst.execute(
                        "INSERT INTO notification_logs (id, at, booking_id, channel, event_type, recipient_phone, template_name, status, provider_message_id, http_status, error_detail) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (int(n["id"]), int(n["at"]), n["booking_id"], str(n["channel"]), str(n["event_type"]), str(n["recipient_phone"]), str(n["template_name"]), str(n["status"]), str(n["provider_message_id"]), n["http_status"], str(n["error_detail"])),
                    )
            return snap_path.read_bytes()

    def get_patient_booking(self, patient_key: str) -> dict[str, object]:
        with self._tx() as cur:
            cfg = self._get_config_row(cur)
            cur.execute("SELECT * FROM bookings WHERE patient_key = %s", (patient_key,))
            row = cur.fetchone()
            if not row:
                raise NotFoundError("Booking not found for this clinic.")
            row_shift = str(row["shift"] or "all")
            ahead_count = 0
            if row["status"] == "confirmed":
                if row_shift in ("morning", "evening"):
                    cur.execute(
                        "SELECT COUNT(*) AS n FROM bookings WHERE day = %s AND status = 'confirmed' AND token < %s AND shift IN (%s, 'all')",
                        (row["day"], row["token"], row_shift),
                    )
                else:
                    cur.execute(
                        "SELECT COUNT(*) AS n FROM bookings WHERE day = %s AND status = 'confirmed' AND token < %s",
                        (row["day"], row["token"]),
                    )
                ahead_count = int(cur.fetchone()["n"])
            elif row["status"] == "requested":
                if row_shift in ("morning", "evening"):
                    cur.execute(
                        "SELECT COUNT(*) AS n FROM bookings WHERE day = %s AND status = 'confirmed' AND shift IN (%s, 'all')",
                        (row["day"], row_shift),
                    )
                else:
                    cur.execute(
                        "SELECT COUNT(*) AS n FROM bookings WHERE day = %s AND status = 'confirmed'",
                        (row["day"],),
                    )
                ahead_count = int(cur.fetchone()["n"])

            cur.execute(
                "SELECT token, name FROM bookings WHERE day = %s AND status = 'called' ORDER BY updated_at DESC LIMIT 1",
                (row["day"],),
            )
            current = cur.fetchone()

        minutes_per = int(cfg["minutes_per_patient"])
        est_minutes = (ahead_count + (1 if current and row["status"] != "called" else 0)) * minutes_per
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
                "feeStatus": str(row["fee_status"] or ""),
                "notes": str(row["notes"]),
            },
            "queuePosition": {
                "aheadCount": ahead_count,
                "approximateWaitMinutes": est_minutes if row["status"] in ("requested", "confirmed") else 0,
                "nowServingToken": int(current["token"]) if current else None,
            },
        }

    def patient_cancel_booking(self, patient_key: str) -> dict[str, object]:
        now_ts = _now()
        with self._tx() as cur:
            cur.execute("SELECT * FROM bookings WHERE patient_key = %s", (patient_key,))
            row = cur.fetchone()
            if not row:
                raise NotFoundError("Booking not found for this clinic.")
            if row["status"] not in ("requested", "confirmed"):
                raise ConflictError(f"Cannot cancel a booking that is already '{row['status']}'.")
            cur.execute(
                "UPDATE bookings SET status = 'cancelled', updated_at = %s WHERE id = %s",
                (now_ts, row["id"]),
            )
            self._audit(
                cur,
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
        now_ts = _now()
        clean_fee = validate_fee_status(fee_status) if fee_status is not None else None
        with self._tx() as cur:
            cfg = self._get_config_row(cur)
            today = _clinic_today(str(cfg["timezone"]))
            cur.execute(
                "SELECT * FROM bookings WHERE id = %s AND day >= %s",
                (booking_id, today),
            )
            row = cur.fetchone()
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
                cur.execute(
                    "SELECT id, token FROM bookings WHERE day = %s AND status = 'called'",
                    (today,),
                )
                active_called = cur.fetchone()
                if active_called:
                    raise ConflictError(
                        f"Patient #{int(active_called['token']):02d} is currently called. Finish or mark them first."
                    )
            clean_note = note.strip()[:160]
            cur.execute(
                """
                UPDATE bookings
                SET status = %s, updated_at = %s, decided_by = %s,
                    notes = CASE WHEN %s != '' THEN %s ELSE notes END,
                    fee_status = COALESCE(CAST(%s AS TEXT), fee_status)
                WHERE id = %s
                """,
                (next_status, now_ts, int(staff["id"]), clean_note, clean_note, clean_fee, booking_id),
            )
            self._audit(
                cur,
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
        clean_fee = validate_fee_status(fee_status)
        clean_note = note.strip()[:160]
        now_ts = _now()
        with self._tx() as cur:
            cur.execute("SELECT id, token FROM bookings WHERE id = %s", (booking_id,))
            row = cur.fetchone()
            if not row:
                raise NotFoundError("Booking not found.")
            cur.execute(
                "UPDATE bookings SET notes = %s, fee_status = %s, updated_at = %s WHERE id = %s",
                (clean_note, clean_fee, now_ts, booking_id),
            )
            self._audit(
                cur,
                actor_type="staff",
                actor_id=int(staff["id"]),  # type: ignore[arg-type]
                actor_name=str(staff["username"]),
                action="booking_note_updated",
                booking_id=booking_id,
                detail=f"Token #{int(row['token']):02d}: fee={clean_fee or 'unset'}",
            )
        return {"ok": True, "id": booking_id, "feeStatus": clean_fee, "notes": clean_note}

    def add_holiday(self, *, staff: dict[str, object], day_str: str, reason: str) -> dict[str, object]:
        with self._tx() as cur:
            cfg = self._get_config_row(cur)
            today = _clinic_today(str(cfg["timezone"]))
            valid_day = validate_booking_day(day_str, today_str=today, max_ahead_days=60)
            clean_reason = reason.strip()[:100] or "Clinic closed"
            cur.execute(
                """
                INSERT INTO clinic_holidays (day, reason, created_at) VALUES (%s, %s, %s)
                ON CONFLICT (day) DO UPDATE SET reason = EXCLUDED.reason
                """,
                (valid_day, clean_reason, _now()),
            )
            self._audit(
                cur,
                actor_type="staff",
                actor_id=int(staff["id"]),  # type: ignore[arg-type]
                actor_name=str(staff["username"]),
                action="holiday_added",
                detail=f"{valid_day}: {clean_reason}",
            )
        return {"day": valid_day, "reason": clean_reason}

    def remove_holiday(self, *, staff: dict[str, object], day_str: str) -> None:
        with self._tx() as cur:
            cur.execute("DELETE FROM clinic_holidays WHERE day = %s", (day_str,))
            self._audit(
                cur,
                actor_type="staff",
                actor_id=int(staff["id"]),  # type: ignore[arg-type]
                actor_name=str(staff["username"]),
                action="holiday_removed",
                detail=day_str,
            )

    def call_next_patient(self, *, staff: dict[str, object]) -> dict[str, object]:
        with self._tx() as cur:
            cfg = self._get_config_row(cur)
            today = _clinic_today(str(cfg["timezone"]))
            cur.execute(
                "SELECT token FROM bookings WHERE day = %s AND status = 'called'",
                (today,),
            )
            active_called = cur.fetchone()
            if active_called:
                raise ConflictError(
                    f"Patient #{int(active_called['token']):02d} is currently called. Finish or mark them first."
                )
            cur.execute(
                "SELECT id FROM bookings WHERE day = %s AND status = 'confirmed' ORDER BY token ASC LIMIT 1",
                (today,),
            )
            nxt = cur.fetchone()
            if not nxt:
                raise NotFoundError("No confirmed patients are waiting in the queue.")
        return self.transition_booking(booking_id=int(nxt["id"]), action="call", staff=staff)

    def advance_queue(self, *, staff: dict[str, object]) -> dict[str, object]:
        now_ts = _now()
        with self._tx() as cur:
            cfg = self._get_config_row(cur)
            today = _clinic_today(str(cfg["timezone"]))
            cur.execute(
                "SELECT * FROM bookings WHERE day = %s AND status = 'called' ORDER BY updated_at DESC LIMIT 1",
                (today,),
            )
            active_called = cur.fetchone()
            cur.execute(
                "SELECT * FROM bookings WHERE day = %s AND status = 'confirmed' ORDER BY token ASC LIMIT 1",
                (today,),
            )
            nxt = cur.fetchone()
            if not active_called and not nxt:
                raise NotFoundError("No confirmed patients are waiting in the queue.")

            finished = None
            if active_called:
                cur.execute(
                    "UPDATE bookings SET status = 'done', updated_at = %s, decided_by = %s WHERE id = %s",
                    (now_ts, int(staff["id"]), active_called["id"]),
                )
                self._audit(
                    cur,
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
                cur.execute(
                    "UPDATE bookings SET status = 'called', updated_at = %s, decided_by = %s WHERE id = %s",
                    (now_ts, int(staff["id"]), nxt["id"]),
                )
                self._audit(
                    cur,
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
        with self._tx() as cur:
            cfg = self._get_config_row(cur)
            today = _clinic_today(str(cfg["timezone"]))
            cur.execute(
                """
                UPDATE bookings
                SET status = 'cancelled', updated_at = %s, decided_by = %s
                WHERE day = %s AND status IN ('requested', 'confirmed', 'called')
                """,
                (now_ts, int(staff["id"]), today),
            )
            count = int(getattr(cur, "rowcount", 0) or 0)
            self._audit(
                cur,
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
        with self._tx() as cur:
            cur.execute(
                """
                UPDATE clinic_config
                SET name = %s, doctor = %s, hours = %s, whatsapp = %s,
                    slot_capacity = %s, minutes_per_patient = %s, timezone = %s,
                    is_open = %s, updated_at = %s
                WHERE id = 1
                """,
                (name, doctor, hours, whatsapp, capacity, minutes_per_patient, timezone_name, 1 if is_open else 0, now_ts),
            )
            self._audit(
                cur,
                actor_type="staff",
                actor_id=int(staff["id"]),  # type: ignore[arg-type]
                actor_name=str(staff["username"]),
                action="settings_updated",
                detail=f"capacity={capacity}, approx_min={minutes_per_patient}, open={is_open}",
            )
        self._meta_cache = None

    def record_notification(self, *, booking_id: int, event_type: str, result: WhatsAppResult) -> None:
        with self._tx() as cur:
            cur.execute(
                """
                INSERT INTO notification_logs
                (at, booking_id, channel, event_type, recipient_phone, template_name, status, provider_message_id, http_status, error_detail)
                VALUES (%s, %s, 'whatsapp', %s, %s, %s, %s, %s, %s, %s)
                """,
                (_now(), booking_id, event_type, result.recipient, result.template_name, result.status, result.message_id, result.http_status, result.error_detail),
            )
            self._audit(
                cur,
                actor_type="system",
                action=f"whatsapp_{result.status}",
                booking_id=booking_id,
                detail=result.error_detail or f"template={result.template_name} id={result.message_id}",
            )

    def record_sms_notification(self, *, booking_id: int, event_type: str, result: SmsResult) -> None:
        with self._tx() as cur:
            cur.execute(
                """
                INSERT INTO notification_logs
                (at, booking_id, channel, event_type, recipient_phone, template_name, status, provider_message_id, http_status, error_detail)
                VALUES (%s, %s, 'sms', %s, %s, 'sms', %s, %s, %s, %s)
                """,
                (_now(), booking_id, event_type, result.recipient, result.status, result.message_id, result.http_status, result.error_detail),
            )
            self._audit(
                cur,
                actor_type="system",
                action=f"sms_{result.status}",
                booking_id=booking_id,
                detail=result.error_detail or f"id={result.message_id}",
            )


class PgRegistryStore:
    """PostgreSQL multi-clinic registry using isolated schemas per clinic."""

    def __init__(
        self,
        *,
        dsn: str,
        session_ttl_seconds: int = 28800,
        default_timezone: str = "Asia/Kolkata",
        connector: ConnectorFn | None = None,
    ) -> None:
        self._dsn = dsn
        self.session_ttl_seconds = session_ttl_seconds
        self.default_timezone = default_timezone
        self._connector = connector
        self._lock = threading.RLock()
        self._stores: OrderedDict[str, PgClinicStore] = OrderedDict()
        self._codes: dict[str, str] = {}

    def initialize(self) -> None:
        with _open_pg_conn(self._dsn, self._connector) as conn:
            with conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS public.clinics (
                            slug TEXT PRIMARY KEY,
                            name TEXT NOT NULL,
                            schema_name TEXT NOT NULL UNIQUE,
                            clinic_code TEXT,
                            created_at BIGINT NOT NULL,
                            active INTEGER NOT NULL DEFAULT 1
                        )
                        """
                    )
                    cur.execute(
                        "CREATE UNIQUE INDEX IF NOT EXISTS idx_pg_clinics_code ON public.clinics(clinic_code) WHERE clinic_code IS NOT NULL"
                    )

    def _generate_unique_code(self, cur: Any) -> str:
        for _ in range(50):
            candidate = str(100000 + secrets.randbelow(900000))
            cur.execute("SELECT 1 FROM public.clinics WHERE clinic_code = %s", (candidate,))
            if not cur.fetchone():
                return candidate
        raise StoreError("Could not allocate a unique clinic code.")

    def lookup_clinic(self, query_raw: str) -> dict[str, object] | None:
        kind, value = validate_clinic_lookup(query_raw)
        with _open_pg_conn(self._dsn, self._connector) as conn:
            with conn:
                with conn.cursor() as cur:
                    if kind == "code":
                        cur.execute(
                            "SELECT slug, name, clinic_code, created_at FROM public.clinics WHERE clinic_code = %s AND active = 1",
                            (value,),
                        )
                    else:
                        cur.execute(
                            "SELECT slug, name, clinic_code, created_at FROM public.clinics WHERE slug = %s AND active = 1",
                            (value,),
                        )
                    row = cur.fetchone()
        if not row:
            return None
        slug = str(row["slug"])
        code = str(row["clinic_code"] or "")
        if code:
            with self._lock:
                self._codes[slug] = code
        return {
            "slug": slug,
            "name": str(row["name"]),
            "clinicCode": code,
            "url": f"/c/{slug}",
            "receptionUrl": f"/c/{slug}/reception",
            "createdAt": int(row["created_at"]),
        }

    def get_clinic_code(self, slug: str) -> str:
        with self._lock:
            cached_code = self._codes.get(slug)
        if cached_code:
            return cached_code
        with _open_pg_conn(self._dsn, self._connector) as conn:
            with conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT clinic_code FROM public.clinics WHERE slug = %s AND active = 1",
                        (slug,),
                    )
                    row = cur.fetchone()
                    code = str(row["clinic_code"] or "") if row else ""
        if code:
            with self._lock:
                self._codes[slug] = code
        return code

    def list_default_hint(self) -> dict[str, object] | None:
        with _open_pg_conn(self._dsn, self._connector) as conn:
            with conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT slug, name, clinic_code FROM public.clinics WHERE active = 1 ORDER BY created_at ASC LIMIT 1"
                    )
                    row = cur.fetchone()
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
        schema_name = _schema_for_slug(slug)

        with self._lock:
            with _open_pg_conn(self._dsn, self._connector) as conn:
                with conn:
                    with conn.cursor() as cur:
                        cur.execute("SELECT 1 FROM public.clinics WHERE slug = %s", (slug,))
                        if cur.fetchone():
                            raise ConflictError("That clinic URL slug is already in use.")
                        clinic_code = self._generate_unique_code(cur)

            store = PgClinicStore(
                slug=slug,
                dsn=self._dsn,
                schema_name=schema_name,
                session_ttl_seconds=self.session_ttl_seconds,
                default_timezone=self.default_timezone,
                connector=self._connector,
            )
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
                username=username, display_name=owner_display_name, pin=validated_pin
            )
            with _open_pg_conn(self._dsn, self._connector) as conn2:
                with conn2:
                    with conn2.cursor() as cur:
                        cur.execute(
                            """
                            INSERT INTO public.clinics (slug, name, schema_name, clinic_code, created_at, active)
                            VALUES (%s, %s, %s, %s, %s, 1)
                            """,
                            (slug, clinic_name, schema_name, clinic_code, _now()),
                        )
            self._stores[slug] = store
            self._codes[slug] = clinic_code
            while len(self._stores) > 128:
                self._stores.popitem(last=False)

        return {
            "slug": slug,
            "name": clinic_name,
            "clinicCode": clinic_code,
            "url": f"/c/{slug}",
            "receptionUrl": f"/c/{slug}/reception",
            **auth_result,
        }

    def update_clinic_name_in_registry(self, slug: str, name: str) -> None:
        with _open_pg_conn(self._dsn, self._connector) as conn:
            with conn:
                with conn.cursor() as cur:
                    cur.execute("UPDATE public.clinics SET name = %s WHERE slug = %s", (name, slug))

    def get_clinic_store(self, slug_raw: str) -> PgClinicStore:
        try:
            slug = validate_slug(slug_raw)
        except ValidationError as exc:
            raise NotFoundError(str(exc)) from exc

        with self._lock:
            cached = self._stores.get(slug)
            if cached:
                self._stores.move_to_end(slug)
                return cached
            with _open_pg_conn(self._dsn, self._connector) as conn:
                with conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            "SELECT schema_name, clinic_code FROM public.clinics WHERE slug = %s AND active = 1",
                            (slug,),
                        )
                        row = cur.fetchone()
            if not row:
                raise NotFoundError("Clinic not found.")
            store = PgClinicStore(
                slug=slug,
                dsn=self._dsn,
                schema_name=str(row["schema_name"]),
                session_ttl_seconds=self.session_ttl_seconds,
                default_timezone=self.default_timezone,
                connector=self._connector,
            )
            self._stores[slug] = store
            if row.get("clinic_code"):
                self._codes[slug] = str(row["clinic_code"])
            while len(self._stores) > 128:
                self._stores.popitem(last=False)
            return store
