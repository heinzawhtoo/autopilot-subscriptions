from __future__ import annotations

import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

from config import CF_SYNC_ENABLED, DYNAMIC_KEY_BASE_URL
from database.db import Database, parse_utc
from services.cloudflare_sync import CloudflareSyncService
from services.outline_api import OutlineAPIError, OutlineClient

logger = logging.getLogger(__name__)
MMT_TZ = timezone(timedelta(hours=6, minutes=30))


def format_mmt(iso_utc: str) -> str:
    """Format stored UTC ISO string into readable Myanmar Time (UTC+6:30)."""
    dt = parse_utc(iso_utc).astimezone(MMT_TZ)
    return dt.strftime("%Y-%m-%d %H:%M MMT")


class ProvisioningService:
    """Coordinates Outline VPN operations, multi-key SQLite records, and Cloudflare sync."""

    def __init__(
        self,
        db: Database,
        outline: OutlineClient,
        cf_sync: CloudflareSyncService,
    ) -> None:
        self.db = db
        self.outline = outline
        self.cf_sync = cf_sync

    def build_dynamic_url(
        self, slug: str | None, key_label: str | None = None
    ) -> str | None:
        if not slug:
            return None
        base = f"{DYNAMIC_KEY_BASE_URL}/{slug}.json"
        if key_label:
            return f"{base}#{quote(key_label)}"
        return base

    def get_delivery_link(self, sub: dict[str, Any]) -> str:
        """Return ssconf:// dynamic link when CF sync is enabled, else raw ss:// link."""
        if CF_SYNC_ENABLED and sub.get("dynamic_slug"):
            dyn = self.build_dynamic_url(sub["dynamic_slug"], sub.get("key_label"))
            if dyn:
                return dyn
        return sub["access_url"]

    async def _trigger_cf_sync(self) -> tuple[bool, str]:
        ok, msg = await self.cf_sync.sync_all()
        if not ok:
            logger.warning("Cloudflare sync warning: %s", msg)
        return ok, msg

    async def get_period_usage_stats(self, sub: dict[str, Any]) -> tuple[float, float]:
        """Return (used_gb_in_period, remaining_gb) accounting for renewal baseline."""
        total_bytes = await self.outline.get_key_usage_bytes(str(sub["outline_key_id"]))
        baseline = int(sub.get("usage_baseline_bytes") or 0)
        period_bytes = max(0, total_bytes - baseline)
        used_gb = round(period_bytes / (1024 ** 3), 2)
        limit_gb = float(sub["data_limit_gb"])
        remaining_gb = round(max(0.0, limit_gb - used_gb), 2)
        return used_gb, remaining_gb

    async def create_new_subscription(
        self,
        user_id: int,
        plan: dict[str, Any],
        key_label: str,
        payment_mode: str = "offline",
        performed_by: str = "admin",
    ) -> dict[str, Any]:
        """Always create a brand-new Outline key (multi-key support for self or friends)."""
        user = await self.db.get_user_by_id(user_id)
        if not user:
            raise ValueError(f"User ID {user_id} not found")

        price = int(plan["price_mmk"])
        data_gb = float(plan["data_gb"])
        duration_days = int(plan["duration_days"])
        plan_name = plan["name"]
        clean_label = (key_label or user["display_name"]).strip()[:40]

        if payment_mode == "wallet":
            await self.db.adjust_balance(
                user_id=user_id,
                amount_mmk=-price,
                tx_type="purchase",
                description=f"New Key [{clean_label}]: {plan_name}",
            )
        elif payment_mode == "offline":
            await self.db.record_transaction(
                user_id=user_id,
                tx_type="offline_sale",
                amount_mmk=price,
                description=f"Offline New Key [{clean_label}]: {plan_name}",
            )

        now = datetime.now(timezone.utc)
        expires_at = (now + timedelta(days=duration_days)).strftime("%Y-%m-%dT%H:%M:%SZ")

        try:
            outline_name = f"{clean_label} (U#{user['id']})"
            created_key = await self.outline.create_key(
                name=outline_name, data_limit_gb=data_gb
            )
            slug = f"u{user['id']}_{secrets.token_hex(4)}"

            sub = await self.db.create_subscription(
                user_id=user_id,
                plan_id=plan["id"],
                key_label=clean_label,
                outline_key_id=str(created_key["id"]),
                access_url=created_key["accessUrl"],
                dynamic_slug=slug,
                data_limit_gb=data_gb,
                expires_at=expires_at,
                usage_baseline_bytes=0,
            )
            await self.db.record_renewal_log(
                user_id=user_id,
                subscription_id=sub["id"],
                plan_id=plan["id"],
                plan_name=plan_name,
                action="new",
                payment_mode=payment_mode,
                amount_mmk=price,
                duration_days=duration_days,
                data_gb=data_gb,
                old_expires_at=None,
                new_expires_at=expires_at,
                performed_by=performed_by,
            )
        except Exception:
            if payment_mode == "wallet":
                await self.db.adjust_balance(
                    user_id=user_id,
                    amount_mmk=price,
                    tx_type="admin_adjust",
                    description=f"Auto-refund failed new key [{clean_label}]",
                )
            raise

        cf_ok, cf_msg = await self._trigger_cf_sync()
        sub["action"] = "created"
        sub["cf_synced"] = cf_ok
        sub["cf_msg"] = cf_msg
        return sub

    async def renew_subscription(
        self,
        sub_id: int,
        plan: dict[str, Any],
        payment_mode: str = "offline",
        performed_by: str = "admin",
    ) -> dict[str, Any]:
        """Extend and re-enable a specific existing subscription key."""
        sub = await self.db.get_subscription_by_id(sub_id)
        if not sub:
            raise ValueError(f"Subscription #{sub_id} not found")

        user_id = sub["user_id"]
        user = await self.db.get_user_by_id(user_id)
        if not user:
            raise ValueError(f"User #{user_id} not found")

        price = int(plan["price_mmk"])
        data_gb = float(plan["data_gb"])
        duration_days = int(plan["duration_days"])
        plan_name = plan["name"]
        plan_bytes = int(data_gb * (1024 ** 3))
        key_label = sub.get("key_label") or user["display_name"]

        if payment_mode == "wallet":
            await self.db.adjust_balance(
                user_id=user_id,
                amount_mmk=-price,
                tx_type="renew",
                description=f"Renew [{key_label}]: {plan_name}",
            )
        elif payment_mode == "offline":
            await self.db.record_transaction(
                user_id=user_id,
                tx_type="offline_sale",
                amount_mmk=price,
                description=f"Offline Renew [{key_label}]: {plan_name}",
            )

        now = datetime.now(timezone.utc)
        old_exp = sub["expires_at"]
        current_exp_dt = parse_utc(old_exp)
        base_time = (
            current_exp_dt
            if (sub["status"] == "active" and current_exp_dt > now)
            else now
        )
        new_exp = (base_time + timedelta(days=duration_days)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        key_id = str(sub["outline_key_id"])

        try:
            try:
                used_bytes = await self.outline.get_key_usage_bytes(key_id)
                await self.outline.set_data_limit_bytes(
                    key_id, used_bytes + plan_bytes
                )
                await self.db.update_subscription(
                    sub["id"],
                    plan_id=plan["id"],
                    expires_at=new_exp,
                    data_limit_gb=data_gb,
                    usage_baseline_bytes=used_bytes,
                    status="active",
                    reminded_3d=0,
                )
            except OutlineAPIError as exc:
                if "(404)" not in str(exc):
                    raise
                # Recreate Outline key seamlessly while keeping the same dynamic_slug
                created_key = await self.outline.create_key(
                    name=f"{key_label} (U#{user_id})", data_limit_gb=data_gb
                )
                await self.db.update_subscription(
                    sub["id"],
                    plan_id=plan["id"],
                    outline_key_id=str(created_key["id"]),
                    access_url=created_key["accessUrl"],
                    expires_at=new_exp,
                    data_limit_gb=data_gb,
                    usage_baseline_bytes=0,
                    status="active",
                    reminded_3d=0,
                )

            await self.db.record_renewal_log(
                user_id=user_id,
                subscription_id=sub["id"],
                plan_id=plan["id"],
                plan_name=plan_name,
                action="renew",
                payment_mode=payment_mode,
                amount_mmk=price,
                duration_days=duration_days,
                data_gb=data_gb,
                old_expires_at=old_exp,
                new_expires_at=new_exp,
                performed_by=performed_by,
            )
        except Exception:
            if payment_mode == "wallet":
                await self.db.adjust_balance(
                    user_id=user_id,
                    amount_mmk=price,
                    tx_type="admin_adjust",
                    description=f"Auto-refund failed renew [{key_label}]",
                )
            raise

        cf_ok, cf_msg = await self._trigger_cf_sync()
        updated = await self.db.get_subscription_by_id(sub["id"])
        updated["action"] = "renewed"
        updated["cf_synced"] = cf_ok
        updated["cf_msg"] = cf_msg
        return updated

    async def provision_free_trial(self, user_id: int, key_label: str) -> dict[str, Any]:
        """Issue a one-time free trial key and sync to Cloudflare Pages."""
        user = await self.db.get_user_by_id(user_id)
        if not user:
            raise ValueError("User not found")
        if user.get("trial_used"):
            raise ValueError("Free trial already claimed")

        existing = await self.db.get_user_subscriptions(user_id, include_suspended=True)
        if existing:
            raise ValueError("Account already has a subscription")

        trial_days = int(await self.db.get_setting("trial_days", "1"))
        trial_gb = float(await self.db.get_setting("trial_gb", "2"))
        clean_label = (key_label or user["display_name"]).strip()[:40]

        now = datetime.now(timezone.utc)
        expires_at = (now + timedelta(days=trial_days)).strftime("%Y-%m-%dT%H:%M:%SZ")

        created_key = await self.outline.create_key(
            name=f"{clean_label} (U#{user['id']})", data_limit_gb=trial_gb
        )
        slug = f"u{user['id']}_{secrets.token_hex(4)}"

        sub = await self.db.create_subscription(
            user_id=user_id,
            plan_id=None,
            key_label=clean_label,
            outline_key_id=str(created_key["id"]),
            access_url=created_key["accessUrl"],
            dynamic_slug=slug,
            data_limit_gb=trial_gb,
            expires_at=expires_at,
            usage_baseline_bytes=0,
        )
        await self.db.mark_trial_used(user_id)
        await self.db.record_renewal_log(
            user_id=user_id,
            subscription_id=sub["id"],
            plan_id=None,
            plan_name=f"Free Trial ({trial_days}D / {trial_gb}GB)",
            action="trial",
            payment_mode="trial",
            amount_mmk=0,
            duration_days=trial_days,
            data_gb=trial_gb,
            old_expires_at=None,
            new_expires_at=expires_at,
            performed_by="user",
        )
        await self._trigger_cf_sync()
        return sub

    async def create_vip_free_subscription(
        self,
        user_id: int,
        data_gb: float,
        duration_days: int,
        key_label: str,
        performed_by: str = "admin",
    ) -> dict[str, Any]:
        """Issue a complimentary 0 MMK VPN key for VIPs without touching transactions."""
        user = await self.db.get_user_by_id(user_id)
        if not user:
            raise ValueError(f"User ID {user_id} not found")

        clean_label = (key_label or user["display_name"]).strip()[:40]
        now = datetime.now(timezone.utc)
        expires_at = (now + timedelta(days=duration_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        plan_name = f"VIP Free ({data_gb:.0f}GB / {duration_days}D)"

        outline_name = f"{clean_label} (U#{user['id']})"
        created_key = await self.outline.create_key(name=outline_name, data_limit_gb=data_gb)
        slug = f"u{user['id']}_{secrets.token_hex(4)}"

        sub = await self.db.create_subscription(
            user_id=user_id,
            plan_id=None,
            key_label=clean_label,
            outline_key_id=str(created_key["id"]),
            access_url=created_key["accessUrl"],
            dynamic_slug=slug,
            data_limit_gb=data_gb,
            expires_at=expires_at,
            usage_baseline_bytes=0,
        )
        # Record in renewal_logs for auditability; do NOT insert into transactions
        await self.db.record_renewal_log(
            user_id=user_id,
            subscription_id=sub["id"],
            plan_id=None,
            plan_name=plan_name,
            action="vip_free",
            payment_mode="vip_free",
            amount_mmk=0,
            duration_days=duration_days,
            data_gb=data_gb,
            old_expires_at=None,
            new_expires_at=expires_at,
            performed_by=str(performed_by),
        )

        cf_ok, cf_msg = await self._trigger_cf_sync()
        sub["action"] = "created"
        sub["cf_synced"] = cf_ok
        sub["cf_msg"] = cf_msg
        return sub

    async def renew_vip_free_subscription(
        self,
        sub_id: int,
        data_gb: float,
        duration_days: int,
        performed_by: str = "admin",
    ) -> dict[str, Any]:
        """Extend/re-enable an existing subscription at 0 MMK for VIPs without touching transactions."""
        sub = await self.db.get_subscription_by_id(sub_id)
        if not sub:
            raise ValueError(f"Subscription #{sub_id} not found")

        user_id = sub["user_id"]
        user = await self.db.get_user_by_id(user_id)
        if not user:
            raise ValueError(f"User #{user_id} not found")

        plan_bytes = int(data_gb * (1024 ** 3))
        key_label = sub.get("key_label") or user["display_name"]
        plan_name = f"VIP Free ({data_gb:.0f}GB / {duration_days}D)"
        old_exp = sub["expires_at"]

        now = datetime.now(timezone.utc)
        current_exp_dt = parse_utc(old_exp)
        base_time = (
            current_exp_dt
            if (sub["status"] == "active" and current_exp_dt > now)
            else now
        )
        new_exp = (base_time + timedelta(days=duration_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        key_id = str(sub["outline_key_id"])

        try:
            used_bytes = await self.outline.get_key_usage_bytes(key_id)
            await self.outline.set_data_limit_bytes(key_id, used_bytes + plan_bytes)
            await self.db.update_subscription(
                sub["id"],
                plan_id=None,
                expires_at=new_exp,
                data_limit_gb=data_gb,
                usage_baseline_bytes=used_bytes,
                status="active",
                reminded_3d=0,
            )
        except OutlineAPIError as exc:
            if "(404)" not in str(exc):
                raise
            # Recreate missing Outline key while keeping dynamic_slug intact
            created_key = await self.outline.create_key(
                name=f"{key_label} (U#{user_id})", data_limit_gb=data_gb
            )
            await self.db.update_subscription(
                sub["id"],
                plan_id=None,
                outline_key_id=str(created_key["id"]),
                access_url=created_key["accessUrl"],
                expires_at=new_exp,
                data_limit_gb=data_gb,
                usage_baseline_bytes=0,
                status="active",
                reminded_3d=0,
            )

        # Audit in renewal_logs only; do NOT touch transactions
        await self.db.record_renewal_log(
            user_id=user_id,
            subscription_id=sub["id"],
            plan_id=None,
            plan_name=plan_name,
            action="vip_free",
            payment_mode="vip_free",
            amount_mmk=0,
            duration_days=duration_days,
            data_gb=data_gb,
            old_expires_at=old_exp,
            new_expires_at=new_exp,
            performed_by=str(performed_by),
        )

        cf_ok, cf_msg = await self._trigger_cf_sync()
        updated = await self.db.get_subscription_by_id(sub["id"])
        updated["action"] = "renewed"
        updated["cf_synced"] = cf_ok
        updated["cf_msg"] = cf_msg
        return updated

    async def disable_expired_subscription(
        self, sub: dict[str, Any], sync_cf: bool = True
    ) -> None:
        """Disable key via 0-byte limit without deleting it, and mark expired."""
        try:
            await self.outline.disable_key(str(sub["outline_key_id"]))
        except OutlineAPIError as exc:
            if "(404)" not in str(exc):
                raise
        await self.db.update_subscription(sub["id"], status="expired")
        if sync_cf:
            await self._trigger_cf_sync()

    async def suspend_subscription(self, sub: dict[str, Any]) -> None:
        """Temporarily suspend a key via 0-byte limit without deleting it, and sync Cloudflare."""
        try:
            await self.outline.disable_key(str(sub["outline_key_id"]))
        except OutlineAPIError as exc:
            if "(404)" not in str(exc):
                raise
        await self.db.update_subscription(sub["id"], status="suspended")
        await self._trigger_cf_sync()

    async def resume_subscription(self, sub: dict[str, Any]) -> None:
        """Re-enable a suspended key if not expired, restoring its Outline data limit."""
        now = datetime.now(timezone.utc)
        if parse_utc(sub["expires_at"]) <= now:
            raise ValueError("Key သက်တမ်းကုန်နေပါပြီ — 'သက်တမ်းတိုး (Renew)' မှ ပြန်ဖွင့်ပေးပါ။")

        user_id = sub["user_id"]
        user = await self.db.get_user_by_id(user_id)
        key_label = sub.get("key_label") or (user["display_name"] if user else f"Key #{sub['id']}")
        data_gb = float(sub["data_limit_gb"])
        baseline = int(sub.get("usage_baseline_bytes") or 0)
        limit_bytes = baseline + int(data_gb * (1024 ** 3))
        key_id = str(sub["outline_key_id"])

        try:
            await self.outline.set_data_limit_bytes(key_id, limit_bytes)
        except OutlineAPIError as exc:
            if "(404)" not in str(exc):
                raise
            created_key = await self.outline.create_key(
                name=f"{key_label} (U#{user_id})", data_limit_gb=data_gb
            )
            await self.db.update_subscription(
                sub["id"],
                outline_key_id=str(created_key["id"]),
                access_url=created_key["accessUrl"],
                usage_baseline_bytes=0,
            )

        await self.db.update_subscription(sub["id"], status="active")
        await self._trigger_cf_sync()

    async def revoke_subscription(
        self,
        sub: dict[str, Any],
        new_status: str = "suspended",
        delete_record: bool = False,
    ) -> None:
        """Hard-delete Outline key from server, update/delete DB row, and sync Cloudflare JSON."""
        try:
            await self.outline.delete_key(str(sub["outline_key_id"]))
        except OutlineAPIError as exc:
            if "(404)" not in str(exc):
                raise
        if delete_record:
            await self.db.delete_subscription(sub["id"])
        else:
            await self.db.update_subscription(sub["id"], status=new_status)
        await self._trigger_cf_sync()

    async def delete_offline_user(self, user_id: int) -> None:
        """Delete all Outline keys for an offline user, remove DB user, and sync Cloudflare."""
        subs = await self.db.get_user_subscriptions(user_id, include_suspended=True)
        had_slug = False
        for sub in subs:
            if sub.get("dynamic_slug"):
                had_slug = True
            try:
                await self.outline.delete_key(str(sub["outline_key_id"]))
            except OutlineAPIError as exc:
                if "(404)" not in str(exc):
                    raise
        await self.db.delete_offline_user(user_id)
        if had_slug:
            await self._trigger_cf_sync()

