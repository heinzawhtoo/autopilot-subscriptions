from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from config import ADMIN_IDS, BASE_DIR, DB_PATH
from database.db import Database
from services.cloudflare_sync import CloudflareSyncService
from services.provisioning import MMT_TZ, ProvisioningService, format_mmt

logger = logging.getLogger(__name__)


def _buy_plan_kb() -> InlineKeyboardMarkup:
    """Inline keyboard shortcut to the user plan-purchase flow."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🛒 Plan ဝယ်ယူရန်", callback_data="usr:plans")]
        ]
    )


class BotScheduler:
    """Background cron jobs for auto-expiry (0-byte disable), reminders, and backups."""

    def __init__(
        self,
        bot: Bot,
        db: Database,
        prov: ProvisioningService,
        cf_sync: CloudflareSyncService,
    ) -> None:
        self.bot = bot
        self.db = db
        self.prov = prov
        self.cf_sync = cf_sync
        self.scheduler = AsyncIOScheduler(timezone=MMT_TZ)

    def start(self) -> None:
        self.scheduler.add_job(
            self.enforce_expirations,
            trigger="interval",
            minutes=15,
            id="enforce_expirations",
            replace_existing=True,
        )
        self.scheduler.add_job(
            self.send_expiry_reminders,
            trigger="cron",
            hour=9,
            minute=0,
            id="expiry_reminders",
            replace_existing=True,
        )
        self.scheduler.add_job(
            self.daily_backup,
            trigger="cron",
            hour=0,
            minute=0,
            id="daily_backup",
            replace_existing=True,
        )
        self.scheduler.start()
        logger.info("Background scheduler started (MMT timezone).")

    def shutdown(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)

    async def _notify_expired(self, sub: dict) -> None:
        """Send an expiry DM to the subscription owner if they are a Telegram user.

        Sends a trial-specific message when the subscription's most recent
        renewal_logs.action is 'trial'; otherwise sends a generic paid-key expiry
        reminder.  All Telegram errors are caught and logged so they never
        interrupt the expiration loop.
        """
        telegram_id = sub.get("telegram_id")
        source = sub.get("source", "")
        # Only notify reachable Telegram users
        if not telegram_id or source != "telegram":
            return

        label = sub.get("key_label") or f"Key #{sub['id']}"

        # Determine whether this was a trial subscription via renewal_logs
        try:
            last_action = await self.db.get_latest_renewal_action(sub["id"])
        except Exception as exc:
            logger.warning(
                "Could not fetch renewal action for sub #%s: %s", sub["id"], exc
            )
            last_action = None

        is_trial = last_action == "trial"

        if is_trial:
            text = (
                "⏳ <b>သင်၏ Free Trial သက်တမ်းကုန်ဆုံးသွားပါပြီ။</b>\n\n"
                "လက်ရှိ ထည့်သွင်းထားသော VPN Link အဟောင်းအတိုင်း ပြန်လည်အသုံးပြုလိုပါက "
                "Plan အသစ် ဝယ်ယူနိုင်ပါပြီ "
                "(Link အသစ် ထပ်ထည့်စရာ မလိုပါ)။"
            )
        else:
            text = (
                f"⏳ <b>VPN Key ({label}) သက်တမ်း ကုန်ဆုံးသွားပါပြီ။</b>\n\n"
                "သင့် Key ကို ခေတ္တပိတ်ထားပါသည်။ ပြန်လည်အသုံးပြုရန် "
                "<b>🛒 Plan ဝယ်ယူရန်</b> ➔ <b>🔄 လက်ရှိ Key သက်တမ်းတိုးမည်</b> "
                "မှ သက်တမ်းတိုးလိုက်သည်နှင့် ရှိပြီးသား Link ဖြင့် ချက်ချင်း ပြန်လည်ချိတ်ဆက်နိုင်ပါသည်။"
            )

        try:
            await self.bot.send_message(
                chat_id=telegram_id,
                text=text,
                parse_mode="HTML",
                reply_markup=_buy_plan_kb(),
            )
            logger.info(
                "Sent expiry notification (trial=%s) to telegram_id=%s for sub #%s",
                is_trial,
                telegram_id,
                sub["id"],
            )
        except TelegramForbiddenError:
            logger.warning(
                "Bot is blocked by telegram_id=%s (sub #%s); skipping expiry DM.",
                telegram_id,
                sub["id"],
            )
        except TelegramBadRequest as exc:
            logger.warning(
                "TelegramBadRequest sending expiry DM to telegram_id=%s (sub #%s): %s",
                telegram_id,
                sub["id"],
                exc,
            )
        except Exception as exc:
            logger.warning(
                "Unexpected error sending expiry DM to telegram_id=%s (sub #%s): %s",
                telegram_id,
                sub["id"],
                exc,
            )

    async def enforce_expirations(self) -> None:
        """Disable expired keys via 0-byte limit and perform one batched Cloudflare deploy."""
        expired_subs = await self.db.get_expired_active_subscriptions()
        if not expired_subs:
            return

        logger.info("Found %d expired active subscriptions.", len(expired_subs))
        disabled_any = False

        for sub in expired_subs:
            try:
                await self.prov.disable_expired_subscription(sub, sync_cf=False)
                disabled_any = True
                logger.info(
                    "Disabled expired key_id=%s (sub #%s) for user_id=%s",
                    sub["outline_key_id"],
                    sub["id"],
                    sub["user_id"],
                )
            except Exception as exc:
                logger.error(
                    "Failed to disable key_id=%s: %s", sub["outline_key_id"], exc
                )
                continue

            # Send DM after disabling; errors here must never abort the loop
            await self._notify_expired(sub)

        if disabled_any:
            await self.cf_sync.sync_all()

    async def send_expiry_reminders(self) -> None:
        expiring_subs = await self.db.get_expiring_soon_subscriptions(days=3)
        for sub in expiring_subs:
            await self.db.update_subscription(sub["id"], reminded_3d=1)
            if sub.get("telegram_id"):
                label = sub.get("key_label") or f"Key #{sub['id']}"
                try:
                    await self.bot.send_message(
                        chat_id=sub["telegram_id"],
                        text=(
                            f"🔔 <b>VPN Key ({label}) သက်တမ်းကုန်ခါနီး သတိပေးချက်</b>\n\n"
                            f"📅 သက်တမ်းကုန်ရက်: <b>{format_mmt(sub['expires_at'])}</b>\n"
                            f"💳 လက်ရှိ Wallet: <b>{sub['balance']:,} MMK</b>\n\n"
                            "အဆက်မပြတ် အသုံးပြုနိုင်ရန် ကြိုတင်သက်တမ်းတိုးထားနိုင်ပါသည်။"
                        ),
                    )
                except Exception:
                    pass

    async def daily_backup(self) -> None:
        ts = datetime.now(timezone.utc).strftime("%Y%m%d")
        backup_dir = BASE_DIR / "backups"
        cust_csv = await self.db.export_customers_csv(backup_dir / f"customers_{ts}.csv")
        tx_csv = await self.db.export_transactions_csv(backup_dir / f"transactions_{ts}.csv")
        ren_csv = await self.db.export_renewals_csv(backup_dir / f"renewals_{ts}.csv")
        db_file = Path(DB_PATH)

        for admin_id in ADMIN_IDS:
            try:
                if db_file.exists():
                    await self.bot.send_document(
                        chat_id=admin_id,
                        document=FSInputFile(db_file, filename=f"auto_vpn_bot_{ts}.db"),
                        caption=f"🤖 Auto Daily Backup ({ts})",
                    )
                await self.bot.send_document(
                    chat_id=admin_id,
                    document=FSInputFile(cust_csv, filename=cust_csv.name),
                )
                await self.bot.send_document(
                    chat_id=admin_id,
                    document=FSInputFile(tx_csv, filename=tx_csv.name),
                )
                await self.bot.send_document(
                    chat_id=admin_id,
                    document=FSInputFile(ren_csv, filename=ren_csv.name),
                )
            except Exception as exc:
                logger.error("Auto backup send failed for admin %s: %s", admin_id, exc)

