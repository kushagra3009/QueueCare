# QueueCare Architecture, Security & Multi-Tenancy Specification

This document provides the technical specification for QueueCare's multi-tenant storage engines, concurrency and token-allocation invariants, authentication and rate-limiting model, notification adapters, and dual cloud deployment architecture.

---

## 1. Multi-Tenant Isolation Model

Every clinic registered on QueueCare is strictly isolated at both the **URL/session boundary** and the **persistence boundary**:

1. **Registry Routing (`RegistryStore` / `PgRegistryStore`):**
   - Resolves clinics by normalized slug (`[a-z0-9]+(-[a-z0-9]+)*`) or unique 4–6 digit numeric **Clinic Code** (`clinic_code`).
   - Enforces reserved slug protection and constant-time invite-code checks (`hmac.compare_digest`) when `QUEUECARE_SETUP_KEY` is configured.
2. **Storage-Level Isolation:**
   - **Local / Self-Hosted SQLite (`queuecare/db.py`):** Each clinic owns an independent SQLite database file at `data/clinics/<slug>.sqlite3` with `WAL` journal mode and `PRAGMA foreign_keys = ON`.
   - **Serverless / Cloud PostgreSQL (`queuecare/pg_db.py`):** Activated automatically when `DATABASE_URL` is set. Each clinic owns an isolated PostgreSQL schema (`clinic_<sanitized_slug>`). Every clinic query runs inside an explicit transaction executing `SET LOCAL search_path TO "<schema>"`, keeping schema switching transaction-scoped and compatible with PgBouncer transaction pooling (e.g., Neon `-pooler`).
3. **Session Isolation:**
   - Clinic staff cookies are scoped by both cookie name (`qc_staff_<sanitized_slug>`) and path (`Path=/c/<slug>`), with `HttpOnly; SameSite=Strict` (plus `Secure` when HTTPS / `QUEUECARE_SECURE_COOKIES=1`).
   - Session tokens are stored only as SHA-256 digests (`hash_session_token`) in the clinic's own store; a token issued by Clinic A cannot validate against Clinic B.

---

## 2. Queue State Machine & Token Concurrency

### Allowed Booking Transitions

```text
requested ──▶ confirmed ──▶ called ──▶ done
    │             │            │
    ├─▶ rejected  ├─▶ cancelled├─▶ no_show
    └─▶ cancelled              └─▶ cancelled
```

- **Sequential Daily Token Allocation:** Tokens reset per clinic visit day (`YYYY-MM-DD` in the clinic's configured timezone, default `Asia/Kolkata`).
  - SQLite serializes writes with `BEGIN IMMEDIATE` transactions.
  - PostgreSQL acquires `LOCK TABLE bookings IN SHARE ROW EXCLUSIVE MODE` inside the booking transaction before computing `COALESCE(MAX(token), 0) + 1`, preventing duplicate token numbers under concurrent booking requests.
- **Duplicate & Capacity Guards:**
  - Normalizes Indian mobile numbers to `+91` + 10 digits starting with `6–9` (`normalize_indian_mobile`).
  - Blocks duplicate active bookings (`requested`, `confirmed`, `called`) for the same mobile number on the same day (`ConflictError` / `409`).
  - Enforces daily capacity (`1–500`), clinic open/closed status, shift constraints (`all`, `morning`, `evening`), and clinic holidays (`ERR_CLINIC_HOLIDAY`).
- **Stale Past-Day Auto-Closure:** Past-day unfinished bookings are automatically closed as `cancelled` with an audit note when a clinic rolls over to a new day.

---

## 3. Authentication, Cryptography & Persistent Rate Limiting

- **Password / PIN Hashing (`queuecare/security.py`):**
  - 4-digit staff PINs reject trivial sequences/repeats (`validate_pin` blocks `0000`, `1111`, `1234`, `4321`, etc.).
  - Secrets are salted (`16` random bytes) and derived using `hashlib.scrypt` (`n=16384, r=8, p=1`), verified via `hmac.compare_digest`.
- **CSRF & Browser Hardening (`queuecare/app.py`):**
  - Cookie-authenticated `POST` endpoints require `X-Requested-With: QueueCare`.
  - Every response sets `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and `Content-Security-Policy` (`default-src 'self'; frame-ancestors 'none'; ...`).
  - CSV exports escape formula-leading cells (`=`, `+`, `-`, `@`, `\t`, `\r`) to prevent spreadsheet formula injection (`_safe_csv_cell`).
- **Persistent Sliding-Window Rate Limiter (`SlidingWindowRateLimiter` / `PgRateLimiter`):**
  - Tracks attempts across restarts in SQLite (`rate_limits`, `rate_lockouts`) or PostgreSQL (`public.rate_limits`, `public.rate_lockouts`) with progressive lockouts for repeated failed logins.

---

## 4. Real-Time Updates: SSE & Serverless Polling Fallback

- **Persistent Servers (Local / Render / VPS):**
  - `ClinicEventBroker` (`queuecare/events.py`) maintains per-clinic subscriber queues and pushes immediate `event: update` ticks to `/c/<slug>/api/events`.
- **Serverless Mode (`VERCEL=1` / `QUEUECARE_SSE_ENABLED=0`):**
  - `queuecare/config.py` automatically sets `trust_proxy=True`, `secure_cookies=True`, and `sse_enabled=False` when `VERCEL` is present.
  - `/c/<slug>/api/events` immediately returns `204 No Content`, causing browser `EventSource` clients (`static/common.js`) to close cleanly and fall back to visibility-aware polling (`8s` on Waiting Room Display, `10s` on Patient Booking, Patient Tracking, and Reception Console).

---

## 5. Messaging Adapters & Portable Backups

- **WhatsApp Cloud API (`queuecare/whatsapp.py`) & SMS (`queuecare/sms.py`):**
  - Sends structured template notifications on `confirm`, `call`, and `cancel` events when configured, or records `skipped_unconfigured` in the clinic's notification log while letting staff open pre-filled WhatsApp Web/App links manually.
- **Online Snapshots & Integrity Checks:**
  - Clinic owners can download a portable `.sqlite3` snapshot (`GET /c/<slug>/api/staff/backup.sqlite3`) on both SQLite and PostgreSQL backends.
  - `scripts/backup_clinics.py` automates scheduled snapshots, runs `PRAGMA integrity_check`, and prunes old backups (`--keep`).
