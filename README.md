# Subscription Provisioning Engine

An asynchronous Python Telegram bot and modular Web Admin Command Center built with **aiogram 3.x**, **FastAPI + HTMX + Chart.js**, and **SQLite (WAL mode)** as an Automated Subscription, Wallet & Dynamic Access Provisioning Platform. It runs as a non-root three-container Docker Compose stack (`bot` + `dashboard` + `litestream` sidecar) built via GitHub Actions (GHCR), with continuous SQLite replication to **Cloudflare R2**, self-service Telegram users (Wallet + KPay/WavePay receipt approval), web & Telegram admin management for users, wallets, keys, and top-ups, multi-key ownership per user, non-destructive auto-expiry (0-byte data limit), automated Cloudflare Pages Dynamic Access Key (`ssconf://`) deployment, and local 1-minute server capacity monitoring.

---

## 1. Architecture Overview

```text
+--------------------+      Git Push (main)      +----------------------------+
|  Local Dev (macOS) | ------------------------> | GitHub Actions CI -> GHCR  |
|  Developer Workstation   |                           | (Private Docker Image)     |
+---------+----------+                           +-------------+--------------+
          | ./deploy.sh (SSH pull & restart)                   | docker compose pull
          v                                                    v
+---------------------------------------------------------------------------------+
|  Ubuntu VPS (node-sg-01.example.com) — /opt/subscription-provisioning-engine                         |
|                                                                                 |
|  +-----------------------------+  +-----------------------------+               |
|  | subscription-provisioning-engine (UID 1000)  |  | sub-engine-dashboard (1000)|               |
|  | aiogram 3.x + APScheduler   |  | FastAPI + HTMX + Chart.js   |               |
|  | Wrangler 4 CLI + DR scripts |  | 127.0.0.1:8080 (Auth+CSRF)  |               |
|  +------+---------------+------+  +------+-------+------+-------+               |
|         |               |                |       |      |                       |
|         | Read/Write    |  Shared R/W    |       |      | Local Telemetry       |
|         v               |  (WAL + flock) v       |      v                       |
|  ./data/vpn_bot.db <----+----------------+       |  ./data/metrics.db (Local)   |
|  (SQLite WAL Mode)      |                        |  1m CPU/RAM/Disk + 15m Traf  |
|         |               |                        |                              |
|         | WAL Sync      | HTTPS                  | Shared ./cf_pages_dist       |
|         v               v                        v (.cf_sync.lock)              |
|  [litestream:0.5] ------+-------------> [Cloudflare R2: sub-engine-dr-demo]     |
|  (vpn_bot.db ONLY)      |                                                       |
|                         |  Stateless Telegram HTTP (notify + receipt proxy)     |
|         +---------------+---------------+                                       |
|         v                               v                                       |
|  Outline Management API           Cloudflare Pages                              |
|  (SHA-256 Pinned)                 ssconf://keys.example.com                     |
+---------------------------------------------------------------------------------+
```

### Tech Stack
- **Container Runtime:** Multi-stage Docker image (`python:3.12-slim-bookworm` + `node:22-bookworm-slim` / `wrangler@4`), running as non-root `vpnbot` (UID/GID `1000`)
- **Telegram Framework:** `aiogram >= 3.13.0` (Async FSM, Routers, Filters)
- **Web Admin Command Center:** `FastAPI` + `uvicorn` + `Jinja2` + `HTMX` + `Tailwind CSS` + `Chart.js` + `python-multipart` (decoupled from `bot/`, bound to `127.0.0.1:8080`, HMAC-SHA256 CSRF protected)
- **Database:** `aiosqlite` (SQLite3 with `WAL` journal mode and `foreign_keys = ON`) — `/app/data/vpn_bot.db` for business data + local `/app/data/metrics.db` for high-frequency server telemetry
- **Continuous Backup & DR:** `litestream/litestream:0.5` streaming `vpn_bot.db` WAL segments to Cloudflare R2 (`sub-engine-dr-demo`) + `scripts/dr_reprovision.py` + encrypted off-server DR vault (`DISASTER_RECOVERY.md`)
- **HTTP Client:** `aiohttp` with SHA-256 certificate pinning for Outline Management API
- **Scheduler:** `APScheduler` (`AsyncIOScheduler`, Myanmar Time `UTC+6:30`)
- **Dynamic Key Distribution:** Cloudflare Pages via `wrangler pages deploy`
- **CI/CD:** GitHub Actions -> Private GitHub Container Registry (GHCR) + pull-only `deploy.sh`

---

## 2. Project Structure

```text
subscription-provisioning-engine/
├── .github/workflows/
│   └── docker-publish.yml         # CI: Python syntax check (incl. dashboard/ & scripts/) + GHCR image build
├── Dockerfile                     # Multi-stage image (Python 3.12 + Node 22/Wrangler + dashboard/ + scripts/)
├── .dockerignore                  # Excludes secrets, git, docs, and runtime volumes from image context
├── docker-compose.yml             # Production stack (bot + dashboard + litestream sidecar + bind volumes)
├── litestream.yml                 # Litestream v0.5 Cloudflare R2 replication config (vpn_bot.db only)
├── deploy.sh                      # Syncs docker-compose.yml & litestream.yml, pulls images, restarts stack
├── main.py                        # Bot entrypoint: initializes DB, services, routers, scheduler, polling
├── config.py                      # Loads environment variables from .env (incl. DB_PATH, METRICS_DB_PATH, dashboard)
├── requirements.txt               # Python dependencies (aiogram, aiosqlite, aiohttp, fastapi, uvicorn, jinja2, python-multipart)
├── DISASTER_RECOVERY.md           # End-to-end DR playbook (Scenarios 1–4, encrypted vault, restore drills)
├── README.md                      # Project documentation
├── .env.example                   # Template for required environment variables (safe to commit)
├── .gitignore                     # Excludes .env, data/, DB files, backups, dist artifacts, .wrangler/
│
├── scripts/
│   └── dr_reprovision.py          # DR script: recreates active Outline keys on a new server keeping dynamic_slug
│
├── database/
│   ├── schema.sql                 # SQLite DDL schema and indexes (incl. admin_audit_logs)
│   └── db.py                      # Async Database class, auto-migrations, CRUD, MMT stats & CSV exports, audit logs
│
├── services/
│   ├── outline_api.py             # Outline Management API client (keys, limits, 0-byte disable, rename, metrics)
│   ├── cloudflare_sync.py         # Converts ss:// to Outline JSON and deploys via wrangler (cross-process fcntl.flock)
│   ├── provisioning.py            # Orchestrates Outline + DB + suspend/resume/revoke + renewal logs + CF sync
│   ├── billing.py                 # Shared atomic top-up approve/reject + audit log + Telegram notification service
│   ├── telegram_notify.py         # Stateless Telegram Bot API HTTP helper (sendMessage + getFile proxy, zero polling)
│   └── scheduler.py               # Cron jobs: 15m expiry check, 09:00 MMT reminders, 00:00 MMT backups
│
├── dashboard/
│   ├── __init__.py                # Modular Web Admin Command Center package (decoupled from bot/)
│   ├── app.py                     # FastAPI entrypoint, lifespan (DB init + 1m/15m telemetry loops), router registration
│   ├── deps.py                    # Basic Auth + future Cf-Access, HMAC-SHA256 CSRF, Jinja mmt filter, shared pagination, DI
│   ├── metrics.py                 # Linux /proc metrics, local metrics.db, MMT KPI/cashflow queries, Min/Mean/Max & advisory
│   ├── routers/
│   │   ├── overview.py            # /, /partials/summary, /api/trends
│   │   ├── payments.py            # /payments, /partials/payments, approve/reject top-ups, /api/receipts/{file_id}
│   │   ├── users.py               # /users, /partials/users, create offline user, direct +Key, rename, wallet +/-, delete offline
│   │   └── keys.py                # /keys, /partials/keys, user-scoped header, sort, pagination, create/renew (incl. VIP), CF sync
│   └── templates/
│       ├── base.html              # 3X-UI-style collapsible left icon sidebar, HTMX CSRF header, shared chrome
│       ├── overview.html          # Executive Summary page + Chart.js trend modal
│       ├── payments.html          # Top-up approval queue, full-size receipt lightbox, ledger & audit trail
│       ├── users.html             # Users & Wallets page + Create/Wallet/Rename/Issue-Key modals
│       ├── keys.html              # Keys page + Create/Renew (Offline/Wallet/VIP)/Rename modals + dual copy helper
│       └── partials/
│           ├── pagination.html    # Reusable HTMX pagination & rows-per-page (5/10/25/50/100) bar for all table pages
│           ├── summary.html       # KPI strip, Server Resources card, Top 5 Usage, Expiring Soon, Recent Cashflow (MMT)
│           ├── payments_content.html # HTMX payments partial + OOB sidebar pending badge update
│           ├── users_content.html # HTMX paginated users table (Actions in 2nd column, +Key, Keys(N)) + summary strip
│           └── keys_content.html  # HTMX paginated keys table (user context card, Actions in 2nd column, ssconf:// & ss:// copy)
│
└── bot/
    ├── middlewares/
    │   └── admin_only.py          # IsAdminFilter restricting /admin handlers to ADMIN_IDS
    ├── states/
    │   ├── user_states.py         # FSM states: trial username, wallet top-up, new key label
    │   └── admin_states.py        # FSM states: offline user, add/edit key, rename user, search, wallet, settings, broadcast, plans, VIP
    ├── keyboards/
    │   ├── common.py              # Shared keyboards: one-tap Telegram CopyTextButton
    │   ├── user_kb.py             # 8-button user menu, wallet (incl. 8,000 MMK), single-column plans, multi-key selector
    │   └── admin_kb.py            # Admin panel, top-up approve/reject, user & per-key controls (suspend/resume/revoke/edit), plan editor
    └── handlers/
        ├── user_menu.py           # /start, free trial, multi-key stats, multi-key links, user guide
        ├── user_wallet.py         # Wallet view, KPay/WavePay payment instructions, receipt upload
        ├── user_shop.py           # Multi-key flow: renew existing key OR buy new key (self/friends)
        ├── admin_menu.py          # /admin dashboard, stats, payment settings, logs, plan management, broadcast, backup, CF sync
        ├── admin_topup.py         # Top-up queue: Approve, Edit Amount & Approve, Reject
        ├── admin_offline.py       # Create offline customers (with duplicate-name soft warning & error rollback)
        ├── admin_users.py         # Filter/search users, per-key view/add/renew/suspend/resume/revoke, edit name/label, delete offline user, wallet adjust
        └── admin_vip.py           # Issue and renew 0 MMK VIP keys with custom GB/duration and orphan rollback on API error
```

---

## 3. Core Business Logic & Design Notes

1. **Multi-Key Ownership (1-to-Many):**
   - A single row in `users` can own multiple rows in `subscriptions`, each identified by `key_label` (e.g., user's own phone + keys bought for friends/family).
   - `user_shop.py` detects whether a user already owns keys: first-time buyers go straight to plan selection, while existing users choose between **Renew Existing Key** (`usr:mode_renew`) and **Buy New Key** (`usr:mode_new`).
   - Free trials are strictly limited to once per Telegram user via `users.trial_used = 1`.

2. **Non-Destructive Auto-Expiry & Rolling Usage Math:**
   - Every 15 minutes, `BotScheduler.enforce_expirations()` finds expired `active` keys and sets their Outline data limit to **`0` bytes** (`disable_key`) instead of deleting them, marking `status = 'expired'`.
   - Because Outline Server tracks transfer usage on a rolling 30-day window, renewing an existing key computes `new_limit_bytes = current_used_bytes + plan_bytes` and stores `usage_baseline_bytes = current_used_bytes` in SQLite so renewed users receive their full new GB quota without changing links.
   - If a key was manually deleted in Outline Manager (`404`), `renew_subscription()` transparently creates a replacement Outline key while preserving the user's `dynamic_slug`.

3. **Cloudflare Pages Dynamic Key Sync (`services/cloudflare_sync.py`):**
   - Serialized via both an in-process `asyncio.Lock` and a cross-process POSIX file lock (`fcntl.flock` on `.cf_sync.lock`) so `bot` and `dashboard` containers never race on `wrangler` deployments.
   - On every key create/renew/revoke/expiry batch:
     1. Rebuilds `CF_PAGES_DIR` (`/app/cf_pages_dist`) cleanly.
     2. Writes `<dynamic_slug>.json` for every bot-managed subscription (`active` -> Shadowsocks JSON object; `expired`/`suspended` -> Outline client error JSON message).
     3. Writes `_headers` with `Cache-Control: no-store, no-cache, must-revalidate, max-age=0` on `/*.json`.
     4. Writes minimal `index.html` and custom `404.html` so Cloudflare Pages disables SPA fallback and returns true `HTTP/2 404` for deleted or non-existent `.json` keys.
     5. Runs `wrangler pages deploy` when `CF_SYNC_ENABLED=true`.
   - When `CF_SYNC_ENABLED=false`, `ProvisioningService.get_delivery_link()` falls back to raw `ss://` URLs.

4. **Wallet & Financial Integrity:**
   - All balance updates (`adjust_balance`, `approve_topup`) run atomically, log `balance_after` into `transactions`, and prevent negative balances.
   - If an Outline API call fails after deducting wallet funds, `provisioning.py` automatically refunds the user's wallet.
   - Every key creation, trial, and renewal is audited separately in `renewal_logs`.

5. **Database Migrations:**
   - `Database.init_db()` runs `schema.sql` (`CREATE TABLE IF NOT EXISTS`) followed by `_run_migrations()` (`PRAGMA table_info` checks + safe `ALTER TABLE ADD COLUMN`). Existing production DBs upgrade safely without data loss.

6. **Dynamic Plan & Pricing Management:**
   - From `/admin` -> `📦 Plans စီမံရန်`, administrators have full interactive control over subscription packages:
     - View detailed plan breakdowns (Name, GB, Duration, Price, Active status).
     - Modify Price (MMK), Data limit (GB), Duration (Days), and Plan Name with FSM interactive input validation.
     - Toggle Active/Hidden status on/off.
     - Delete obsolete plans with confirmation (foreign keys use `ON DELETE SET NULL`, preserving existing customer keys and historical renewal logs).
     - Modifications immediately apply to future user purchases and renewals without retroactively altering active customer quotas or past transactions.

7. **transport Resilience & Live Port Sync:**
   - Supports configurable Shadowsocks prefix (`OUTLINE_PREFIX`, e.g. `"POST "` or TLS binary prefix) injected into generated dynamic JSON configs.
   - Cloudflare Pages sync queries live Outline Management API keys to automatically reflect server port changes (e.g. port `443`) and updates cached URLs in SQLite with zero downtime.

8. **Admin User & Key Lifecycle Controls:**
   - **Key Controls (`admin_users.py` + `services/provisioning.py`):** Suspend (0-byte limit), Resume, Revoke (deletes Outline key + DB row + syncs Cloudflare 404), and Edit Key Label (updates SQLite + Outline Manager).
   - **User Controls:** Edit User Name, Delete Offline User (cascades key revocation), duplicate offline name soft warning, and orphan offline-user auto-rollback when Outline API creation fails. Manual admin wallet edits log `tx_type='admin_adjust'` so test credits do not inflate revenue.
   - **Default Plans:** Fresh installs seed `Standard (120 GB / 3,000 MMK)`, `Plus (250 GB / 5,000 MMK)`, and `Family (450 GB / 8,000 MMK)`.

9. **Web Admin Command Center & Server Capacity Monitoring (`dashboard/`):**
   - Runs in a dedicated container (`sub-engine-dashboard`) sharing the same GHCR image, decoupled from `bot/`, bound exclusively to **`127.0.0.1:8080`** with HTTP Basic Auth (`DASHBOARD_USERNAME` / `DASHBOARD_PASSWORD`), future Cloudflare Access email header support, and HMAC-SHA256 CSRF protection on all mutations.
   - **3X-UI–Style Collapsible Left Sidebar:** Compact icon-only rail (`64px` default, expandable to `224px` with `localStorage` persistence) linking **Overview** (`/`), **Users & Wallets** (`/users`), **Keys** (`/keys`), and **Payments** (`/payments`) with live HTMX out-of-band pending top-up badge.
   - **Overview (`/`):** 30s auto-refreshing KPIs (MMT Today/Monthly Revenue, Net Profit vs `SERVER_MONTHLY_COST_MMK`, Active/Expiring keys, 30-day Traffic, Action Queue), **Top 5 Data Usage** (linking directly to `/keys?sort_by=usage_desc`), Expiring Soon, Recent Cashflow (MMT), and Server Resources with **24h Min / Mean / Max**, **`Healthy / Warning / Critical`** indicators, and a 1-vCPU scaling advisory.
   - **Payments & Top-ups (`/payments`):** Shared `services/billing.py` workflow for approving, editing amount & approving, or rejecting KPay/WavePay receipts with automatic Telegram notifications via stateless `services/telegram_notify.py`. Receipt images remain on Telegram's cloud servers (zero SQLite/R2 bloat) and stream in memory through `/api/receipts/{file_id}` with 5-minute browser caching. Includes searchable Transactions Ledger and unified **Admin Audit Trail** (`admin_audit_logs`).
   - **Users & Wallets (`/users`) & Keys (`/keys`):** Full CRUD for offline users, direct **`+ Key`** modal on every user row (Offline/Wallet/VIP + optional Telegram delivery + instant `ssconf://` & `ss://` copy), user-scoped `/keys?user_id=<id>` header card, manual wallet `+/-` (`admin_adjust`), user/key renaming (key rename synced to Outline Manager), paid & VIP renewal, suspend/resume/revoke, manual Cloudflare sync, dual copy buttons (`ssconf://` dynamic + `ss://` raw), sorting by Expiry/Usage/Name, Actions positioned in the 2nd column, and reusable HTMX pagination (`partials/pagination.html`, default **10 rows/page**, selectable **5 / 10 / 25 / 50 / 100**, Prev/Next).
   - **Local High-Frequency Telemetry (`/app/data/metrics.db`):** Separate local SQLite WAL file (`METRICS_DB_PATH`, excluded from Litestream R2 replication) running **1-minute** host CPU/RAM/Disk (`host_metrics_1m`, 31-day retention) and **15-minute** Outline traffic snapshots (`traffic_snapshots_15m`, 90-day retention). Interactive Chart.js modals (`1d / 7d / 14d / 30d`, MMT) support **`Min | Mean | Max (Peak)`** toggles and dashed hourly `CPU % (Peak)` overlay.

10. **Timezone Policy (Store UTC, Present MMT):**
   - SQLite stores all timestamps in **UTC (`UTC+0`)** for reliable string sorting, expiry checks, and server portability.
   - All human-facing views — Telegram bot messages/logs, Web Dashboard tables/charts, daily/monthly revenue cutoffs (`+390 minutes`), backup filenames, and CSV exports (`created_at_mmt`, `expires_at_mmt`, `old_expires_at_mmt`, `new_expires_at_mmt`) — present **Myanmar Time (`MMT, UTC+6:30`)**.

---

## 4. Database Schema Summary

### Business Database (`/app/data/vpn_bot.db` — Replicated via Litestream to R2)

| Table | Purpose |
| :--- | :--- |
| `users` | Telegram (`source='telegram'`) and Offline (`source='offline'`) customers, `balance` (MMK), `trial_used`. |
| `plans` | Admin-configurable packages (`name`, `data_gb`, `duration_days`, `price_mmk`, `is_active`). |
| `subscriptions` | Multi-key records (`key_label`, `outline_key_id`, `access_url`, `dynamic_slug`, `data_limit_gb`, `usage_baseline_bytes`, `expires_at`, `status`). |
| `topup_requests` | KPay/WavePay receipt approval queue (`pending`, `approved`, `rejected`, Telegram `receipt_file_id`). |
| `transactions` | Financial audit trail (`topup`, `purchase`, `renew`, `offline_sale`, `admin_adjust`) with `balance_after`. |
| `renewal_logs` | Key lifecycle audit (`new`, `renew`, `trial`, `vip_free`, `old_expires_at`, `new_expires_at`, `performed_by`). |
| `admin_audit_logs` | Unified Web + Telegram admin action audit trail (`actor`, `source`, `action`, `target_type`, `target_id`, `details`). |
| `settings` | Dynamic key-value config editable via `/admin` (KPay/WavePay numbers & names, FB/TG links, trial days/GB). |

### Local Telemetry Database (`/app/data/metrics.db` — Ephemeral Local Only, Not Replicated)

| Table | Purpose |
| :--- | :--- |
| `host_metrics_1m` | 1-minute host CPU %, RAM %, and Disk % snapshots (31-day rolling retention). |
| `traffic_snapshots_15m` | 15-minute Outline 30-day rolling traffic (GB) and active key count snapshots (90-day rolling retention). |

---

## 5. Production Server Setup (Docker Compose + GHCR + Litestream)

### Prerequisites (Ubuntu VPS)
- Docker Engine & Docker Compose plugin (`docker compose version`)
- Running Outline VPN Server with Management API credentials (`/opt/outline/access.txt`)
- GitHub Personal Access Token (classic) scoped **only** to `read:packages`
- Private Cloudflare R2 bucket (`sub-engine-dr-demo`) and bucket-scoped R2 API token (`Object Read & Write`)

### Initial Server Bootstrap
```bash
# 1. Create runtime directory and persistent volume folders
sudo mkdir -p /opt/subscription-provisioning-engine/{data,backups,cf_pages_dist}
sudo chown -R 1000:1000 /opt/subscription-provisioning-engine/{data,backups,cf_pages_dist}

# 2. Authenticate Docker to private GHCR (one-time)
echo "YOUR_READ_PACKAGES_PAT" | docker login ghcr.io -u your-org --password-stdin
chmod 600 /root/.docker/config.json

# 3. Upload production .env from encrypted DR Vault (never commit .env to Git)
#    Must include Bot, Outline, Cloudflare Pages, and Litestream R2 variables
chmod 600 /opt/subscription-provisioning-engine/.env
```

### Accessing the Executive Summary Dashboard
The dashboard binds strictly to `127.0.0.1:8080` on the VPS (never exposed publicly). Access it from macOS via an SSH tunnel (or optionally behind Cloudflare Tunnel + Access):
```bash
ssh -N -L 8080:127.0.0.1:8080 root@203.0.113.10
# Open http://localhost:8080 in your browser
```

### Runtime Management Commands (on VPS)
```bash
cd /opt/subscription-provisioning-engine
docker compose ps                           # Check bot, dashboard, and litestream status
docker compose logs -f --tail=50 bot        # Stream bot logs
docker compose logs -f --tail=50 dashboard  # Stream dashboard logs
docker compose logs --tail=30 litestream    # Check R2 replication logs
docker compose up -d                        # Recreate containers (REQUIRED after .env changes)
docker compose pull && docker compose up -d
```
*(Note: Never rely on `docker compose restart` after editing `.env`—only `docker compose up -d` reloads updated environment variables.)*

---

## 6. Local Development & CI/CD Deploy Workflow

1. Edit code locally on macOS in `/path/to/subscription-provisioning-engine`.
2. Commit and push to `main` (`git status` must NEVER include `.env`, `data/`, `.wrangler/`, `*.db`, or `*.csv`).
3. Wait for GitHub Actions (`CI - Validate & Publish Docker Image`) to turn green (~1 min).
4. Deploy the updated stack to the VPS from macOS:
   ```bash
   # Default targets root@203.0.113.10 directly with zero DNS lookups
   ./deploy.sh
   # Or pass an explicit SSH target if needed:
   ./deploy.sh root@203.0.113.10
   ```
   `deploy.sh` syncs `docker-compose.yml` and `litestream.yml`, enforces `644` permissions, pulls the latest `bot` and `litestream` images, recreates containers, and prunes dangling images.

---

## 7. Raw Server IP Architecture & Domain Policy

1. **Raw Server IP for VPN Connections (`203.0.113.10:443`):**
   - Outline dynamic keys (`ssconf://keys.example.com/<slug>.json`) deliver `"server": "203.0.113.10"` directly to customer apps.
2. **DNS-Free Admin Deployment (`./deploy.sh`):**
   - `deploy.sh` defaults to `root@203.0.113.10`, enabling fast, reliable deployments even if local DNS servers or subdomains face connectivity issues.
3. **Procedure in Case of Future Need to Change to a Domain Name:**
   - If an administrator ever wishes to bind a domain name to the Outline server instead of the raw IP:
     1. Create a DNS `A` record pointing the domain (e.g., `vpn.example.com`) to the VPS IP (`203.0.113.10`).
     2. Update the Outline Server's `hostnameForAccessKeys` via Outline API or Shadowbox config:
        ```bash
        curl --insecure -X PUT https://127.0.0.1:12345/.../server/hostname-for-access-keys -d '{"hostname":"vpn.example.com"}'
        ```
     3. In Telegram `/admin`, tap **"🔄 CF Sync ပြန်တင်ရန်"**. The bot will query the live Outline API, detect the new hostname, update cached URLs in SQLite, and immediately re-deploy all `*.json` dynamic keys with `"server": "vpn.example.com"`.

---

## 8. Security, Backup & Operations Checklist

- **Secrets Hygiene & DR Vault:** Store master copies of `.env` (`prod.env`), `outline-access.txt`, GHCR PAT, Cloudflare tokens, and VPS SSH key inside an encrypted encrypted vault (`DR-Vault.kdbx`). Keep `/opt/subscription-provisioning-engine/.env` and `/root/.docker/config.json` permissions at `600`.
- **Pull-Only CD Model:** VPS SSH keys are never stored in GitHub Secrets; the VPS uses a least-privilege `read:packages` PAT to pull private images only when triggered manually via `./deploy.sh`.
- **Non-Root Container Execution & Localhost Dashboard Binding:** `bot`, `dashboard`, and `litestream` all run as UID/GID `1000` with `no-new-privileges:true` and read-only `litestream.yml`. The dashboard binds exclusively to `127.0.0.1:8080` and is protected by `DASHBOARD_PASSWORD`.
- **Cloudflare API Token Scope:**
  - Pages token: strictly **Account -> Cloudflare Pages -> Edit** (optionally filtered by VPS static IP).
  - R2 token: strictly **Object Read & Write** scoped to the `sub-engine-dr-demo` bucket only.
- **Cloudflare Zone Security for Dynamic Keys:** Outline Client cannot solve browser JS/cookie challenges (`HTTP 403 cf-mitigated: challenge`). On the `example.com` zone:
  - Set **Security -> Bots -> Bot Fight Mode** to **Off** (on Cloudflare Free plan).
  - Keep the **Configuration Rule** `Outline Keys No Challenge` (`Hostname equals keys.example.com`) active with **Browser Integrity Check: Off**, **RUM: Disabled**, **Zaraz: Disabled**, and **Email Obfuscation: Off**.
- **Database Protection & Backups:**
  - Never delete `/opt/subscription-provisioning-engine/data/vpn_bot.db*` in production once live customers are onboarded.
  - **Primary backup:** Continuous SQLite WAL replication of `vpn_bot.db` to Cloudflare R2 via Litestream (`~1–10s` RPO). (`metrics.db` is intentionally local-only telemetry and auto-recreates on a fresh host.)
  - **Secondary backup:** Daily `00:00 MMT` automated Telegram backups (`vpn_bot.db`, `customers.csv`, `transactions.csv`, `renewals.csv`) sent to `ADMIN_IDS`, plus manual `/admin -> Backup`.
  - Follow `DISASTER_RECOVERY.md` for full recovery playbooks (Scenarios 1–4) and monthly restore drills.

---

## 9. Future Roadmap & Scaling Plan

The current single-VPS containerized setup (`Docker Compose` + SQLite WAL + Litestream R2 + Executive Dashboard + single Outline node) handles several thousand users reliably with near-zero RPO and minimal operational overhead. Below is the phased roadmap for scaling into a multi-server and multi-cloud Kubernetes deployment.

### Phase 1 & 2A–2D: Web Admin Command Center & Customer Migration (In Progress)
- ✅ **Phase 1 Executive Summary Dashboard:** FastAPI + HTMX + Chart.js dashboard with local telemetry (`metrics.db`), Min/Mean/Max trends, and 1-vCPU capacity alerts.
- ✅ **Phase 2A–2C Full Web Operations:** Modular routers (`overview`, `payments`, `users`, `keys`), shared `BillingService` + stateless `TelegramNotifier`, `admin_audit_logs`, cross-process CF sync lock, 3X-UI–style left icon rail, dual `ssconf://` / `ss://` copy, key sorting, and unified MMT presentation/CSV exports.
- **Phase 2D (Next):** Web Plans CRUD (`/plans`), Payment/Trial Settings editor, and RBAC (`owner` / `support` / `viewer`) fronted by Cloudflare Tunnel + Cloudflare Access (`dash.example.com`).
- **Customer Onboarding from `node-eu-01`:** Complete phased Expiry-Wave migration of existing `node-eu-01` customers onto `node-sg-01` so SQLite remains the single source of truth for all Cloudflare Pages dynamic keys.
- **Payment Expansion:** Add optional automated payment channels (e.g., Telegram Stars) alongside the existing KPay/WavePay semi-auto approval queue.

### Phase 2: Multi-Server & Multi-Cloud VPN Nodes
- **Database Extension:** Introduce a `servers` table (`id`, `name`, `region`, `api_url`, `cert_sha256`, `max_keys`, `is_active`) and add `server_id` to `subscriptions` (keying Outline metrics by composite `(server_id, outline_key_id)`).
- **Dynamic Client Factory:** Refactor `ProvisioningService` to resolve the target `OutlineClient` per `server_id` rather than a single global instance.
- **Zero-Downtime Server Migration:** Leverage existing `ssconf://keys.example.com/<slug>.json` dynamic keys so users can be moved across regions/providers (e.g., Singapore, Japan, Germany) without re-importing links in their Outline client.
- **Load-Aware Provisioning:** Support user region selection or automatic least-loaded server placement.

### Phase 3: Containerization & Disaster Recovery (Completed Baseline + Optional Enhancement)
- ✅ **Docker & GHCR CI:** Multi-stage `Dockerfile`, `docker-compose.yml`, non-root runtime, and automated GitHub Actions builds to private GHCR are live.
- ✅ **Continuous DR & Re-provisioning:** Litestream v0.5 sidecar replicating SQLite WAL to Cloudflare R2 (`sub-engine-dr-demo`), `scripts/dr_reprovision.py`, encrypted off-server vault, and `DISASTER_RECOVERY.md` are verified.
- **Slim Image Optimization (Optional):** Replace the `wrangler` Node.js CLI subprocess in `services/cloudflare_sync.py` with direct Cloudflare Pages REST API uploads via `aiohttp` to eliminate the Node.js runtime layer.

### Phase 4: Database & Kubernetes (Multi-Cloud HA) Readiness
- **Managed PostgreSQL Migration:** Swap the `aiosqlite` implementation inside `database/db.py` to `asyncpg` / `SQLAlchemy 2.0 (async)` with Alembic migrations and native database PITR when multi-replica HA is required.
- **Stateless Bot Replicas:**
  - Replace `MemoryStorage` with **Redis** for persistent `aiogram` FSM state across pod restarts.
  - Switch from Telegram Long Polling to **Webhook mode** behind a Kubernetes Ingress / Cloudflare Tunnel.
  - Move `APScheduler` background tasks (`enforce_expirations`, `send_expiry_reminders`, `daily_backup`) to native Kubernetes **`CronJob`** manifests to prevent duplicate execution across replicas.
- **Identity & Secrets Management:** Use GitHub OIDC for cloud/cluster deployments and store runtime secrets in Kubernetes `Secret` / External Secrets Operator.
