PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- Users table supporting both Telegram and Offline customers
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    telegram_id INTEGER UNIQUE,
    username TEXT,
    display_name TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'telegram',   -- 'telegram' or 'offline'
    balance INTEGER NOT NULL DEFAULT 0,        -- Wallet balance in MMK
    trial_used INTEGER NOT NULL DEFAULT 0,     -- 0 = eligible, 1 = already claimed
    is_banned INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Subscription plans configurable from Admin panel
CREATE TABLE IF NOT EXISTS plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    data_gb REAL NOT NULL,
    duration_days INTEGER NOT NULL,
    price_mmk INTEGER NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1
);

-- Outline VPN keys (1 user can own multiple keys with distinct key_label)
CREATE TABLE IF NOT EXISTS subscriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    plan_id INTEGER,
    key_label TEXT NOT NULL DEFAULT 'Default',
    outline_key_id TEXT NOT NULL,
    access_url TEXT NOT NULL,
    dynamic_slug TEXT UNIQUE,
    data_limit_gb REAL NOT NULL,
    usage_baseline_bytes INTEGER NOT NULL DEFAULT 0,
    expires_at TEXT NOT NULL,                  -- ISO8601 UTC timestamp
    status TEXT NOT NULL DEFAULT 'active',     -- 'active', 'expired', 'suspended'
    reminded_3d INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (plan_id) REFERENCES plans(id) ON DELETE SET NULL
);

-- Pending and processed KPay/WavePay top-up requests
CREATE TABLE IF NOT EXISTS topup_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    amount_mmk INTEGER NOT NULL,
    payment_method TEXT NOT NULL,              -- 'kpay' or 'wavepay'
    receipt_file_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',    -- 'pending', 'approved', 'rejected'
    admin_note TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    processed_at TEXT,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

-- Financial deposit, deduction, and sale audit log
CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    type TEXT NOT NULL,                        -- 'topup', 'purchase', 'renew', 'offline_sale', 'admin_adjust'
    amount_mmk INTEGER NOT NULL,
    balance_after INTEGER,
    description TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

-- Dedicated subscription creation and renewal history
CREATE TABLE IF NOT EXISTS renewal_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    subscription_id INTEGER,
    plan_id INTEGER,
    plan_name TEXT NOT NULL,
    action TEXT NOT NULL,                      -- 'new', 'renew', 'trial'
    payment_mode TEXT NOT NULL,                -- 'wallet', 'offline', 'trial'
    amount_mmk INTEGER NOT NULL DEFAULT 0,
    duration_days INTEGER NOT NULL,
    data_gb REAL NOT NULL,
    old_expires_at TEXT,
    new_expires_at TEXT NOT NULL,
    performed_by TEXT NOT NULL DEFAULT 'user', -- 'user' or 'admin'
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (subscription_id) REFERENCES subscriptions(id) ON DELETE SET NULL,
    FOREIGN KEY (plan_id) REFERENCES plans(id) ON DELETE SET NULL
);

-- Key-value store for dynamic bot settings
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Admin audit trail across both Telegram and Web Dashboard actions
CREATE TABLE IF NOT EXISTS admin_audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor TEXT NOT NULL,                       -- e.g., 'admin', 'owner@example.com', 'tg:123456789'
    source TEXT NOT NULL DEFAULT 'web',        -- 'web' or 'telegram'
    action TEXT NOT NULL,                      -- e.g., 'topup_approve', 'topup_reject'
    target_type TEXT NOT NULL,                 -- e.g., 'topup', 'user', 'subscription', 'plan'
    target_id TEXT,
    details TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Indexes for frequent queries
CREATE INDEX IF NOT EXISTS idx_users_telegram_id ON users(telegram_id);
CREATE INDEX IF NOT EXISTS idx_subs_user_status ON subscriptions(user_id, status);
CREATE INDEX IF NOT EXISTS idx_subs_expires_at ON subscriptions(expires_at);
CREATE INDEX IF NOT EXISTS idx_topups_status ON topup_requests(status);
CREATE INDEX IF NOT EXISTS idx_tx_user_id ON transactions(user_id);
CREATE INDEX IF NOT EXISTS idx_renewals_user_id ON renewal_logs(user_id);
CREATE INDEX IF NOT EXISTS idx_audit_created_at ON admin_audit_logs(created_at);

