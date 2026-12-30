# QueueCare — Care Without the Wait

**An end-to-end, multi-clinic patient queue and reception management platform built with Python, schema-per-tenant PostgreSQL (Neon), zero-dependency SQLite, pure-Python QR generation, Server-Sent Events, and a responsive bilingual (English / हिन्दी) web & PWA frontend.**

[![Live Website](https://img.shields.io/badge/Live_Demo-queuecare--five.vercel.app-000000?style=for-the-badge&logo=vercel&logoColor=white)](https://queuecare-five.vercel.app)
[![Health Check](https://img.shields.io/badge/API_Status-Healthy-0E7C7B?style=for-the-badge&logo=fastapi&logoColor=white)](https://queuecare-five.vercel.app/api/health)
[![GitHub Repository](https://img.shields.io/badge/GitHub-Repository-181717?style=for-the-badge&logo=github&logoColor=white)](https://github.com/kushagra3009/queuecare)

![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-Neon_Serverless-4169E1?logo=postgresql&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-WAL_Isolated-003B57?logo=sqlite&logoColor=white)
![Frontend](https://img.shields.io/badge/Frontend-Vanilla_JS_&_PWA-F7DF1E?logo=javascript&logoColor=black)
![Tests](https://img.shields.io/badge/Automated_Tests-20_Passing-22C55E)
![Vercel Deployment](https://img.shields.io/badge/Deployment-Vercel_Live-22C55E?logo=vercel&logoColor=white)
![License](https://img.shields.io/badge/License-MIT-blue)

> 🚀 **Live Production Deployment:**
> - **Live Web App:** [queuecare-five.vercel.app](https://queuecare-five.vercel.app)
> - **Clinic Registration:** [queuecare-five.vercel.app/new-clinic](https://queuecare-five.vercel.app/new-clinic) *(invite-gated via `QUEUECARE_SETUP_KEY`)*
> - **Live Health Endpoint:** [queuecare-five.vercel.app/api/health](https://queuecare-five.vercel.app/api/health)
> - **Source Repository:** [github.com/kushagra3009/queuecare](https://github.com/kushagra3009/queuecare)

QueueCare replaces crowded clinic waiting rooms and paper registers with a zero-bloat digital token system designed for Indian clinics and basic smartphones. Each clinic gets its own 4–6 digit **Clinic Code**, isolated database tenant, bilingual **English / हिन्दी** patient booking flow (`+91` mobile validation), private patient status links with voice readout, a PIN-protected **Reception Console**, a **Waiting Room TV Display**, and a printable **QR Poster** — with **zero third-party frontend frameworks or JS dependencies**.

![QueueCare Reception Console](docs/images/reception-console.png)

---

## Why QueueCare?

> **"Long clinic waits shouldn't require complex hospital ERPs or expensive per-seat software."**

In many outpatient clinics, patients wait hours in crowded corridors because there is no lightweight way to request a token remotely, track queue progress on a basic phone, or let receptionists manage walk-ins alongside online requests. QueueCare delivers a full multi-clinic queue desk in pure Python + static web assets that runs locally on a clinic PC or permanently in the cloud at **₹0/month** on **Vercel + Neon PostgreSQL**.

---

## Key Capabilities & Highlights

1. **Strict Multi-Tenant Clinic Isolation (`db.py` & `pg_db.py`):**
   - **Local / Self-Hosted Mode:** Each clinic runs in its own isolated SQLite file (`data/clinics/<slug>.sqlite3`) with `WAL` mode and `BEGIN IMMEDIATE` write serialization.
   - **Cloud / Serverless Mode (`DATABASE_URL`):** Each clinic is provisioned inside its own PostgreSQL schema (`clinic_<slug>`) with transaction-scoped `SET LOCAL search_path` (compatible with Neon PgBouncer pooling) and `LOCK TABLE bookings IN SHARE ROW EXCLUSIVE MODE` for race-free sequential daily token numbers.
2. **Bilingual Patient Experience (English & हिन्दी):**
   - Instant client-side language switching across Portal, Booking, Private Status Link, Waiting Room TV, and Reception screens, including localized API error messages (`errorCode` mapping) and browser Web Speech (`Listen / सुनें`) audio readout.
   - Enforces `+91` Indian 10-digit mobile numbers (`[6-9]\d{9}`), multi-day visit scheduling (today + 3 days), morning/evening shifts, clinic holidays, duplicate-booking guards, and shift-scoped approximate wait estimates.
3. **Production-Hardened Security (`security.py` & `app.py`):**
   - 4-digit staff PINs reject trivial sequences (`0000`, `1234`, etc.) and are hashed with salted `scrypt` (`n=16384, r=8, p=1`).
   - Clinic-scoped `HttpOnly; SameSite=Strict` cookie sessions (`qc_staff_<slug>`, `Path=/c/<slug>`), `X-Requested-With: QueueCare` CSRF checks, strict `Content-Security-Policy` + `X-Frame-Options: DENY`, persistent sliding-window rate limiting with progressive lockouts, and CSV formula-injection escaping.
4. **Zero-Config Notifications, QR Posters & Portable Backups:**
   - Pure-Python ISO/IEC 18004 Byte-mode QR SVG generator (`qr.py`, Versions 1–6, EC Level M) powers printable posters (`/c/<slug>/poster`) and waiting-room TV screens (`/c/<slug>/display`).
   - Optional **WhatsApp Business Cloud API** (`whatsapp.py`) and **SMS webhook** (`sms.py`) adapters, plus one-tap manual WhatsApp launch links and owner-only `.sqlite3` snapshot downloads even when running on PostgreSQL.

<p align="center">
  <img src="docs/images/patient-booking.png" alt="QueueCare Patient Booking Screen" width="49%" />
  <img src="docs/images/waiting-room-display.png" alt="QueueCare Waiting Room TV Display" width="49%" />
</p>

---

## Application Views & User Flows

| # | Screen | Route | Audience & Interactive Capabilities |
|---|---|---|---|
| 1 | **QueueCare Portal** | `/` | Look up any clinic by 4–6 digit **Clinic Code** or URL slug to jump straight to booking or reception |
| 2 | **Clinic Onboarding** | `/new-clinic` | 1-minute setup with shift/hours picker, 4-digit Staff PIN, auto-generated Clinic Code, and optional invite gate (`QUEUECARE_SETUP_KEY`) |
| 3 | **Patient Booking** | `/c/<slug>` | Live `NOW SERVING` ring gauge, waiting list, `+91` mobile validation, today/+3 day & shift selector, saved device token recovery |
| 4 | **Private Status Link** | `/c/<slug>/patient/<key>` | High-entropy private tracking URL with 4-step progress stepper, patients-ahead & wait estimate, `Listen / सुनें` readout, and self-cancel |
| 5 | **Reception Console** | `/c/<slug>/reception` | PIN-locked staff desk: approve/decline requests, `+ New token` walk-ins, `Next ▶` caller, visit notes & fee status, holidays, CSV & `.sqlite3` backup |
| 6 | **Waiting Room TV** | `/c/<slug>/display` | Full-screen monitor with large token ring, upcoming queue, chime + voice announcement toggle, and scannable QR code |
| 7 | **Printable QR Poster** | `/c/<slug>/poster` | Print-ready clinic poster with embedded SVG QR code and numeric Clinic Code for front desks and waiting rooms |

<details>
<summary><strong>Preview: Portal Home, Mobile हिन्दी Booking & Private Patient Status Link</strong></summary>

#### QueueCare Portal (`/`)
![QueueCare Portal Home](docs/images/portal-home.png)

#### Mobile Booking in हिन्दी (`/c/<slug>`)
![QueueCare Mobile Hindi Booking](docs/images/patient-booking-hindi.png)

#### Private Patient Tracking Link (`/c/<slug>/patient/<key>`)
![QueueCare Private Patient Link](docs/images/patient-tracking.png)

</details>

---

## Architecture & Request Flow

```mermaid
flowchart LR
    Browser["Patient, Reception & TV UI<br/>static/*.html + Vanilla JS + PWA"] -->|"HTTPS / JSON + Cookies"| Router["HTTP Router & Security Layer<br/>queuecare/app.py"]
    Router -->|"Input + +91 + PIN rules"| Val["Validation & scrypt Security<br/>validation.py + security.py"]
    Router -->|"DATABASE_URL unset"| SQLite["Per-Clinic SQLite WAL<br/>data/clinics/slug.sqlite3"]
    Router -->|"DATABASE_URL set"| PG["Schema-per-Tenant PostgreSQL<br/>clinic_slug in Neon"]
    Router -->|"Local / Render"| SSE["In-Process SSE Broker<br/>events.py"]
    Router -.->|"VERCEL=1"| Poll["204 Fallback -> 8-10s Polling<br/>common.js"]
    Router -->|"Optional templates / webhooks"| Notify["WhatsApp Cloud API & SMS<br/>whatsapp.py + sms.py"]
```

---

## Production Deployment & Cloud Architecture

QueueCare is deployed on **Vercel** paired with **Neon Serverless PostgreSQL** (`ap-southeast-1` Singapore) at **₹0/month**, with full schema-per-tenant isolation and zero cold-sleep penalties:

```mermaid
flowchart TD
    Client["Patients, Receptionists & TV Displays"] -->|"HTTPS (/* and /c/<slug>/*)"| Edge["Vercel Edge Network<br/>queuecare-five.vercel.app"]
    Edge -->|"vercel.json rewrite -> ?__qc_path=..."| Fn["Python 3.13 Serverless Function<br/>api/index.py (BaseHTTPRequestHandler)"]
    Fn -->|"Transaction-scoped SET LOCAL search_path"| Neon["Neon PostgreSQL (Singapore)<br/>public + clinic_slug schemas"]
    Fn -->|"Static HTML, CSS, JS, QR SVG"| Client
    Fn -.->|"8-10s visibility-aware polling"| Client
```

### Deployment Status

| Component | Status | Details |
|---|---|---|
| **Web Application** | 🟢 **Live** | [queuecare-five.vercel.app](https://queuecare-five.vercel.app) — Static PWA + SSR HTML routes on Vercel |
| **Serverless Backend** | 🟢 **Live** | Python 3.13 `BaseHTTPRequestHandler` adapter ([`api/index.py`](api/index.py)) + [`vercel.json`](vercel.json) rewrites |
| **Database Layer** | 🟢 **Verified** | Neon Serverless PostgreSQL (`ap-southeast-1`) with schema-per-tenant isolation via [`pg_db.py`](queuecare/pg_db.py) |
| **Clinic Registration Gate** | 🟢 **Secured** | `QUEUECARE_SETUP_KEY` active in production (`inviteRequired: true` on `/api/health`) |
| **Real-Time Sync** | 🟢 **Verified** | `VERCEL=1` disables SSE cleanly (`204`) and activates 8–10s polling fallback across all views |

---

## Project Structure

```text
QueueCare/
├── .env.example                      # Environment variable template (DB, setup key, WhatsApp, SMS)
├── .gitattributes                    # LF line-ending normalization
├── .gitignore                        # Excludes data/, backups/, *.sqlite3, .env*, caches
├── .python-version                   # Python 3.13 runtime pin for Vercel
├── .vercelignore                     # Excludes tests/, docs/, scripts/, local DBs from serverless bundle
├── LICENSE                           # MIT License
├── README.md
├── render.yaml                       # Alternative Render Free web service blueprint
├── requirements.txt                  # PostgreSQL driver dependency (psycopg[binary])
├── server.py                         # Local & Render entrypoint (ThreadingHTTPServer)
├── vercel.json                       # Vercel Python function config & path-preserving rewrites
├── api/
│   └── index.py                      # Vercel BaseHTTPRequestHandler adapter & __qc_path restorer
├── deploy/
│   ├── Caddyfile.example             # Self-hosted HTTPS reverse-proxy template (Caddy)
│   └── nginx.conf.example            # Self-hosted HTTPS reverse-proxy template (Nginx + SSE)
├── docs/
│   ├── architecture.md               # Multi-tenancy, concurrency, security & messaging specification
│   └── images/                       # Application screenshots
├── queuecare/
│   ├── __init__.py
│   ├── app.py                        # HTTP router, cookies/CSRF, security headers, SSE, REST API
│   ├── config.py                     # Env config (Vercel/Render auto-detection, rate limits, gateways)
│   ├── db.py                         # RegistryStore + per-clinic SQLite ClinicStore + legacy migration
│   ├── events.py                     # In-process thread-safe SSE ClinicEventBroker
│   ├── pg_db.py                      # PgRegistryStore, PgClinicStore & PgRateLimiter for PostgreSQL
│   ├── qr.py                         # Pure-Python ISO/IEC 18004 QR code SVG generator
│   ├── security.py                   # scrypt hashing, SHA-256 session tokens & SQLite rate limiter
│   ├── sms.py                        # Optional SMS webhook client
│   ├── validation.py                 # Strict input, +91 mobile, PIN strength & shift validation
│   └── whatsapp.py                   # Meta WhatsApp Business Cloud API template sender
├── scripts/
│   └── backup_clinics.py             # Scheduled online SQLite backups + PRAGMA integrity_check + pruning
├── static/
│   ├── index.html & portal.js        # Portal home & clinic code lookup
│   ├── new-clinic.html               # 1-minute clinic onboarding form
│   ├── clinic.html & clinic.js       # Patient booking & live queue view
│   ├── reception.html & reception.js # PIN-protected reception console & settings
│   ├── patient.html & patient.js     # Private patient status tracker & speech readout
│   ├── display.html & display.js     # Waiting-room TV monitor & voice announcements
│   ├── poster.html & poster.js       # Printable clinic QR poster
│   ├── common.js                     # Bilingual i18n, API/CSRF client, SSE helper & service worker reg
│   ├── styles.css                    # Responsive mobile-first design system
│   └── sw.js                         # Lightweight static-shell service worker (never caches API data)
└── tests/
    ├── test_queuecare.py             # 11 backend, security, isolation, WhatsApp/SMS & workflow tests
    ├── test_pg_backend.py            # 4 PostgreSQL schema-isolation & HTTP integration tests
    ├── test_vercel_adapter.py        # 4 Vercel adapter, rewrite restoration & SSE fallback tests
    └── test_browser_e2e.py           # 1 full headless Chrome CDP end-to-end UI test
```

---

## REST API Overview

| Method | Endpoint | Access | Purpose |
|---|---|---|---|
| `GET` | `/api/health` | Public | Service status, messaging config, invite-gate & SSE state |
| `GET` | `/api/clinics/creation-policy` | Public | Reports whether `QUEUECARE_SETUP_KEY` is required |
| `GET` | `/api/clinics/lookup?q=<code>` | Public | Resolves numeric Clinic Code or slug to clinic URLs |
| `POST` | `/api/clinics` | Public / Invite | Creates clinic tenant, schema/DB, owner account & session cookie |
| `GET` | `/c/<slug>/api/public/state` | Public | Live now-serving token, waiting list, shifts, holidays & estimates |
| `POST` | `/c/<slug>/api/bookings` | Public | Submits patient token request (`+91` validated, rate-limited) |
| `GET` | `/c/<slug>/api/patient/<key>` | Private Link | Returns patient status, ahead count, wait estimate & meta |
| `POST` | `/c/<slug>/api/patient/<key>/cancel` | Private Link | Self-cancels a `requested` or `confirmed` booking |
| `GET` | `/c/<slug>/api/events` | Public | SSE live updates (`204` on Vercel so clients poll every 8–10s) |
| `POST` | `/c/<slug>/api/staff/login` | Staff | PIN authentication setting `HttpOnly; SameSite=Strict` cookie |
| `GET` | `/c/<slug>/api/staff/dashboard` | Staff | Full queue state, phone numbers, stats, logs & staff list |
| `POST` | `/c/<slug>/api/staff/bookings` | Staff | Walk-in / phone-call token creation with instant confirmation |
| `POST` | `/c/<slug>/api/staff/bookings/<id>/action` | Staff | Transitions (`confirm`, `reject`, `call`, `done`, `no_show`, `cancel`) |
| `POST` | `/c/<slug>/api/staff/queue/advance` | Staff | Marks current patient `done` and calls next confirmed token |
| `GET` | `/c/<slug>/api/staff/export.csv` | Staff | Formula-injection-safe daily CSV export |
| `GET` | `/c/<slug>/api/staff/backup.sqlite3` | Owner | Downloads full portable `.sqlite3` clinic snapshot |

---

## Installation & Quick Start

### Prerequisites
- **Python 3.10+** (tested on **Python 3.13**)
- Optional: `psycopg[binary]` (only needed when connecting to PostgreSQL via `DATABASE_URL`)
- Optional: `pytest` & `websocket-client` + Chrome/Edge (for running the automated test suite)

### 1. Run Locally (Zero-Dependency SQLite Mode)

**Windows (PowerShell):**
```powershell
git clone https://github.com/kushagra3009/queuecare.git
cd queuecare
python server.py
```

**Linux / macOS:**
```bash
git clone https://github.com/kushagra3009/queuecare.git
cd queuecare
python3 server.py
```

Open **`http://127.0.0.1:8000`** in your browser:
- **`/`** — Open an existing clinic by Clinic Code or link name
- **`/new-clinic`** — Create a clinic in ~1 minute
- **`/c/<slug>`** — Patient booking page
- **`/c/<slug>/reception`** — Staff reception desk
- **`/c/<slug>/display`** — Waiting-room TV monitor
- **`/c/<slug>/poster`** — Printable QR poster

### 2. Run Locally Against PostgreSQL (Optional)

```powershell
pip install -r requirements.txt
$env:DATABASE_URL = "postgresql://user:password@host/db?sslmode=require"
python server.py
```

---

## Cloud Deployment

### Option A: Vercel + Neon PostgreSQL (Recommended Free Setup, ₹0)

1. Import this repository into [vercel.com](https://vercel.com) (auto-detects `api/index.py`, `vercel.json`, and `requirements.txt`).
2. In your Vercel project → **Storage** → **Create Database** → select **Neon** (Free) and connect it to the project (auto-injects `DATABASE_URL`).
3. In **Environment Variables** (Production), add `QUEUECARE_SETUP_KEY` with a strong invite secret to protect `/new-clinic`.
4. Redeploy. `VERCEL=1` automatically enables `QUEUECARE_TRUST_PROXY`, `QUEUECARE_SECURE_COOKIES`, and 8–10s polling fallback.

### Option B: Render + Neon PostgreSQL (Free Blueprint)

1. Create a free PostgreSQL database at [neon.tech](https://neon.tech) and copy its `DATABASE_URL`.
2. In [render.com](https://render.com), choose **New → Blueprint** (reads [`render.yaml`](render.yaml) automatically) and paste `DATABASE_URL`.
3. Copy the auto-generated `QUEUECARE_SETUP_KEY` from Render → **Environment** before registering clinics on `/new-clinic`.

### Option C: Self-Hosted VPS (Caddy / Nginx + SQLite)

Use [`deploy/Caddyfile.example`](deploy/Caddyfile.example) or [`deploy/nginx.conf.example`](deploy/nginx.conf.example) for HTTPS termination (with SSE buffering disabled), set `QUEUECARE_TRUST_PROXY=1`, `QUEUECARE_SECURE_COOKIES=1`, and `QUEUECARE_SETUP_KEY=<secret>`, and schedule automated snapshots:

```bash
python scripts/backup_clinics.py --keep 30
```

---

## Automated Verification

```powershell
python -m pytest -v tests/
```

All **20 automated tests** cover isolation, cryptography, concurrency, messaging adapters, cloud deployment, and real browser workflows:

- [`tests/test_queuecare.py`](tests/test_queuecare.py) (`11` tests): Strict per-clinic isolation, `scrypt` PIN strength & lockouts, session expiry, CSRF, `+91` mobile & shift/holiday validation, capacity limits, stale-day auto-closure, CSV formula escaping, QR SVG, WhatsApp/SMS resilience, SSE live push, and backup script integrity checks.
- [`tests/test_pg_backend.py`](tests/test_pg_backend.py) (`4` tests): Multi-schema PostgreSQL isolation (`clinic_<slug>`), `LOCK TABLE` token concurrency, `PgRateLimiter` lockouts, portable `.sqlite3` snapshot export, and HTTP `DATABASE_URL` routing.
- [`tests/test_vercel_adapter.py`](tests/test_vercel_adapter.py) (`4` tests): `VERCEL=1` defaults & overrides, `?__qc_path=...` rewrite restoration, missing `DATABASE_URL` `503` guard, static asset serving, and `204` SSE polling fallback.
- [`tests/test_browser_e2e.py`](tests/test_browser_e2e.py) (`1` end-to-end test): Real headless Chrome CDP workflow from `/new-clinic` creation through mobile हिन्दी booking, reception walk-in & `Next ▶` calls, QR poster, and Waiting Room TV display with zero uncaught JS exceptions.

---

## Technical Documentation & License

- **Architecture & Security Specification:** [`docs/architecture.md`](docs/architecture.md)
- **License:** [MIT License](LICENSE) — `Copyright (c) 2026 Kushagra Singh`
