# Disaster Recovery & Node Migration Runbook

This runbook documents end-to-end Disaster Recovery (DR) procedures for the containerized **Subscription Provisioning Engine** (`ghcr.io/your-org/subscription-provisioning-engine:latest`), **SQLite + Litestream v0.5 (S3/R2)** continuous replication, and **Cloudflare Pages** dynamic access configurations (`ssconf://keys.example.com`).

## 1. Architecture & Backup Inventory

| Component | Implementation |
| :--- | :--- |
| **Primary Database** | SQLite (WAL mode) — Host: `/opt/subscription-engine/data/vpn_bot.db` (Container: `/app/data/vpn_bot.db`, including `admin_audit_logs`; receipt images stay on Telegram servers via `receipt_file_id`). |
| **Local Telemetry DB** | SQLite (WAL mode) — `/opt/subscription-engine/data/metrics.db` (ephemeral host/usage metrics; intentionally excluded from Litestream replication and recreated automatically on fresh hosts). |
| **Continuous Backup** | **Litestream** (`litestream/litestream:0.5`) streaming `vpn_bot.db` WAL segments every `10s` to a private S3/R2 bucket (`sub-engine-dr-demo`). |
| **Secondary Backup** | Automated daily Telegram backup (`vpn_bot.db` + customers/transactions/renewals CSV exports) sent to configured `ADMIN_IDS`. |
| **Off-Server Secret Vault** | Encrypted password manager / secret vault synced off-host storing `.env`, node API credentials, container registry PAT (`read:packages`), and object-storage keys. |
| **Dynamic Config Endpoint** | `ssconf://keys.example.com/<slug>.json#<label>` (Cloudflare Pages project: `demo-keys`). |

> **Container `.env` Reload Rule:** After modifying `/opt/subscription-engine/.env`, always run `docker compose up -d` (not `docker compose restart`) so updated environment variables are injected into containers.

## 2. Secret Vault & Configuration Sync

Maintain an off-host encrypted vault as the source of truth for runtime secrets:

1. **Production `.env`** (exact copy of `/opt/subscription-engine/.env`)
2. **Access Node API Credentials** (`OUTLINE_API_URL` and `OUTLINE_CERT_SHA256`)
3. **Container Registry Read-Only PAT** (`read:packages` for `ghcr.io/your-org/...`)
4. **Cloudflare Pages & Object Storage (R2/S3) Tokens**
5. **Host SSH Key** (never stored in CI/GitHub Secrets)

When updating `.env`:
```bash
# 1. Update your encrypted secret vault first, export temporarily to /tmp/prod.env
scp /tmp/prod.env deploy@203.0.113.10:/opt/subscription-engine/.env
ssh deploy@203.0.113.10 "chmod 600 /opt/subscription-engine/.env && cd /opt/subscription-engine && docker compose up -d"
rm -f /tmp/prod.env
```

## 3. Full Host Recovery / Node Migration Procedure

Because active clients resolve dynamic access slugs (`ssconf://keys.example.com/<slug>.json`), migrating to a replacement server (`node-sg-01` -> `node-sg-02`) requires zero client re-imports once configs are republished.

### Step 1: Provision Replacement Node
1. Install Docker Engine + Docker Compose and the target access server on the new host (`203.0.113.20`).
2. Record the new `OUTLINE_API_URL` and `OUTLINE_CERT_SHA256` in your encrypted vault and update `prod.env`.

### Step 2: Quiesce Old Host (If Reachable)
Flush final SQLite WAL segments to object storage before stopping services:
```bash
ssh deploy@203.0.113.10 "cd /opt/subscription-engine && docker compose stop bot dashboard && sleep 15 && docker compose down"
```

### Step 3: Prepare Directories & Registry Auth on New Host
```bash
ssh deploy@203.0.113.20 "mkdir -p /opt/subscription-engine/{data,backups,cf_pages_dist} && chown -R 1000:1000 /opt/subscription-engine/{data,backups,cf_pages_dist}"
ssh deploy@203.0.113.20 "echo 'YOUR_READ_PACKAGES_PAT' | docker login ghcr.io -u your-org --password-stdin && chmod 600 ~/.docker/config.json"
```

### Step 4: Deploy Compose Files & `.env`
```bash
scp /tmp/prod.env deploy@203.0.113.20:/opt/subscription-engine/.env
ssh deploy@203.0.113.20 "chmod 600 /opt/subscription-engine/.env"
rm -f /tmp/prod.env

./deploy.sh deploy@203.0.113.20
```

### Step 5: Restore SQLite Database via Litestream
Stop `bot` and `dashboard`, restore `vpn_bot.db` from R2/S3, and verify SQLite integrity:
```bash
ssh deploy@203.0.113.20 "cd /opt/subscription-engine && docker compose stop bot dashboard litestream"
ssh deploy@203.0.113.20 "cd /opt/subscription-engine && docker compose run --rm litestream restore -config /etc/litestream.yml -o /app/data/vpn_bot.db /app/data/vpn_bot.db"
ssh deploy@203.0.113.20 "cd /opt/subscription-engine && docker compose run --rm bot python -c \"import sqlite3; c=sqlite3.connect('/app/data/vpn_bot.db'); print(c.execute('PRAGMA integrity_check').fetchall())\""
```

### Step 6: Re-Provision Active Access Keys on the New Node
Preview first with `--dry-run`, then execute:
```bash
ssh deploy@203.0.113.20 "cd /opt/subscription-engine && docker compose run --rm bot python scripts/dr_reprovision.py --dry-run"
ssh deploy@203.0.113.20 "cd /opt/subscription-engine && docker compose run --rm bot python scripts/dr_reprovision.py --yes"
```

### Step 7: Start Services & Republish Dynamic Configs
```bash
ssh deploy@203.0.113.20 "cd /opt/subscription-engine && docker compose up -d && docker compose ps"
```
Trigger a manual Cloudflare Pages sync from the Web Command Center (`/keys`) or Telegram `/admin` panel so all `keys.example.com/<slug>.json` files point to the new node.

## 4. Dry-Run Verification Schedule

Periodically test backup restorability into a temporary path without touching production data:
```bash
ssh deploy@203.0.113.10 "cd /opt/subscription-engine && docker compose run --rm litestream restore -config /etc/litestream.yml -o /tmp/dr_test.db /app/data/vpn_bot.db && rm -f /tmp/dr_test.db"
```
