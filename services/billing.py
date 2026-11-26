"""Shared billing and top-up approval service used by both Telegram bot and Web Dashboard."""

from __future__ import annotations

from typing import Any

from database.db import Database
from services.telegram_notify import TelegramNotifier


class BillingService:
    """Coordinates atomic top-up approvals/rejections, audit logs, and user notifications."""

    def __init__(
        self,
        db: Database,
        notifier: TelegramNotifier | None = None,
    ) -> None:
        self.db = db
        self.notifier = notifier or TelegramNotifier()

    async def approve_topup(
        self,
        topup_id: int,
        *,
        approved_amount: int | None = None,
        admin_note: str = "",
        actor: str = "admin",
        source: str = "web",
    ) -> dict[str, Any] | None:
        """Approve a pending top-up, record an audit entry, and notify the Telegram user."""
        result = await self.db.approve_topup(
            topup_id,
            approved_amount=approved_amount,
            admin_note=admin_note,
        )
        if not result:
            return None

        adjusted = approved_amount is not None
        detail_msg = (
            f"Approved +{result['amount_mmk']:,} MMK for {result['display_name']} "
            f"(new balance: {result['balance']:,} MMK)"
        )
        if admin_note:
            detail_msg = f"{detail_msg} | {admin_note}"

        await self.db.record_audit_log(
            actor=actor,
            source=source,
            action="topup_approve_adjusted" if adjusted else "topup_approve",
            target_type="topup",
            target_id=topup_id,
            details=detail_msg,
        )

        notified = False
        if result.get("telegram_id"):
            if adjusted:
                text = (
                    "✅ <b>ငွေဖြည့်သွင်းမှု အောင်မြင်ပါပြီ!</b>\n"
                    f"💰 Admin အတည်ပြုပမာဏ: <b>{result['amount_mmk']:,} MMK</b>\n"
                    f"💳 လက်ရှိ Wallet လက်ကျန်: <b>{result['balance']:,} MMK</b>"
                )
            else:
                text = (
                    "✅ <b>ငွေဖြည့်သွင်းမှု အောင်မြင်ပါပြီ!</b>\n"
                    f"💰 ဖြည့်သွင်းငွေ: <b>{result['amount_mmk']:,} MMK</b>\n"
                    f"💳 လက်ရှိ Wallet လက်ကျန်: <b>{result['balance']:,} MMK</b>\n\n"
                    "ယခုပဲ VPN Plan များကို ဝယ်ယူ/သက်တမ်းတိုးနိုင်ပါပြီ။"
                )
            notified = await self.notifier.send_message(result["telegram_id"], text)

        result["notified"] = notified
        return result

    async def reject_topup(
        self,
        topup_id: int,
        *,
        admin_note: str = "Rejected by admin",
        actor: str = "admin",
        source: str = "web",
    ) -> dict[str, Any] | None:
        """Reject a pending top-up, record an audit entry, and notify the Telegram user."""
        clean_note = admin_note.strip() or "Rejected by admin"
        result = await self.db.reject_topup(topup_id, admin_note=clean_note)
        if not result:
            return None

        await self.db.record_audit_log(
            actor=actor,
            source=source,
            action="topup_reject",
            target_type="topup",
            target_id=topup_id,
            details=(
                f"Rejected {result['amount_mmk']:,} MMK request for "
                f"{result['display_name']} | {clean_note}"
            ),
        )

        notified = False
        if result.get("telegram_id"):
            text = (
                f"❌ <b>ငွေဖြည့်တောင်းဆိုမှု (#{topup_id}) ကို ပယ်ဖျက်လိုက်ပါသည်။</b>\n"
                "ငွေလွှဲပြေစာ မှားယွင်းနေပါက သို့မဟုတ် မေးမြန်းလိုပါက Admin သို့ ဆက်သွယ်ပေးပါ။"
            )
            notified = await self.notifier.send_message(result["telegram_id"], text)

        result["notified"] = notified
        return result
