# QueueCare

QueueCare is a multi-clinic patient queue and reception management web application built with a modular Python 3.10+ standard-library backend and responsive static frontend. Each clinic runs on its own URL slug and numeric Clinic Code with a strictly isolated SQLite database, settings, bookings, staff accounts, `HttpOnly` expiring sessions, activity logs, printable QR poster, waiting-room TV display, CSV export, and private patient status links.

## Architecture

- `api/index.py` & `vercel.json` — Vercel Python serverless entrypoint and rewrite rules (`VERCEL=1` disables in-memory SSE so clients automatically fall back to polling every 8–10s).
- `server.py` — Local/Render entrypoint (`create_app()` and `main()`).
- `queuecare/` — Backend package:
  - `config.py` — Environment configuration (`PORT`, `QUEUECARE_HOST`, `DATABASE_URL`, `QUEUECARE_DATA_DIR`, `QUEUECARE_SETUP_KEY`, `QUEUECARE_TRUST_PROXY`, `QUEUECARE_SECURE_COOKIES`, rate limits, WhatsApp & SMS settings). Automatically defaults host to `0.0.0.0` when `RENDER` is set.
  - `validation.py` — Strict input validation with structured `errorCode` keys, fixed `+91` Indian mobile validation (`[6-9]\d{9}`), slug safety, visit-date range validation, shift & fee validation, and 4-digit PIN strength rules.
  - `security.py` — `scrypt` PIN hashing, SHA-256 session tokens, constant-time comparisons, and SQLite-backed persistent sliding-window rate limiting with progressive lockouts.
  - `db.py` — Default local storage: `RegistryStore` (`data/registry.sqlite3`) and isolated per-clinic `ClinicStore` (`data/clinics/<slug>.sqlite3`) with WAL mode, `BEGIN IMMEDIATE` transactions, shift-scoped wait estimates, multi-day bookings (today + 3 days), clinic holidays, fee/visit notes, stale past-day auto-closure, CSV export with formula-injection protection, online `.backup()` snapshots, and non-destructive legacy migration.
  - `pg_db.py` — Optional PostgreSQL schema-per-tenant backend (`PgRegistryStore`, `PgClinicStore`, `PgRateLimiter`), activated automatically whenever `DATABASE_URL` is set, giving each clinic its own isolated PostgreSQL schema (`clinic_<slug>_<hash>`) while preserving portable `.sqlite3` backup exports.
  - `events.py` — In-process Server-Sent Events (`SSE`) broker pushing real-time queue updates to connected browsers.
  - `qr.py` — Pure-Python ISO/IEC 18004 Byte-mode QR code SVG generator (Versions 1–6, EC Level M).
  - `whatsapp.py` — Meta WhatsApp Business Cloud API template sender with delivery/error reporting and graceful unconfigured mode.
  - `sms.py` — Optional SMS webhook adapter (`SMS_WEBHOOK_URL`, `SMS_API_KEY`, `SMS_SENDER_ID`, `SMS_PROVIDER`) with graceful unconfigured mode.
  - `app.py` — HTTP router, clinic-scoped `HttpOnly; SameSite=Strict` cookie sessions + CSRF header checks, security headers (`CSP`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`), and REST API.
- `static/` — Offline-capable system-font UI (`styles.css`, `sw.js`, `common.js`, `portal.js`, `clinic.js`, `reception.js`, `patient.js`, `poster.js`, `display.js`) with English / हिन्दी support and localized error messages.
- `scripts/backup_clinics.py` — Automated backup & `PRAGMA integrity_check` verification script with retention pruning.
- `deploy/` — Example reverse-proxy configurations (`Caddyfile.example`, `nginx.conf.example`).
- `tests/` — Automated backend & headless Chrome browser E2E test suites (`test_queuecare.py`, `test_browser_e2e.py`).

## Run in VS Code

1. Open this `outputs` folder in VS Code (`File → Open Folder...`).
2. Open a terminal in VS Code (`Terminal → New Terminal`).
3. Start the local server:
   ```powershell
   python server.py
   ```
4. Open `http://127.0.0.1:8000` in your browser:
   - **Portal (`/`)**: Open an existing clinic by 4–6 digit Clinic Code or link name, or set up a new clinic (`/new-clinic`).
   - **Patient Booking (`/c/<slug>`)**: Bilingual English/हिन्दी booking form (enforces `+91` + 10 digits starting `6–9`), Today/Tomorrow date selector, shift selection when configured, holiday awareness, capacity checks, approximate wait estimate, saved device token recovery, and live queue via SSE.
   - **Waiting Room Display (`/c/<slug>/display`)**: Full-screen TV/tablet queue monitor with chime + voice announcement toggle and scannable clinic QR code.
   - **Reception Console (`/c/<slug>/reception`)**: Separate staff workflow for first-run setup or sign-in, date/shift filters, approving/declining requests, calling/advancing (`Next ▶`), walk-in/phone bookings (`+ New token`), visit notes & fee status, clinic holidays, printable QR poster (`/c/<slug>/poster`), daily CSV export, `.sqlite3` backup download, settings & staff accounts, and WhatsApp/SMS/activity logs.
   - **Private Patient Link (`/c/<slug>/patient/<key>`)**: High-entropy private tracking URL with status stepper, audio readout (`Listen / सुनें`), approximate wait estimate, and self-cancellation while pending/confirmed.
5. Run all automated tests (backend + headless Chrome E2E) from VS Code terminal:
   ```powershell
   python -m pytest -v tests/
   ```
6. Run an automated backup snapshot & integrity check:
   ```powershell
   python scripts/backup_clinics.py --keep 14
   ```

By default, `server.py` binds to `127.0.0.1` on port `8000`. Do not expose Python's built-in development `ThreadingHTTPServer` directly to the public internet.

## WhatsApp Business Cloud API & SMS Setup

Without external credentials, QueueCare runs cleanly in local mode: bookings and queue actions work normally, notification attempts are logged in the Reception Console under **WhatsApp, SMS & Activity** as `skipped_unconfigured`, and staff can tap **Notify** to open a pre-filled WhatsApp Web/App message from their own phone.

To enable automated WhatsApp Cloud API notifications, set:
- `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`
- Optional: `WHATSAPP_GRAPH_VERSION` (`v23.0`), `WHATSAPP_TEMPLATE_LANGUAGE` (`en_US`), `WA_TEMPLATE_CONFIRMED` (`queuecare_confirmed`), `WA_TEMPLATE_CALLED` (`queuecare_called`), `WA_TEMPLATE_CANCELLED` (`queuecare_cancelled`).

To enable automated SMS fallback for feature-phone patients, set:
- `SMS_WEBHOOK_URL`, `SMS_API_KEY`, and optional `SMS_SENDER_ID` (`QUECAR`), `SMS_PROVIDER`.

## Free Cloud Deployment (Vercel or Render + Neon PostgreSQL, ₹0)

To host QueueCare permanently on the internet without paying or losing data when a serverless function or container restarts, pair **Neon** (free PostgreSQL database, no credit card) with either **Vercel** or **Render**:

### Option A: Vercel (Hobby) + Neon PostgreSQL
1. Create a free PostgreSQL database at [neon.tech](https://neon.tech) and copy its **pooled** `DATABASE_URL` connection string (`postgresql://...`).
2. Import this GitHub repository in [vercel.com](https://vercel.com) (Vercel reads `api/index.py`, `vercel.json`, and `requirements.txt` automatically).
3. Add Environment Variables in Vercel → **Settings → Environment Variables**:
   - `DATABASE_URL` = your Neon pooled connection string
   - `QUEUECARE_SETUP_KEY` = a strong invite secret for `/new-clinic`
   - (`QUEUECARE_TRUST_PROXY=1`, `QUEUECARE_SECURE_COOKIES=1`, and polling fallback instead of SSE are enabled automatically when `VERCEL` is set.)
4. Deploy. Static assets, pages, and `/c/<slug>/api/*` routes are handled by `api/index.py`, and live screens refresh via 8–10s polling.

### Option B: Render (Free Blueprint) + Neon PostgreSQL
1. Create a free PostgreSQL database at [neon.tech](https://neon.tech) and copy its pooled/direct `DATABASE_URL` connection string (`postgresql://...`).
2. Create a free account at [render.com](https://render.com), connect your GitHub repository, and choose **New → Blueprint** (it reads `render.yaml` and `requirements.txt` automatically).
3. Paste your Neon `DATABASE_URL` when Render prompts for it, and deploy.
   - `QUEUECARE_HOST=0.0.0.0`, `QUEUECARE_TRUST_PROXY=1`, `QUEUECARE_SECURE_COOKIES=1`, and an auto-generated `QUEUECARE_SETUP_KEY` are preconfigured in `render.yaml`.
   - Find the generated `QUEUECARE_SETUP_KEY` in Render → **Environment** before opening `/new-clinic` to invite/register clinics.
   - Note: Render's free web tier sleeps after 15 minutes of inactivity (~30–50s cold wake-up), while all clinic data stays safely persisted in Neon PostgreSQL.

## Production Deployment Requirements (Self-Hosted / Live Messaging)

Running locally in VS Code does **not** make QueueCare ready for public production traffic. When self-hosting or going live for real clinics and patients, configure:

1. **Hosting & Reverse Proxy with HTTPS/TLS**: Either deploy on Render (HTTPS built in) with `DATABASE_URL`, or self-host behind Nginx/Caddy using `deploy/Caddyfile.example` or `deploy/nginx.conf.example`, setting `QUEUECARE_TRUST_PROXY=1` and `QUEUECARE_SECURE_COOKIES=1`.
2. **Clinic Registration Gate**: Set `QUEUECARE_SETUP_KEY=<strong-secret>` in production so unauthorized users cannot create clinics on `/new-clinic` without an invite code.
3. **Backups**: For local/self-hosted SQLite, schedule `python scripts/backup_clinics.py --keep 30` and sync `backups/scheduled/` off-host. On Neon/Postgres, download per-clinic `.sqlite3` snapshots from Reception Settings and configure Neon snapshots/backups.
4. **Live Messaging Accounts**: Real Meta Business verification, approved WhatsApp templates, and DLT-registered Indian SMS sender/templates.
