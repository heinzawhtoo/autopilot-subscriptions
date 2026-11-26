from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.handlers.admin_menu import safe_edit_or_send
from bot.keyboards.admin_kb import (
    back_to_admin_kb,
    cancel_admin_kb,
    topup_action_kb,
)
from bot.states.admin_states import EditTopupAmountState
from database.db import Database
from services.billing import BillingService

router = Router(name="admin_topup")


@router.callback_query(F.data == "adm:topups")
async def cb_pending_topups(callback: CallbackQuery, db: Database) -> None:
    pending = await db.get_pending_topups()
    if not pending:
        await safe_edit_or_send(
            callback,
            "✅ လောလောဆယ် အတည်ပြုရန် ကျန်နေသော ငွေဖြည့်ပြေစာ မရှိပါ။",
            reply_markup=back_to_admin_kb(),
        )
        await callback.answer()
        return

    await callback.answer(f"Pending {len(pending)} ခု တွေ့ရှိပါသည်။")
    # Display up to 5 oldest pending requests to avoid flooding chat
    for req in pending[:5]:
        uname = f"@{req['username']}" if req["username"] else "No username"
        caption = (
            f"💳 <b>Top-up Request #{req['id']}</b>\n"
            f"👤 User: {html.escape(req['display_name'])} ({html.escape(uname)})\n"
            f"🆔 User ID: #{req['user_id']} | TG: <code>{req['telegram_id']}</code>\n"
            f"💰 တောင်းဆိုပမာဏ: <b>{req['amount_mmk']:,} MMK</b>\n"
            f"🏦 Method: <b>{html.escape(req['payment_method'].upper())}</b>\n"
            f"🕒 Time: {req['created_at']}"
        )
        try:
            await callback.message.answer_photo(
                photo=req["receipt_file_id"],
                caption=caption,
                reply_markup=topup_action_kb(req["id"]),
            )
        except Exception:
            await callback.message.answer(
                f"{caption}\n\n<i>(Receipt photo preview unavailable)</i>",
                reply_markup=topup_action_kb(req["id"]),
            )


@router.callback_query(F.data.startswith("adm:topup_ok:"))
async def cb_topup_approve(callback: CallbackQuery, db: Database) -> None:
    topup_id = int(callback.data.split(":")[2])
    billing = BillingService(db)
    actor = f"tg:{callback.from_user.id}"
    result = await billing.approve_topup(topup_id, actor=actor, source="telegram")
    if not result:
        await callback.answer("ဒီပြေစာကို အတည်ပြု/ပယ်ဖျက်ပြီးသား ဖြစ်နေပါသည်။", show_alert=True)
        return

    msg_text = (
        f"✅ <b>Top-up #{topup_id} Approved</b>\n"
        f"👤 {html.escape(result['display_name'])}\n"
        f"💰 ထည့်သွင်းငွေ: <b>+{result['amount_mmk']:,} MMK</b>\n"
        f"💳 လက်ကျန်ငွေအသစ်: <b>{result['balance']:,} MMK</b>"
    )
    try:
        if callback.message.photo:
            await callback.message.edit_caption(caption=msg_text, reply_markup=back_to_admin_kb())
        else:
            await callback.message.edit_text(msg_text, reply_markup=back_to_admin_kb())
    except Exception:
        await callback.message.answer(msg_text, reply_markup=back_to_admin_kb())

    await callback.answer("Approved!")


@router.callback_query(F.data.startswith("adm:topup_no:"))
async def cb_topup_reject(callback: CallbackQuery, db: Database) -> None:
    topup_id = int(callback.data.split(":")[2])
    billing = BillingService(db)
    actor = f"tg:{callback.from_user.id}"
    result = await billing.reject_topup(
        topup_id, admin_note="Rejected by admin", actor=actor, source="telegram"
    )
    if not result:
        await callback.answer("ဒီပြေစာကို လုပ်ဆောင်ပြီးသား ဖြစ်နေပါသည်။", show_alert=True)
        return

    msg_text = (
        f"❌ <b>Top-up #{topup_id} Rejected</b>\n"
        f"👤 {html.escape(result['display_name'])}\n"
        f"💰 ပမာဏ: {result['amount_mmk']:,} MMK"
    )
    try:
        if callback.message.photo:
            await callback.message.edit_caption(caption=msg_text, reply_markup=back_to_admin_kb())
        else:
            await callback.message.edit_text(msg_text, reply_markup=back_to_admin_kb())
    except Exception:
        await callback.message.answer(msg_text, reply_markup=back_to_admin_kb())

    await callback.answer("Rejected!")


@router.callback_query(F.data.startswith("adm:topup_edit:"))
async def cb_topup_edit_start(callback: CallbackQuery, state: FSMContext) -> None:
    topup_id = int(callback.data.split(":")[2])
    await state.update_data(edit_topup_id=topup_id)
    await state.set_state(EditTopupAmountState.waiting_amount)
    await callback.message.answer(
        f"✏️ <b>Top-up #{topup_id} အတွက် တကယ်ဝင်လာသော ငွေပမာဏ (MMK) ကို ရိုက်ထည့်ပါ</b>\n"
        "<i>(ဥပမာ: 10000)</i>",
        reply_markup=cancel_admin_kb(),
    )
    await callback.answer()


@router.message(EditTopupAmountState.waiting_amount)
async def msg_topup_edit_confirm(
    message: Message, state: FSMContext, db: Database
) -> None:
    raw = (message.text or "").replace(",", "").strip()
    if not raw.isdigit() or int(raw) <= 0:
        await message.answer(
            "⚠️ ဂဏန်းအမှန် ရိုက်ထည့်ပေးပါ (ဥပမာ- 10000)",
            reply_markup=cancel_admin_kb(),
        )
        return

    amount = int(raw)
    data = await state.get_data()
    topup_id = data["edit_topup_id"]
    await state.clear()

    billing = BillingService(db)
    actor = f"tg:{message.from_user.id}"
    result = await billing.approve_topup(
        topup_id,
        approved_amount=amount,
        admin_note=f"Adjusted to {amount} MMK",
        actor=actor,
        source="telegram",
    )
    if not result:
        await message.answer(
            "⚠️ ဒီ Top-up request ကို လုပ်ဆောင်ပြီးသား ဖြစ်နေပါသည်။",
            reply_markup=back_to_admin_kb(),
        )
        return

    await message.answer(
        f"✅ <b>Top-up #{topup_id} ကို ပမာဏပြင်ပြီး Approve လုပ်ပြီးပါပြီ။</b>\n"
        f"👤 {html.escape(result['display_name'])}\n"
        f"💰 ထည့်သွင်းငွေ: <b>+{amount:,} MMK</b>\n"
        f"💳 လက်ကျန်ငွေအသစ်: <b>{result['balance']:,} MMK</b>",
        reply_markup=back_to_admin_kb(),
    )
