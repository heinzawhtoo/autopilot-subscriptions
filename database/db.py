from __future__ import annotations

import csv
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, AsyncIterator

import aiosqlite


DEFAULT_SETTINGS: dict[str, str] = {
    "kpay_number": "09-000-000-000",
    "kpay_name": "Demo Account",
    "wavepay_number": "09-000-000-000",
    "wavepay_name": "Demo Account",
    "contact_fb": "https://example.com",
    "contact_tg": "https://example.com",
    "trial_days": "1",
    "trial_gb": "2",
}


MMT_TZ = timezone(timedelta(hours=6, minutes=30))


def utc_now_str() -> str:
    """Return fixed-width UTC ISO8601 timestamp safe for SQLite string sorting."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(ts: str) -> datetime:
    """Parse stored UTC timestamp string (ISO8601 or SQLite space-separated) into aware datetime."""
    dt = datetime.fromisoformat(ts.strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def format_mmt_ts(ts: str | None) -> str:
    """Convert a stored UTC timestamp string to Myanmar Time (YYYY-MM-DD HH:MM:SS) for exports."""
    if not ts:
        return ""
    try:
        return parse_utc(ts).astimezone(MMT_TZ).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return str(ts)


class Database:
    """Async SQLite manager with WAL mode, auto-migrations, and multi-key CRUD."""

    def __init__(self, db_path: str, schema_path: str) -> None:
        self.db_path = db_path
        self.schema_path = schema_path

    @asynccontextmanager
    async def connect(self) -> AsyncIterator[aiosqlite.Connection]:
        conn = await aiosqlite.connect(self.db_path)
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA foreign_keys = ON;")
        await conn.execute("PRAGMA busy_timeout = 5000;")
        try:
            yield conn
        finally:
            await conn.close()

    async def init_db(self) -> None:
        """Initialize schema and apply safe migrations for existing databases."""
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        schema_sql = Path(self.schema_path).read_text(encoding="utf-8")

        async with self.connect() as conn:
            await conn.executescript(schema_sql)
            await self._run_migrations(conn)
            await conn.commit()

    async def _run_migrations(self, conn: aiosqlite.Connection) -> None:
        """Add newly introduced columns if upgrading an older database file."""
        migrations = [
            ("users", "trial_used", "INTEGER NOT NULL DEFAULT 0"),
            ("subscriptions", "usage_baseline_bytes", "INTEGER NOT NULL DEFAULT 0"),
            ("subscriptions", "key_label", "TEXT NOT NULL DEFAULT 'Default'"),
            ("transactions", "balance_after", "INTEGER"),
        ]
        for table, column, col_def in migrations:
            cursor = await conn.execute(f"PRAGMA table_info({table})")
            existing_cols = {row["name"] for row in await cursor.fetchall()}
            if column not in existing_cols:
                await conn.execute(
                    f"ALTER TABLE {table} ADD COLUMN {column} {col_def}"
                )

        # Backfill default key_label with owner's display_name where untouched
        await conn.execute(
            """
            UPDATE subscriptions
            SET key_label = (
                SELECT display_name FROM users WHERE users.id = subscriptions.user_id
            )
            WHERE key_label IS NULL OR key_label = '' OR key_label = 'Default'
            """
        )

        # Ensure admin_audit_logs exists on upgraded production DBs
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS admin_audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                actor TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'web',
                action TEXT NOT NULL,
                target_type TEXT NOT NULL,
                target_id TEXT,
                details TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_audit_created_at ON admin_audit_logs(created_at)"
        )

    async def seed_default_plans(self) -> None:
        async with self.connect() as conn:
            cursor = await conn.execute("SELECT COUNT(*) AS cnt FROM plans")
            row = await cursor.fetchone()
            if row["cnt"] > 0:
                return

            defaults = [
                ("Standard 120GB (1 Month)", 120.0, 30, 3000),
                ("Plus 250GB (1 Month)", 250.0, 30, 5000),
                ("Family 450GB (1 Month)", 450.0, 30, 8000),
            ]
            await conn.executemany(
                """
                INSERT INTO plans (name, data_gb, duration_days, price_mmk)
                VALUES (?, ?, ?, ?)
                """,
                defaults,
            )
            await conn.commit()

    async def seed_default_settings(self) -> None:
        async with self.connect() as conn:
            await conn.executemany(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                list(DEFAULT_SETTINGS.items()),
            )
            await conn.commit()

    # -------------------- Settings --------------------

    async def get_setting(self, key: str, default: str = "") -> str:
        async with self.connect() as conn:
            cursor = await conn.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)
            )
            row = await cursor.fetchone()
            return row["value"] if row else default

    async def set_setting(self, key: str, value: str) -> None:
        async with self.connect() as conn:
            await conn.execute(
                """
                INSERT INTO settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value.strip()),
            )
            await conn.commit()

    async def get_all_settings(self) -> dict[str, str]:
        result = dict(DEFAULT_SETTINGS)
        async with self.connect() as conn:
            cursor = await conn.execute("SELECT key, value FROM settings")
            for row in await cursor.fetchall():
                result[row["key"]] = row["value"]
        return result

    # -------------------- Users --------------------

    async def get_or_create_telegram_user(
        self,
        telegram_id: int,
        username: str | None,
        display_name: str,
    ) -> dict[str, Any]:
        async with self.connect() as conn:
            cursor = await conn.execute(
                "SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)
            )
            row = await cursor.fetchone()
            if row:
                await conn.execute(
                    "UPDATE users SET username = ?, display_name = ? WHERE id = ?",
                    (username, display_name, row["id"]),
                )
                await conn.commit()
                cursor = await conn.execute(
                    "SELECT * FROM users WHERE id = ?", (row["id"],)
                )
                return dict(await cursor.fetchone())

            cursor = await conn.execute(
                """
                INSERT INTO users (telegram_id, username, display_name, source)
                VALUES (?, ?, ?, 'telegram')
                """,
                (telegram_id, username, display_name),
            )
            await conn.commit()
            user_id = cursor.lastrowid
            cursor = await conn.execute("SELECT * FROM users WHERE id = ?", (user_id,))
            return dict(await cursor.fetchone())

    async def create_offline_user(
        self, display_name: str, username: str | None = None
    ) -> dict[str, Any]:
        async with self.connect() as conn:
            cursor = await conn.execute(
                """
                INSERT INTO users (telegram_id, username, display_name, source)
                VALUES (NULL, ?, ?, 'offline')
                """,
                (username, display_name),
            )
            await conn.commit()
            user_id = cursor.lastrowid
            cursor = await conn.execute("SELECT * FROM users WHERE id = ?", (user_id,))
            return dict(await cursor.fetchone())

    async def delete_offline_user_if_empty(self, user_id: int) -> bool:
        """Delete an offline user only if they have zero subscriptions and zero transactions."""
        async with self.connect() as conn:
            c = await conn.execute(
                "SELECT COUNT(*) AS cnt FROM subscriptions WHERE user_id = ?",
                (user_id,),
            )
            if (await c.fetchone())["cnt"] > 0:
                return False
            c = await conn.execute(
                "SELECT COUNT(*) AS cnt FROM transactions WHERE user_id = ?",
                (user_id,),
            )
            if (await c.fetchone())["cnt"] > 0:
                return False
            cursor = await conn.execute(
                "DELETE FROM users WHERE id = ? AND source = 'offline'",
                (user_id,),
            )
            await conn.commit()
            return cursor.rowcount > 0

    async def delete_offline_user(self, user_id: int) -> bool:
        """Delete an offline user and cascade-delete their subscriptions/transactions."""
        async with self.connect() as conn:
            cursor = await conn.execute(
                "DELETE FROM users WHERE id = ? AND source = 'offline'",
                (user_id,),
            )
            await conn.commit()
            return cursor.rowcount > 0

    async def delete_subscription(self, sub_id: int) -> bool:
        """Delete a subscription row (renewal_logs keep history via ON DELETE SET NULL)."""
        async with self.connect() as conn:
            cursor = await conn.execute(
                "DELETE FROM subscriptions WHERE id = ?",
                (sub_id,),
            )
            await conn.commit()
            return cursor.rowcount > 0

    async def find_users_by_name(
        self, name: str, limit: int = 5
    ) -> list[dict[str, Any]]:
        """Find existing users with exact or similar display_name (case-insensitive)."""
        clean = name.strip()
        if not clean:
            return []
        pattern = f"%{clean}%"
        async with self.connect() as conn:
            cursor = await conn.execute(
                """
                SELECT * FROM users
                WHERE LOWER(display_name) = LOWER(?)
                   OR display_name LIKE ?
                ORDER BY
                    CASE WHEN LOWER(display_name) = LOWER(?) THEN 0 ELSE 1 END,
                    id DESC
                LIMIT ?
                """,
                (clean, pattern, clean, limit),
            )
            return [dict(r) for r in await cursor.fetchall()]

    async def get_user_by_id(self, user_id: int) -> dict[str, Any] | None:
        async with self.connect() as conn:
            cursor = await conn.execute("SELECT * FROM users WHERE id = ?", (user_id,))
            row = await cursor.fetchone()
            return dict(row) if row else None

    async def update_user_display_name(self, user_id: int, display_name: str) -> None:
        async with self.connect() as conn:
            await conn.execute(
                "UPDATE users SET display_name = ? WHERE id = ?",
                (display_name.strip(), user_id),
            )
            await conn.commit()

    async def mark_trial_used(self, user_id: int) -> None:
        async with self.connect() as conn:
            await conn.execute(
                "UPDATE users SET trial_used = 1 WHERE id = ?", (user_id,)
            )
            await conn.commit()

    async def search_users(self, keyword: str, limit: int = 20) -> list[dict[str, Any]]:
        pattern = f"%{keyword.strip()}%"
        async with self.connect() as conn:
            cursor = await conn.execute(
                """
                SELECT DISTINCT u.*
                FROM users u
                LEFT JOIN subscriptions s ON s.user_id = u.id
                WHERE u.display_name LIKE ?
                   OR u.username LIKE ?
                   OR CAST(u.telegram_id AS TEXT) LIKE ?
                   OR s.outline_key_id LIKE ?
                   OR s.key_label LIKE ?
                ORDER BY u.id DESC
                LIMIT ?
                """,
                (pattern, pattern, pattern, pattern, pattern, limit),
            )
            return [dict(r) for r in await cursor.fetchall()]

    async def get_users_by_filter(
        self, filter_type: str, limit: int = 25
    ) -> list[dict[str, Any]]:
        now = utc_now_str()
        in_3d = (datetime.now(timezone.utc) + timedelta(days=3)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )

        queries = {
            "active": (
                """
                SELECT DISTINCT u.* FROM users u
                JOIN subscriptions s ON s.user_id = u.id
                WHERE s.status = 'active'
                ORDER BY s.expires_at ASC LIMIT ?
                """,
                (limit,),
            ),
            "expiring": (
                """
                SELECT DISTINCT u.* FROM users u
                JOIN subscriptions s ON s.user_id = u.id
                WHERE s.status = 'active' AND s.expires_at > ? AND s.expires_at <= ?
                ORDER BY s.expires_at ASC LIMIT ?
                """,
                (now, in_3d, limit),
            ),
            "expired": (
                """
                SELECT DISTINCT u.* FROM users u
                JOIN subscriptions s ON s.user_id = u.id
                WHERE s.status IN ('expired', 'suspended')
                ORDER BY s.updated_at DESC LIMIT ?
                """,
                (limit,),
            ),
            "offline": (
                "SELECT * FROM users WHERE source = 'offline' ORDER BY id DESC LIMIT ?",
                (limit,),
            ),
            "telegram": (
                "SELECT * FROM users WHERE source = 'telegram' ORDER BY id DESC LIMIT ?",
                (limit,),
            ),
        }

        sql, params = queries.get(
            filter_type, ("SELECT * FROM users ORDER BY id DESC LIMIT ?", (limit,))
        )
        async with self.connect() as conn:
            cursor = await conn.execute(sql, params)
            return [dict(r) for r in await cursor.fetchall()]

    async def list_users_with_key_counts(
        self,
        keyword: str = "",
        source: str = "all",
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """List users with active/total key counts and nearest expiry for Web Dashboard."""
        clauses: list[str] = []
        params: list[Any] = []

        if source in ("telegram", "offline"):
            clauses.append("u.source = ?")
            params.append(source)

        clean_kw = keyword.strip()
        if clean_kw:
            pattern = f"%{clean_kw}%"
            clauses.append(
                "(u.display_name LIKE ? OR COALESCE(u.username, '') LIKE ? "
                "OR CAST(COALESCE(u.telegram_id, '') AS TEXT) LIKE ? "
                "OR EXISTS (SELECT 1 FROM subscriptions sx WHERE sx.user_id = u.id "
                "AND (sx.key_label LIKE ? OR sx.outline_key_id LIKE ?)))"
            )
            params.extend([pattern, pattern, pattern, pattern, pattern])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)

        async with self.connect() as conn:
            cursor = await conn.execute(
                f"""
                SELECT u.*,
                       COUNT(s.id) AS total_keys,
                       COUNT(CASE WHEN s.status = 'active' THEN 1 END) AS active_keys,
                       MIN(CASE WHEN s.status = 'active' THEN s.expires_at END) AS nearest_expiry
                FROM users u
                LEFT JOIN subscriptions s ON s.user_id = u.id
                {where_sql}
                GROUP BY u.id
                ORDER BY u.id DESC
                LIMIT ?
                """,
                params,
            )
            return [dict(r) for r in await cursor.fetchall()]

    async def list_subscriptions_filtered(
        self,
        keyword: str = "",
        status_filter: str = "all",
        user_id: int | None = None,
        limit: int = 150,
    ) -> list[dict[str, Any]]:
        """List subscriptions joined with user and plan metadata for Web Dashboard."""
        now = utc_now_str()
        in_7d = (datetime.now(timezone.utc) + timedelta(days=7)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        clauses: list[str] = []
        params: list[Any] = []

        if user_id is not None:
            clauses.append("s.user_id = ?")
            params.append(user_id)

        if status_filter == "active":
            clauses.append("s.status = 'active'")
        elif status_filter == "expiring":
            clauses.append("s.status = 'active' AND s.expires_at > ? AND s.expires_at <= ?")
            params.extend([now, in_7d])
        elif status_filter in ("expired", "suspended"):
            clauses.append("s.status = ?")
            params.append(status_filter)

        clean_kw = keyword.strip()
        if clean_kw:
            pattern = f"%{clean_kw}%"
            clauses.append(
                "(s.key_label LIKE ? OR u.display_name LIKE ? OR COALESCE(u.username, '') LIKE ? "
                "OR s.outline_key_id LIKE ? OR COALESCE(s.dynamic_slug, '') LIKE ?)"
            )
            params.extend([pattern, pattern, pattern, pattern, pattern])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)

        async with self.connect() as conn:
            cursor = await conn.execute(
                f"""
                SELECT s.*, u.display_name, u.username, u.source, u.telegram_id,
                       p.name AS plan_name
                FROM subscriptions s
                JOIN users u ON u.id = s.user_id
                LEFT JOIN plans p ON p.id = s.plan_id
                {where_sql}
                ORDER BY
                    CASE s.status WHEN 'active' THEN 0 WHEN 'expired' THEN 1 ELSE 2 END,
                    s.expires_at ASC,
                    s.id DESC
                LIMIT ?
                """,
                params,
            )
            return [dict(r) for r in await cursor.fetchall()]

    # -------------------- Wallet & Transactions --------------------

    async def adjust_balance(
        self,
        user_id: int,
        amount_mmk: int,
        tx_type: str,
        description: str = "",
    ) -> int:
        async with self.connect() as conn:
            cursor = await conn.execute(
                "SELECT balance FROM users WHERE id = ?", (user_id,)
            )
            row = await cursor.fetchone()
            if not row:
                raise ValueError(f"User ID {user_id} not found")

            new_balance = row["balance"] + amount_mmk
            if new_balance < 0:
                raise ValueError("Insufficient wallet balance")

            await conn.execute(
                "UPDATE users SET balance = ? WHERE id = ?", (new_balance, user_id)
            )
            await conn.execute(
                """
                INSERT INTO transactions (user_id, type, amount_mmk, balance_after, description)
                VALUES (?, ?, ?, ?, ?)
                """,
                (user_id, tx_type, amount_mmk, new_balance, description),
            )
            await conn.commit()
            return new_balance

    async def record_transaction(
        self,
        user_id: int,
        tx_type: str,
        amount_mmk: int,
        description: str = "",
    ) -> None:
        async with self.connect() as conn:
            cursor = await conn.execute(
                "SELECT balance FROM users WHERE id = ?", (user_id,)
            )
            row = await cursor.fetchone()
            bal = row["balance"] if row else 0
            await conn.execute(
                """
                INSERT INTO transactions (user_id, type, amount_mmk, balance_after, description)
                VALUES (?, ?, ?, ?, ?)
                """,
                (user_id, tx_type, amount_mmk, bal, description),
            )
            await conn.commit()

    async def get_recent_transactions(self, limit: int = 15) -> list[dict[str, Any]]:
        async with self.connect() as conn:
            cursor = await conn.execute(
                """
                SELECT t.*, u.display_name, u.source
                FROM transactions t
                JOIN users u ON u.id = t.user_id
                ORDER BY t.id DESC
                LIMIT ?
                """,
                (limit,),
            )
            return [dict(r) for r in await cursor.fetchall()]

    async def search_transactions(
        self,
        keyword: str = "",
        tx_type: str = "all",
        limit: int = 60,
    ) -> list[dict[str, Any]]:
        """Search and filter transactions for the Web Dashboard ledger."""
        clauses: list[str] = []
        params: list[Any] = []

        if tx_type and tx_type != "all":
            clauses.append("t.type = ?")
            params.append(tx_type)

        clean_kw = keyword.strip()
        if clean_kw:
            pattern = f"%{clean_kw}%"
            clauses.append(
                "(u.display_name LIKE ? OR COALESCE(u.username, '') LIKE ? OR COALESCE(t.description, '') LIKE ?)"
            )
            params.extend([pattern, pattern, pattern])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)

        async with self.connect() as conn:
            cursor = await conn.execute(
                f"""
                SELECT t.*, u.display_name, u.username, u.source
                FROM transactions t
                JOIN users u ON u.id = t.user_id
                {where_sql}
                ORDER BY t.id DESC
                LIMIT ?
                """,
                params,
            )
            return [dict(r) for r in await cursor.fetchall()]

    # -------------------- Renewal History --------------------

    async def record_renewal_log(
        self,
        user_id: int,
        subscription_id: int | None,
        plan_id: int | None,
        plan_name: str,
        action: str,
        payment_mode: str,
        amount_mmk: int,
        duration_days: int,
        data_gb: float,
        old_expires_at: str | None,
        new_expires_at: str,
        performed_by: str = "user",
    ) -> int:
        async with self.connect() as conn:
            cursor = await conn.execute(
                """
                INSERT INTO renewal_logs (
                    user_id, subscription_id, plan_id, plan_name,
                    action, payment_mode, amount_mmk, duration_days,
                    data_gb, old_expires_at, new_expires_at, performed_by
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    subscription_id,
                    plan_id,
                    plan_name,
                    action,
                    payment_mode,
                    amount_mmk,
                    duration_days,
                    data_gb,
                    old_expires_at,
                    new_expires_at,
                    performed_by,
                ),
            )
            await conn.commit()
            return cursor.lastrowid

    async def get_recent_renewals(self, limit: int = 15) -> list[dict[str, Any]]:
        async with self.connect() as conn:
            cursor = await conn.execute(
                """
                SELECT r.*, u.display_name, u.source, s.key_label
                FROM renewal_logs r
                JOIN users u ON u.id = r.user_id
                LEFT JOIN subscriptions s ON s.id = r.subscription_id
                ORDER BY r.id DESC
                LIMIT ?
                """,
                (limit,),
            )
            return [dict(r) for r in await cursor.fetchall()]

    # -------------------- Plans --------------------

    async def add_plan(
        self, name: str, data_gb: float, duration_days: int, price_mmk: int
    ) -> int:
        async with self.connect() as conn:
            cursor = await conn.execute(
                """
                INSERT INTO plans (name, data_gb, duration_days, price_mmk)
                VALUES (?, ?, ?, ?)
                """,
                (name, data_gb, duration_days, price_mmk),
            )
            await conn.commit()
            return cursor.lastrowid

    async def get_active_plans(self) -> list[dict[str, Any]]:
        async with self.connect() as conn:
            cursor = await conn.execute(
                "SELECT * FROM plans WHERE is_active = 1 ORDER BY price_mmk ASC"
            )
            return [dict(r) for r in await cursor.fetchall()]

    async def get_all_plans(self) -> list[dict[str, Any]]:
        async with self.connect() as conn:
            cursor = await conn.execute("SELECT * FROM plans ORDER BY id ASC")
            return [dict(r) for r in await cursor.fetchall()]

    async def get_plan_by_id(self, plan_id: int) -> dict[str, Any] | None:
        async with self.connect() as conn:
            cursor = await conn.execute("SELECT * FROM plans WHERE id = ?", (plan_id,))
            row = await cursor.fetchone()
            return dict(row) if row else None

    async def toggle_plan_active(self, plan_id: int) -> int | None:
        async with self.connect() as conn:
            cursor = await conn.execute(
                "SELECT is_active FROM plans WHERE id = ?", (plan_id,)
            )
            row = await cursor.fetchone()
            if not row:
                return None
            new_state = 0 if row["is_active"] == 1 else 1
            await conn.execute(
                "UPDATE plans SET is_active = ? WHERE id = ?", (new_state, plan_id)
            )
            await conn.commit()
            return new_state

    async def update_plan(
        self,
        plan_id: int,
        *,
        name: str | None = None,
        data_gb: float | None = None,
        duration_days: int | None = None,
        price_mmk: int | None = None,
        is_active: int | None = None,
    ) -> bool:
        """Update one or more fields of an existing plan."""
        fields: list[str] = []
        values: list[Any] = []

        if name is not None:
            fields.append("name = ?")
            values.append(name.strip())
        if data_gb is not None:
            fields.append("data_gb = ?")
            values.append(float(data_gb))
        if duration_days is not None:
            fields.append("duration_days = ?")
            values.append(int(duration_days))
        if price_mmk is not None:
            fields.append("price_mmk = ?")
            values.append(int(price_mmk))
        if is_active is not None:
            fields.append("is_active = ?")
            values.append(int(is_active))

        if not fields:
            return False

        values.append(plan_id)
        sql = f"UPDATE plans SET {', '.join(fields)} WHERE id = ?"
        async with self.connect() as conn:
            cursor = await conn.execute(sql, values)
            await conn.commit()
            return cursor.rowcount > 0

    async def delete_plan(self, plan_id: int) -> bool:
        """Delete a plan by ID (foreign keys use ON DELETE SET NULL)."""
        async with self.connect() as conn:
            cursor = await conn.execute("DELETE FROM plans WHERE id = ?", (plan_id,))
            await conn.commit()
            return cursor.rowcount > 0

    # -------------------- Multi-Key Subscriptions --------------------

    async def create_subscription(
        self,
        user_id: int,
        plan_id: int | None,
        key_label: str,
        outline_key_id: str,
        access_url: str,
        dynamic_slug: str | None,
        data_limit_gb: float,
        expires_at: str,
        usage_baseline_bytes: int = 0,
    ) -> dict[str, Any]:
        now = utc_now_str()
        async with self.connect() as conn:
            cursor = await conn.execute(
                """
                INSERT INTO subscriptions (
                    user_id, plan_id, key_label, outline_key_id, access_url,
                    dynamic_slug, data_limit_gb, usage_baseline_bytes,
                    expires_at, status, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
                """,
                (
                    user_id,
                    plan_id,
                    key_label.strip(),
                    outline_key_id,
                    access_url,
                    dynamic_slug,
                    data_limit_gb,
                    usage_baseline_bytes,
                    expires_at,
                    now,
                    now,
                ),
            )
            await conn.commit()
            sub_id = cursor.lastrowid
            cursor = await conn.execute(
                """
                SELECT s.*, p.name AS plan_name
                FROM subscriptions s
                LEFT JOIN plans p ON p.id = s.plan_id
                WHERE s.id = ?
                """,
                (sub_id,),
            )
            return dict(await cursor.fetchone())

    async def get_subscription_by_id(self, sub_id: int) -> dict[str, Any] | None:
        async with self.connect() as conn:
            cursor = await conn.execute(
                """
                SELECT s.*, p.name AS plan_name
                FROM subscriptions s
                LEFT JOIN plans p ON p.id = s.plan_id
                WHERE s.id = ?
                """,
                (sub_id,),
            )
            row = await cursor.fetchone()
            return dict(row) if row else None

    async def get_user_subscriptions(
        self, user_id: int, include_suspended: bool = False
    ) -> list[dict[str, Any]]:
        """Return all keys owned by a user (active first, then expired)."""
        if include_suspended:
            status_clause = ""
        else:
            status_clause = "AND s.status IN ('active', 'expired')"

        async with self.connect() as conn:
            cursor = await conn.execute(
                f"""
                SELECT s.*, p.name AS plan_name
                FROM subscriptions s
                LEFT JOIN plans p ON p.id = s.plan_id
                WHERE s.user_id = ? {status_clause}
                ORDER BY
                    CASE s.status WHEN 'active' THEN 0 WHEN 'expired' THEN 1 ELSE 2 END,
                    s.id DESC
                """,
                (user_id,),
            )
            return [dict(r) for r in await cursor.fetchall()]

    async def get_all_subscriptions_for_sync(self) -> list[dict[str, Any]]:
        """Return all subscriptions that have a dynamic_slug for Cloudflare JSON generation."""
        async with self.connect() as conn:
            cursor = await conn.execute(
                """
                SELECT id, user_id, key_label, outline_key_id, access_url, dynamic_slug, status
                FROM subscriptions
                WHERE dynamic_slug IS NOT NULL AND dynamic_slug != ''
                ORDER BY id ASC
                """
            )
            return [dict(r) for r in await cursor.fetchall()]

    async def update_subscription(
        self,
        sub_id: int,
        *,
        plan_id: int | None = None,
        key_label: str | None = None,
        outline_key_id: str | None = None,
        access_url: str | None = None,
        expires_at: str | None = None,
        data_limit_gb: float | None = None,
        usage_baseline_bytes: int | None = None,
        status: str | None = None,
        reminded_3d: int | None = None,
    ) -> None:
        fields: list[str] = []
        values: list[Any] = []

        if plan_id is not None:
            fields.append("plan_id = ?")
            values.append(plan_id)
        if key_label is not None:
            fields.append("key_label = ?")
            values.append(key_label.strip())
        if outline_key_id is not None:
            fields.append("outline_key_id = ?")
            values.append(outline_key_id)
        if access_url is not None:
            fields.append("access_url = ?")
            values.append(access_url)
        if expires_at is not None:
            fields.append("expires_at = ?")
            values.append(expires_at)
        if data_limit_gb is not None:
            fields.append("data_limit_gb = ?")
            values.append(data_limit_gb)
        if usage_baseline_bytes is not None:
            fields.append("usage_baseline_bytes = ?")
            values.append(usage_baseline_bytes)
        if status is not None:
            fields.append("status = ?")
            values.append(status)
        if reminded_3d is not None:
            fields.append("reminded_3d = ?")
            values.append(reminded_3d)

        if not fields:
            return

        fields.append("updated_at = ?")
        values.append(utc_now_str())
        values.append(sub_id)

        async with self.connect() as conn:
            await conn.execute(
                f"UPDATE subscriptions SET {', '.join(fields)} WHERE id = ?",
                values,
            )
            await conn.commit()

    async def get_expired_active_subscriptions(self) -> list[dict[str, Any]]:
        now = utc_now_str()
        async with self.connect() as conn:
            cursor = await conn.execute(
                """
                SELECT s.*, u.telegram_id, u.display_name, u.source
                FROM subscriptions s
                JOIN users u ON u.id = s.user_id
                WHERE s.status = 'active' AND s.expires_at <= ?
                """,
                (now,),
            )
            return [dict(r) for r in await cursor.fetchall()]

    async def get_latest_renewal_action(self, subscription_id: int) -> str | None:
        """Return the most recent renewal_logs.action for a given subscription_id."""
        async with self.connect() as conn:
            cursor = await conn.execute(
                """
                SELECT action FROM renewal_logs
                WHERE subscription_id = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (subscription_id,),
            )
            row = await cursor.fetchone()
            return row["action"] if row else None

    async def get_expiring_soon_subscriptions(
        self, days: int = 3
    ) -> list[dict[str, Any]]:
        now = utc_now_str()
        cutoff = (datetime.now(timezone.utc) + timedelta(days=days)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        async with self.connect() as conn:
            cursor = await conn.execute(
                """
                SELECT s.*, u.telegram_id, u.display_name, u.balance
                FROM subscriptions s
                JOIN users u ON u.id = s.user_id
                WHERE s.status = 'active'
                  AND s.reminded_3d = 0
                  AND s.expires_at > ?
                  AND s.expires_at <= ?
                """,
                (now, cutoff),
            )
            return [dict(r) for r in await cursor.fetchall()]

    # -------------------- Top-up Requests --------------------

    async def create_topup_request(
        self,
        user_id: int,
        amount_mmk: int,
        payment_method: str,
        receipt_file_id: str,
    ) -> int:
        async with self.connect() as conn:
            cursor = await conn.execute(
                """
                INSERT INTO topup_requests (
                    user_id, amount_mmk, payment_method, receipt_file_id
                )
                VALUES (?, ?, ?, ?)
                """,
                (user_id, amount_mmk, payment_method, receipt_file_id),
            )
            await conn.commit()
            return cursor.lastrowid

    async def get_pending_topups(self) -> list[dict[str, Any]]:
        async with self.connect() as conn:
            cursor = await conn.execute(
                """
                SELECT t.*, u.telegram_id, u.display_name, u.username
                FROM topup_requests t
                JOIN users u ON u.id = t.user_id
                WHERE t.status = 'pending'
                ORDER BY t.id ASC
                """
            )
            return [dict(r) for r in await cursor.fetchall()]

    async def get_topup_by_id(self, topup_id: int) -> dict[str, Any] | None:
        async with self.connect() as conn:
            cursor = await conn.execute(
                """
                SELECT t.*, u.telegram_id, u.display_name, u.username, u.balance
                FROM topup_requests t
                JOIN users u ON u.id = t.user_id
                WHERE t.id = ?
                """,
                (topup_id,),
            )
            row = await cursor.fetchone()
            return dict(row) if row else None

    async def get_topups_filtered(
        self, status: str = "pending", limit: int = 50
    ) -> list[dict[str, Any]]:
        """Return top-up requests filtered by status ('pending', 'approved', 'rejected', 'all')."""
        async with self.connect() as conn:
            if status in ("pending", "approved", "rejected"):
                order = "ASC" if status == "pending" else "DESC"
                cursor = await conn.execute(
                    f"""
                    SELECT t.*, u.telegram_id, u.display_name, u.username, u.balance
                    FROM topup_requests t
                    JOIN users u ON u.id = t.user_id
                    WHERE t.status = ?
                    ORDER BY t.id {order}
                    LIMIT ?
                    """,
                    (status, limit),
                )
            else:
                cursor = await conn.execute(
                    """
                    SELECT t.*, u.telegram_id, u.display_name, u.username, u.balance
                    FROM topup_requests t
                    JOIN users u ON u.id = t.user_id
                    ORDER BY t.id DESC
                    LIMIT ?
                    """,
                    (limit,),
                )
            return [dict(r) for r in await cursor.fetchall()]

    async def record_audit_log(
        self,
        actor: str,
        source: str,
        action: str,
        target_type: str,
        target_id: str | int | None = None,
        details: str = "",
    ) -> int:
        """Persist an admin action into admin_audit_logs."""
        async with self.connect() as conn:
            cursor = await conn.execute(
                """
                INSERT INTO admin_audit_logs
                    (actor, source, action, target_type, target_id, details, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    actor.strip() or "admin",
                    source,
                    action,
                    target_type,
                    str(target_id) if target_id is not None else None,
                    details,
                    utc_now_str(),
                ),
            )
            await conn.commit()
            return cursor.lastrowid

    async def get_recent_audit_logs(self, limit: int = 30) -> list[dict[str, Any]]:
        """Fetch the most recent admin audit entries."""
        async with self.connect() as conn:
            cursor = await conn.execute(
                """
                SELECT * FROM admin_audit_logs
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            )
            return [dict(r) for r in await cursor.fetchall()]

    async def approve_topup(
        self,
        topup_id: int,
        approved_amount: int | None = None,
        admin_note: str = "",
    ) -> dict[str, Any] | None:
        now = utc_now_str()
        async with self.connect() as conn:
            cursor = await conn.execute(
                "SELECT * FROM topup_requests WHERE id = ? AND status = 'pending'",
                (topup_id,),
            )
            req = await cursor.fetchone()
            if not req:
                return None

            final_amount = (
                approved_amount if approved_amount is not None else req["amount_mmk"]
            )
            if final_amount <= 0:
                raise ValueError("Approved amount must be greater than zero")

            cursor = await conn.execute(
                "SELECT balance FROM users WHERE id = ?", (req["user_id"],)
            )
            new_balance = (await cursor.fetchone())["balance"] + final_amount

            await conn.execute(
                """
                UPDATE topup_requests
                SET status = 'approved', amount_mmk = ?, admin_note = ?, processed_at = ?
                WHERE id = ?
                """,
                (final_amount, admin_note, now, topup_id),
            )
            await conn.execute(
                "UPDATE users SET balance = ? WHERE id = ?",
                (new_balance, req["user_id"]),
            )
            await conn.execute(
                """
                INSERT INTO transactions (user_id, type, amount_mmk, balance_after, description)
                VALUES (?, 'topup', ?, ?, ?)
                """,
                (
                    req["user_id"],
                    final_amount,
                    new_balance,
                    f"Top-up #{topup_id} ({req['payment_method']})",
                ),
            )
            await conn.commit()

            cursor = await conn.execute(
                """
                SELECT t.*, u.telegram_id, u.display_name, u.balance
                FROM topup_requests t
                JOIN users u ON u.id = t.user_id
                WHERE t.id = ?
                """,
                (topup_id,),
            )
            return dict(await cursor.fetchone())

    async def reject_topup(
        self, topup_id: int, admin_note: str = ""
    ) -> dict[str, Any] | None:
        now = utc_now_str()
        async with self.connect() as conn:
            cursor = await conn.execute(
                "SELECT * FROM topup_requests WHERE id = ? AND status = 'pending'",
                (topup_id,),
            )
            req = await cursor.fetchone()
            if not req:
                return None

            await conn.execute(
                """
                UPDATE topup_requests
                SET status = 'rejected', admin_note = ?, processed_at = ?
                WHERE id = ?
                """,
                (admin_note, now, topup_id),
            )
            await conn.commit()

            cursor = await conn.execute(
                """
                SELECT t.*, u.telegram_id, u.display_name
                FROM topup_requests t
                JOIN users u ON u.id = t.user_id
                WHERE t.id = ?
                """,
                (topup_id,),
            )
            return dict(await cursor.fetchone())

    # -------------------- Dashboard, Broadcast & CSV Exports --------------------

    async def get_dashboard_stats(self) -> dict[str, Any]:
        now_utc = datetime.now(timezone.utc)
        now = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
        in_3d = (now_utc + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        now_mmt = now_utc.astimezone(MMT_TZ)
        today_prefix = now_mmt.strftime("%Y-%m-%d")
        month_prefix = now_mmt.strftime("%Y-%m")

        async with self.connect() as conn:
            c = await conn.execute(
                """
                SELECT
                    COUNT(CASE WHEN u.source = 'telegram' THEN s.id END) AS active_tg,
                    COUNT(CASE WHEN u.source = 'offline' THEN s.id END) AS active_off
                FROM subscriptions s
                JOIN users u ON u.id = s.user_id
                WHERE s.status = 'active'
                """
            )
            active_row = await c.fetchone()

            c = await conn.execute(
                """
                SELECT COUNT(*) AS cnt FROM subscriptions
                WHERE status = 'active' AND expires_at > ? AND expires_at <= ?
                """,
                (now, in_3d),
            )
            expiring_3d = (await c.fetchone())["cnt"]

            c = await conn.execute(
                "SELECT COUNT(*) AS cnt FROM topup_requests WHERE status = 'pending'"
            )
            pending_topups = (await c.fetchone())["cnt"]

            c = await conn.execute(
                """
                SELECT COALESCE(SUM(amount_mmk), 0) AS total
                FROM transactions
                WHERE type IN ('topup', 'offline_sale')
                  AND SUBSTR(datetime(created_at, '+390 minutes'), 1, 10) = ?
                """,
                (today_prefix,),
            )
            today_revenue = (await c.fetchone())["total"]

            c = await conn.execute(
                """
                SELECT COALESCE(SUM(amount_mmk), 0) AS total
                FROM transactions
                WHERE type IN ('topup', 'offline_sale')
                  AND SUBSTR(datetime(created_at, '+390 minutes'), 1, 7) = ?
                """,
                (month_prefix,),
            )
            month_revenue = (await c.fetchone())["total"]

            c = await conn.execute("SELECT COUNT(*) AS cnt FROM users")
            total_users = (await c.fetchone())["cnt"]

            return {
                "active_tg": active_row["active_tg"] or 0,
                "active_off": active_row["active_off"] or 0,
                "active_total": (active_row["active_tg"] or 0)
                + (active_row["active_off"] or 0),
                "total_users": total_users,
                "expiring_3d": expiring_3d,
                "pending_topups": pending_topups,
                "today_revenue": today_revenue,
                "month_revenue": month_revenue,
            }

    async def get_broadcast_targets(self, target_group: str) -> list[int]:
        if target_group == "active":
            sql = """
                SELECT DISTINCT u.telegram_id FROM users u
                JOIN subscriptions s ON s.user_id = u.id
                WHERE u.telegram_id IS NOT NULL AND u.is_banned = 0 AND s.status = 'active'
            """
        elif target_group == "expired":
            sql = """
                SELECT DISTINCT u.telegram_id FROM users u
                JOIN subscriptions s ON s.user_id = u.id
                WHERE u.telegram_id IS NOT NULL AND u.is_banned = 0
                  AND s.status IN ('expired', 'suspended')
                  AND u.id NOT IN (
                      SELECT user_id FROM subscriptions WHERE status = 'active'
                  )
            """
        else:
            sql = """
                SELECT telegram_id FROM users
                WHERE telegram_id IS NOT NULL AND is_banned = 0
            """

        async with self.connect() as conn:
            cursor = await conn.execute(sql)
            return [r["telegram_id"] for r in await cursor.fetchall()]

    async def export_customers_csv(self, csv_path: Path) -> Path:
        """Export all users and all of their keys (multi-key aware) to CSV in MMT (UTC+6:30)."""
        csv_path.parent.mkdir(parents=True, exist_ok=True)
        async with self.connect() as conn:
            cursor = await conn.execute(
                """
                SELECT
                    u.id AS user_id,
                    u.source,
                    u.telegram_id,
                    u.username,
                    u.display_name,
                    u.balance AS balance_mmk,
                    s.id AS sub_id,
                    s.key_label,
                    s.outline_key_id,
                    s.data_limit_gb,
                    s.expires_at,
                    s.status AS sub_status,
                    s.dynamic_slug,
                    s.access_url
                FROM users u
                LEFT JOIN subscriptions s ON s.user_id = u.id
                ORDER BY u.id ASC, s.id ASC
                """
            )
            rows = await cursor.fetchall()

        headers = [
            "user_id", "source", "telegram_id", "username", "display_name",
            "balance_mmk", "sub_id", "key_label", "outline_key_id",
            "data_limit_gb", "expires_at_mmt", "sub_status", "dynamic_slug", "access_url",
        ]
        with csv_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(headers)
            for r in rows:
                writer.writerow([
                    r["user_id"], r["source"], r["telegram_id"], r["username"],
                    r["display_name"], r["balance_mmk"], r["sub_id"], r["key_label"],
                    r["outline_key_id"], r["data_limit_gb"],
                    format_mmt_ts(r["expires_at"]), r["sub_status"],
                    r["dynamic_slug"], r["access_url"],
                ])
        return csv_path

    async def export_transactions_csv(self, csv_path: Path) -> Path:
        """Export financial transactions to CSV with MMT (UTC+6:30) timestamps."""
        csv_path.parent.mkdir(parents=True, exist_ok=True)
        async with self.connect() as conn:
            cursor = await conn.execute(
                """
                SELECT t.id, t.created_at, u.display_name, u.source,
                       t.type, t.amount_mmk, t.balance_after, t.description
                FROM transactions t
                JOIN users u ON u.id = t.user_id
                ORDER BY t.id DESC
                """
            )
            rows = await cursor.fetchall()

        headers = [
            "id", "created_at_mmt", "display_name", "source",
            "type", "amount_mmk", "balance_after", "description",
        ]
        with csv_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(headers)
            for r in rows:
                writer.writerow([
                    r["id"], format_mmt_ts(r["created_at"]), r["display_name"],
                    r["source"], r["type"], r["amount_mmk"], r["balance_after"],
                    r["description"],
                ])
        return csv_path

    async def export_renewals_csv(self, csv_path: Path) -> Path:
        """Export key creation/renewal audit logs to CSV with MMT (UTC+6:30) timestamps."""
        csv_path.parent.mkdir(parents=True, exist_ok=True)
        async with self.connect() as conn:
            cursor = await conn.execute(
                """
                SELECT r.id, r.created_at, u.display_name, u.source,
                       s.key_label, r.action, r.plan_name, r.payment_mode,
                       r.amount_mmk, r.duration_days, r.data_gb,
                       r.old_expires_at, r.new_expires_at, r.performed_by
                FROM renewal_logs r
                JOIN users u ON u.id = r.user_id
                LEFT JOIN subscriptions s ON s.id = r.subscription_id
                ORDER BY r.id DESC
                """
            )
            rows = await cursor.fetchall()

        headers = [
            "id", "created_at_mmt", "display_name", "source", "key_label",
            "action", "plan_name", "payment_mode", "amount_mmk",
            "duration_days", "data_gb", "old_expires_at_mmt",
            "new_expires_at_mmt", "performed_by",
        ]
        with csv_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(headers)
            for r in rows:
                writer.writerow([
                    r["id"], format_mmt_ts(r["created_at"]), r["display_name"],
                    r["source"], r["key_label"], r["action"], r["plan_name"],
                    r["payment_mode"], r["amount_mmk"], r["duration_days"],
                    r["data_gb"], format_mmt_ts(r["old_expires_at"]),
                    format_mmt_ts(r["new_expires_at"]), r["performed_by"],
                ])
        return csv_path

