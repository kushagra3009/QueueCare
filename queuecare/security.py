"""Cryptographic hashing, session tokens, and SQLite-backed sliding-window rate limiting."""

from __future__ import annotations

import hashlib
import hmac
from pathlib import Path
import secrets
import sqlite3
import threading
import time


def hash_secret(secret: str, *, salt: bytes | None = None) -> tuple[bytes, bytes]:
    """Hash a staff PIN using scrypt (compatible with existing QueueCare hashes)."""
    used_salt = salt if salt is not None else secrets.token_bytes(16)
    digest = hashlib.scrypt(secret.encode("utf-8"), salt=used_salt, n=2**14, r=8, p=1)
    return used_salt, digest


def verify_secret(secret: str, salt: bytes, expected_hash: bytes) -> bool:
    if not secret or not salt or not expected_hash:
        return False
    candidate = hashlib.scrypt(secret.encode("utf-8"), salt=salt, n=2**14, r=8, p=1)
    return hmac.compare_digest(candidate, expected_hash)


def new_session_token() -> tuple[str, str]:
    """Return (raw_token, sha256_hex_digest)."""
    raw = secrets.token_urlsafe(40)
    return raw, hash_session_token(raw)


def hash_session_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def new_patient_key() -> str:
    return secrets.token_urlsafe(32)


class SlidingWindowRateLimiter:
    """Thread-safe persistent sliding-window rate limiter with progressive lockouts."""

    def __init__(
        self, window_seconds: int = 300, db_path: Path | None = None
    ) -> None:
        self._window = window_seconds
        self._db_path = db_path
        self._lock = threading.Lock()
        self._events: dict[str, list[float]] = {}
        self._lockouts: dict[str, tuple[float, int]] = {}
        if self._db_path is not None:
            self._init_db()

    def _connect(self) -> sqlite3.Connection:
        assert self._db_path is not None
        conn = sqlite3.connect(self._db_path, timeout=15)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=15000")
        return conn

    def _init_db(self) -> None:
        assert self._db_path is not None
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS rate_limits (key TEXT NOT NULL, ts REAL NOT NULL)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_rate_limits_key_ts ON rate_limits(key, ts)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS rate_lockouts (key TEXT PRIMARY KEY, until_ts REAL NOT NULL, strikes INTEGER NOT NULL DEFAULT 0)"
            )

    def check_and_record(
        self,
        key: str,
        *,
        max_attempts: int,
        record: bool = True,
        window_seconds: int | None = None,
    ) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds)."""
        win = window_seconds or self._window
        now = time.time()
        cutoff = now - win
        with self._lock:
            if self._db_path is not None:
                return self._db_check_and_record(
                    key, max_attempts=max_attempts, record=record, now=now, cutoff=cutoff, win=win
                )
            lock = self._lockouts.get(key)
            if lock and lock[0] > now:
                return False, max(1, int(lock[0] - now) + 1)
            recent = [ts for ts in self._events.get(key, ()) if ts > cutoff]
            if len(recent) >= max_attempts:
                self._events[key] = recent
                retry_after = max(1, int(win - (now - recent[0])) + 1)
                return False, retry_after
            if record:
                recent.append(now)
            if recent:
                self._events[key] = recent
            else:
                self._events.pop(key, None)
            return True, 0

    def _db_check_and_record(
        self,
        key: str,
        *,
        max_attempts: int,
        record: bool,
        now: float,
        cutoff: float,
        win: int,
    ) -> tuple[bool, int]:
        with self._connect() as conn:
            lock_row = conn.execute(
                "SELECT until_ts FROM rate_lockouts WHERE key = ?", (key,)
            ).fetchone()
            if lock_row and float(lock_row[0]) > now:
                return False, max(1, int(float(lock_row[0]) - now) + 1)
            conn.execute("DELETE FROM rate_limits WHERE key = ? AND ts <= ?", (key, cutoff))
            rows = conn.execute(
                "SELECT ts FROM rate_limits WHERE key = ? ORDER BY ts ASC", (key,)
            ).fetchall()
            if len(rows) >= max_attempts:
                oldest = float(rows[0][0])
                retry_after = max(1, int(win - (now - oldest)) + 1)
                return False, retry_after
            if record:
                conn.execute("INSERT INTO rate_limits (key, ts) VALUES (?, ?)", (key, now))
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
        """Record a failed auth attempt and apply progressive lockout if threshold reached."""
        win = window_seconds or self._window
        now = time.time()
        cutoff = now - win
        with self._lock:
            if self._db_path is not None:
                with self._connect() as conn:
                    conn.execute("DELETE FROM rate_limits WHERE key = ? AND ts <= ?", (key, cutoff))
                    conn.execute("INSERT INTO rate_limits (key, ts) VALUES (?, ?)", (key, now))
                    count = int(
                        conn.execute(
                            "SELECT COUNT(*) FROM rate_limits WHERE key = ?", (key,)
                        ).fetchone()[0]
                    )
                    if count >= max_attempts:
                        row = conn.execute(
                            "SELECT strikes FROM rate_lockouts WHERE key = ?", (key,)
                        ).fetchone()
                        strikes = (int(row[0]) if row else 0) + 1
                        lock_duration = min(max_lockout_seconds, win * (2 ** min(3, strikes - 1)))
                        until_ts = now + lock_duration
                        conn.execute(
                            "INSERT INTO rate_lockouts (key, until_ts, strikes) VALUES (?, ?, ?) "
                            "ON CONFLICT(key) DO UPDATE SET until_ts = excluded.until_ts, strikes = excluded.strikes",
                            (key, until_ts, strikes),
                        )
                        return True, int(lock_duration)
                    return False, 0

            recent = [ts for ts in self._events.get(key, ()) if ts > cutoff]
            recent.append(now)
            self._events[key] = recent
            if len(recent) >= max_attempts:
                prev_strikes = self._lockouts[key][1] if key in self._lockouts else 0
                strikes = prev_strikes + 1
                lock_duration = min(max_lockout_seconds, win * (2 ** min(3, strikes - 1)))
                self._lockouts[key] = (now + lock_duration, strikes)
                return True, int(lock_duration)
            return False, 0

    def record(self, key: str) -> None:
        self.check_and_record(key, max_attempts=10**9, record=True)

    def reset(self, key: str) -> None:
        with self._lock:
            self._events.pop(key, None)
            self._lockouts.pop(key, None)
            if self._db_path is not None:
                with self._connect() as conn:
                    conn.execute("DELETE FROM rate_limits WHERE key = ?", (key,))
                    conn.execute("DELETE FROM rate_lockouts WHERE key = ?", (key,))
