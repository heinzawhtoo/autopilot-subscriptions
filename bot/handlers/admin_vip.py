"""Admin VIP / Complimentary Free Key handlers (0 MMK, never touches transactions).

Entry points:
  - adm:uaddkey:vip:<user_id>  — new VIP key for an existing user (via user_detail_kb)
  - adm:offline_vip            — new VIP key for a fresh offline customer (via offline flow)
  - adm:krenew_vip:<sub_id>   — VIP renew for an existing subscription (via key_detail_kb)

FSM states used:
  VipFreeNewKeyState.waiting_data_gb      → admin types data GB
  VipFreeNewKeyState.waiting_duration_days → admin types days
  VipFreeNewKeyState.waiting_confirm       → admin confirms or cancels

  VipFreeRenewKeyState.waiting_data_gb      → same but for renewals
  VipFreeRenewKeyState.waiting_duration_days
  VipFreeRenewKeyState.waiting_confirm
"""

from __future__ import annotations

import html
import logging

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from bot.handlers.admin_menu import safe_edit_or_send
from bot.keyboards.admin_kb import (
    admin_key_detail_kb,
    back_to_admin_kb,
    cancel_admin_kb,
    user_detail_kb,
    with_copy_button,
)
from bot.states.admin_states import VipFreeNewKeyState, VipFreeRenewKeyState
from database.db import Database
from services.provisioning import ProvisioningService, format_mmt

logger = logging.getLogger(__name__)
router = Router(name="admin_vip")


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _vip_confirm_kb(action: str) -> InlineKeyboardMarkup:
    """Confirm / Cancel keyboard for the VIP grant summary screen."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ အတည်ပြုမည်", callback_data=f"adm:vip_ok:{action}"),
                InlineKeyboardButton(text="❌ မလုပ်တော့ပါ", callback_data="adm:cancel"),
            ]
        ]
    )


def _parse_positive_float(text: str) -> float | None:
    """Return a positive float or None on bad input."""
    try:
        value = float(text.strip().replace(",", ""))
        return value if value > 0 else None
    except (ValueError, AttributeError):
        return None


def _parse_positive_int(text: str) -> int | None:
    """Return a positive integer or None on bad input."""
    try:
        value = int(text.strip().replace(",", ""))
        return value if value > 0 else None
    except (ValueError, AttributeError):
        return None


def _format_exc(exc: Exception) -> str:
    """Return a non-empty exception summary including exception class name."""
    msg = str(exc).strip()
    return f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__


# ===========================================================================
# Flow 1 — NEW VIP KEY for an existing Telegram/Offline user
# ===========================================================================

@router.callback_query(F.data.startswith("adm:uaddkey:vip:"))
async def cb_vip_new_key_start(callback: CallbackQuery, state: FSMContext) -> None:
    """Begin VIP new-key flow: triggered from user_detail_kb 'VIP / Free' button."""
    user_id = int(callback.data.split(":")[3])
    await state.clear()
    await state.update_data(vip_context="new", vip_user_id=user_id)
    await state.set_state(VipFreeNewKeyState.waiting_data_gb)
    await safe_edit_or_send(
        callback,
        f"🎁 <b>User #{user_id} — VIP / Free Key ထုတ်ခြင်း (0 MMK)</b>\n\n"
        "ထုတ်ပေးမည့် <b>Data Limit (GB)</b> ကို ရိုက်ထည့်ပါ -\n"
        "<i>(ဥပမာ - 100, 200, 300)</i>",
        reply_markup=cancel_admin_kb(),
    )
    await callback.answer()


# ---------------------------------------------------------------------------
# Flow 2 — NEW VIP KEY for a fresh Offline customer (from admin_offline flow)
# ---------------------------------------------------------------------------

@router.callback_query(F.data == "adm:offline_vip")
async def cb_vip_offline_start(callback: CallbackQuery, state: FSMContext) -> None:
    """VIP free key for a brand-new offline customer whose name was collected already."""
    data = await state.get_data()
    offline_name = data.get("offline_name", "")
    if not offline_name:
        await callback.answer("Customer နာမည် မတွေ့ပါ — ပြန်စပါ။", show_alert=True)
        await state.clear()
        return

    # Keep offline_name in FSM data; mark context so confirm step creates offline user
    await state.update_data(vip_context="offline")
    await state.set_state(VipFreeNewKeyState.waiting_data_gb)
    await safe_edit_or_send(
        callback,
        f"🎁 <b>Offline Customer '{html.escape(offline_name)}' — VIP / Free Key (0 MMK)</b>\n\n"
        "ထုတ်ပေးမည့် <b>Data Limit (GB)</b> ကို ရိုက်ထည့်ပါ -\n"
        "<i>(ဥပမာ - 100, 200, 300)</i>",
        reply_markup=cancel_admin_kb(),
    )
    await callback.answer()


# ---------------------------------------------------------------------------
# Shared state steps — waiting_data_gb → waiting_duration_days → waiting_confirm
# (handles both VipFreeNewKeyState and VipFreeRenewKeyState)
# ---------------------------------------------------------------------------

@router.message(VipFreeNewKeyState.waiting_data_gb)
@router.message(VipFreeRenewKeyState.waiting_data_gb)
async def msg_vip_data_gb(message: Message, state: FSMContext) -> None:
    """Validate and store data limit; advance to duration step."""
    gb = _parse_positive_float(message.text or "")
    if gb is None:
        await message.answer(
            "⚠️ ကိန်းဂဏန်း အပြည့်အဝ ရိုက်ထည့်ပေးပါ (ဥပမာ: 30, 50.5)။",
            reply_markup=cancel_admin_kb(),
        )
        return

    await state.update_data(vip_data_gb=gb)
    current_state = await state.get_state()
    if current_state == VipFreeNewKeyState.waiting_data_gb:
        await state.set_state(VipFreeNewKeyState.waiting_duration_days)
    else:
        await state.set_state(VipFreeRenewKeyState.waiting_duration_days)

    await message.answer(
        f"✅ Data Limit: <b>{gb:.1f} GB</b>\n\n"
        "ထုတ်ပေးမည့် <b>Duration (Days)</b> ကို ရိုက်ထည့်ပါ -\n"
        "<i>(ဥပမာ: 30, 90, 365)</i>",
        reply_markup=cancel_admin_kb(),
    )


@router.message(VipFreeNewKeyState.waiting_duration_days)
@router.message(VipFreeRenewKeyState.waiting_duration_days)
async def msg_vip_duration(message: Message, state: FSMContext, db: Database) -> None:
    """Validate duration; build and show confirmation summary."""
    days = _parse_positive_int(message.text or "")
    if days is None:
        await message.answer(
            "⚠️ ရက်အရေအတွက် ကိန်းဂဏန်း (အပြည့်) ရိုက်ထည့်ပေးပါ (ဥပမာ: 30, 90)။",
            reply_markup=cancel_admin_kb(),
        )
        return

    data = await state.get_data()
    gb = float(data["vip_data_gb"])
    current_state = await state.get_state()
    is_renew = current_state == VipFreeRenewKeyState.waiting_duration_days

    await state.update_data(vip_duration_days=days)
    if is_renew:
        await state.set_state(VipFreeRenewKeyState.waiting_confirm)
        sub_id = int(data["vip_sub_id"])
        sub = await db.get_subscription_by_id(sub_id)
        label = sub.get("key_label", f"Key #{sub_id}") if sub else f"Key #{sub_id}"
        summary = (
            f"🎁 <b>VIP / Free Renewal အတည်ပြုရန်</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"🔑 Key: <b>{html.escape(label)}</b> (Sub #{sub_id})\n"
            f"📊 Data Limit: <b>{gb:.1f} GB</b>\n"
            f"📅 Duration: <b>+{days} Days</b>\n"
            "💰 ကျသင့်ငွေ: <b>0 MMK — VIP Free 🎁</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "သေချာပါသလား?"
        )
        await message.answer(summary, reply_markup=_vip_confirm_kb("renew"))
    else:
        await state.set_state(VipFreeNewKeyState.waiting_confirm)
        context = data.get("vip_context", "new")
        if context == "offline":
            customer = html.escape(data.get("offline_name", "???"))
            customer_line = f"👤 Customer (Offline): <b>{customer}</b>"
        else:
            user_id = int(data["vip_user_id"])
            user = await db.get_user_by_id(user_id)
            uname = html.escape(user["display_name"]) if user else f"User #{user_id}"
            customer_line = f"👤 Customer: <b>{uname}</b> (User #{user_id})"

        label = html.escape(data.get("vip_label") or data.get("offline_name") or "VIP Key")
        summary = (
            f"🎁 <b>VIP / Free Key ထုတ်ခြင်း အတည်ပြုရန်</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"{customer_line}\n"
            f"🏷 Key Label: <b>{label}</b>\n"
            f"📊 Data Limit: <b>{gb:.1f} GB</b>\n"
            f"📅 Duration: <b>{days} Days</b>\n"
            "💰 ကျသင့်ငွေ: <b>0 MMK — VIP Free 🎁</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "သေချာပါသလား?"
        )
        await message.answer(summary, reply_markup=_vip_confirm_kb("new"))


# ---------------------------------------------------------------------------
# Confirm — New VIP Key
# ---------------------------------------------------------------------------

@router.callback_query(VipFreeNewKeyState.waiting_confirm, F.data == "adm:vip_ok:new")
async def cb_vip_new_confirm(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    prov: ProvisioningService,
    bot: Bot,
) -> None:
    """Execute VIP new key creation after admin confirmation."""
    data = await state.get_data()
    gb = float(data["vip_data_gb"])
    days = int(data["vip_duration_days"])
    context = data.get("vip_context", "new")
    admin_id = callback.from_user.id
    await state.clear()

    await callback.answer("VIP Key ထုတ်ပြီး Sync လုပ်နေပါသည်...")

    created_offline_user_id: int | None = None
    try:
        if context == "offline":
            # Create a fresh offline user then issue the VIP key
            offline_name = data["offline_name"]
            user = await db.create_offline_user(display_name=offline_name)
            created_offline_user_id = user["id"]
            label = offline_name
        else:
            user_id = int(data["vip_user_id"])
            user = await db.get_user_by_id(user_id)
            if not user:
                await safe_edit_or_send(
                    callback, "❌ User မတွေ့ပါ။", reply_markup=back_to_admin_kb()
                )
                return
            label = data.get("vip_label") or user["display_name"]

        sub = await prov.create_vip_free_subscription(
            user_id=user["id"],
            data_gb=gb,
            duration_days=days,
            key_label=label,
            performed_by=str(admin_id),
        )
    except Exception as exc:
        logger.exception("Failed to create VIP free key (context=%s)", context)
        if created_offline_user_id is not None:
            await db.delete_offline_user_if_empty(created_offline_user_id)
        await safe_edit_or_send(
            callback,
            f"❌ VIP Key ထုတ်ရာတွင် Error ဖြစ်သွားပါသည် -\n<code>{html.escape(_format_exc(exc))}</code>",
            reply_markup=back_to_admin_kb(),
        )
        return

    delivery_link = prov.get_delivery_link(sub)

    # Notify Telegram user if reachable
    if user.get("telegram_id") and user.get("source") == "telegram":
        try:
            await bot.send_message(
                chat_id=user["telegram_id"],
                text=(
                    f"🎁 <b>Admin မှ သင့်အတွက် VIP / Free VPN Key ({html.escape(label)}) "
                    "ပေးလိုက်ပါပြီ!</b>\n"
                    f"📊 Data: <b>{gb:.1f} GB</b> | 📅 <b>{days} Days</b>\n"
                    "💰 ကျသင့်ငွေ: <b>0 MMK (VIP Free 🎁)</b>\n\n"
                    "🔑 <b>VPN Link:</b>\n"
                    f"<code>{html.escape(delivery_link)}</code>"
                ),
                reply_markup=with_copy_button(delivery_link),
            )
        except Exception as notify_exc:
            # Non-critical; log and continue
            import logging
            logging.getLogger(__name__).warning(
                "Could not notify telegram_id=%s about VIP key: %s",
                user["telegram_id"],
                notify_exc,
            )

    text = (
        "✅ <b>VIP / Free Key ထုတ်ပြီးပါပြီ!</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 Customer: <b>{html.escape(user['display_name'])}</b> (User #{user['id']})\n"
        f"📊 Data: <b>{gb:.1f} GB</b> | 📅 <b>{days} Days</b>\n"
        f"📅 သက်တမ်းကုန်ရက်: <b>{format_mmt(sub['expires_at'])}</b>\n"
        f"🆔 Outline Key ID: <code>{sub['outline_key_id']}</code>\n"
        "💰 Transactions: <b>ထည့်မသွင်းပါ (0 MMK VIP Free)</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "🔑 <b>Customer ပို့ရန် Link:</b>\n"
        f"<code>{html.escape(delivery_link)}</code>"
    )
    await safe_edit_or_send(
        callback, text, reply_markup=with_copy_button(delivery_link, back_to_admin_kb())
    )


# ===========================================================================
# Flow 3 — VIP RENEW for an existing subscription
# ===========================================================================

@router.callback_query(F.data.startswith("adm:krenew_vip:"))
async def cb_vip_renew_start(callback: CallbackQuery, state: FSMContext) -> None:
    """Begin VIP renew flow: triggered from admin_key_detail_kb."""
    sub_id = int(callback.data.split(":")[2])
    await state.clear()
    await state.update_data(vip_sub_id=sub_id)
    await state.set_state(VipFreeRenewKeyState.waiting_data_gb)
    await safe_edit_or_send(
        callback,
        f"🎁 <b>Key #{sub_id} — VIP / Free သက်တမ်းတိုး (0 MMK)</b>\n\n"
        "ထုတ်ပေးမည့် <b>Data Limit (GB)</b> ကို ရိုက်ထည့်ပါ -\n"
        "<i>(ဥပမာ - 100, 200, 300)</i>",
        reply_markup=cancel_admin_kb(),
    )
    await callback.answer()


@router.callback_query(VipFreeRenewKeyState.waiting_confirm, F.data == "adm:vip_ok:renew")
async def cb_vip_renew_confirm(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    prov: ProvisioningService,
    bot: Bot,
) -> None:
    """Execute VIP renewal after admin confirmation."""
    data = await state.get_data()
    gb = float(data["vip_data_gb"])
    days = int(data["vip_duration_days"])
    sub_id = int(data["vip_sub_id"])
    admin_id = callback.from_user.id
    await state.clear()

    await callback.answer("VIP သက်တမ်းတိုးပြီး Sync လုပ်နေပါသည်...")

    try:
        updated = await prov.renew_vip_free_subscription(
            sub_id=sub_id,
            data_gb=gb,
            duration_days=days,
            performed_by=str(admin_id),
        )
    except Exception as exc:
        logger.exception("Failed to renew VIP free key (sub_id=%s)", sub_id)
        await safe_edit_or_send(
            callback,
            f"❌ VIP Renewal Error -\n<code>{html.escape(_format_exc(exc))}</code>",
            reply_markup=back_to_admin_kb(),
        )
        return

    user = await db.get_user_by_id(updated["user_id"])
    label = updated.get("key_label") or f"Key #{sub_id}"
    delivery_link = prov.get_delivery_link(updated)

    # Notify Telegram user if reachable
    if user and user.get("telegram_id") and user.get("source") == "telegram":
        try:
            await bot.send_message(
                chat_id=user["telegram_id"],
                text=(
                    f"🎁 <b>Admin မှ သင့် VPN Key ({html.escape(label)}) ကို "
                    "VIP / Free သက်တမ်းတိုးပေးလိုက်ပါပြီ!</b>\n"
                    f"📊 Data: <b>{gb:.1f} GB</b> | 📅 <b>+{days} Days</b>\n"
                    f"📅 သက်တမ်းကုန်ရက်: <b>{format_mmt(updated['expires_at'])}</b>\n"
                    "💰 ကျသင့်ငွေ: <b>0 MMK (VIP Free 🎁)</b>\n\n"
                    "🔑 <b>VPN Link (ရှိပြီးသားအတိုင်း ဆက်သုံးနိုင်ပါသည်):</b>\n"
                    f"<code>{html.escape(delivery_link)}</code>"
                ),
                reply_markup=with_copy_button(delivery_link),
            )
        except Exception as notify_exc:
            import logging
            logging.getLogger(__name__).warning(
                "Could not notify telegram_id=%s about VIP renewal: %s",
                user["telegram_id"],
                notify_exc,
            )

    subs = await db.get_user_subscriptions(updated["user_id"], include_suspended=True)
    text = (
        f"✅ <b>VIP / Free Renewal ပြီးပါပြီ!</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🔑 Key: <b>{html.escape(label)}</b> (Sub #{sub_id})\n"
        f"📊 Data: <b>{gb:.1f} GB</b> | 📅 <b>+{days} Days</b>\n"
        f"📅 သက်တမ်းကုန်ရက်: <b>{format_mmt(updated['expires_at'])}</b>\n"
        "💰 Transactions: <b>ထည့်မသွင်းပါ (0 MMK VIP Free)</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "🔑 <b>VPN Link:</b>\n"
        f"<code>{html.escape(delivery_link)}</code>"
    )
    await safe_edit_or_send(
        callback,
        text,
        reply_markup=with_copy_button(
            delivery_link,
            admin_key_detail_kb(sub_id, updated["user_id"], updated["status"]),
        ),
    )
