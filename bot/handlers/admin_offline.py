from __future__ import annotations

import html
import logging

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.handlers.admin_menu import safe_edit_or_send
from bot.keyboards.admin_kb import (
    back_to_admin_kb,
    cancel_admin_kb,
    plan_select_kb,
    with_copy_button,
)
from bot.states.admin_states import OfflineCreateState
from database.db import Database
from services.provisioning import ProvisioningService, format_mmt

logger = logging.getLogger(__name__)
router = Router(name="admin_offline")


async def _show_offline_plan_picker(
    target: Message | CallbackQuery,
    state: FSMContext,
    db: Database,
    display_name: str,
) -> None:
    plans = await db.get_active_plans()
    if not plans:
        await state.clear()
        msg = "⚠️ Active Plan မရှိသေးပါ။ 'Plans စီမံရန်' တွင် Plan အရင်ထည့်ပါ။"
        if isinstance(target, CallbackQuery):
            await safe_edit_or_send(target, msg, reply_markup=back_to_admin_kb())
        else:
            await target.answer(msg, reply_markup=back_to_admin_kb())
        return

    await state.update_data(offline_name=display_name)
    await state.set_state(OfflineCreateState.waiting_plan)
    text = (
        f"👤 Customer: <b>{html.escape(display_name)}</b>\n\n"
        "ထုတ်ပေးမည့် Plan ကို ရွေးချယ်ပါ -"
    )
    kb = plan_select_kb(
        plans,
        callback_prefix="adm:offline_plan",
        show_vip_free=True,
        vip_free_callback="adm:offline_vip",
    )
    if isinstance(target, CallbackQuery):
        await safe_edit_or_send(target, text, reply_markup=kb)
    else:
        await target.answer(text, reply_markup=kb)


@router.callback_query(F.data == "adm:offline_new")
async def cb_offline_start(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(OfflineCreateState.waiting_name)
    text = (
        "➕ <b>အပြင်လူ (Offline Customer) Key အသစ်ထုတ်ခြင်း</b>\n\n"
        "Customer နာမည် သို့မဟုတ် မှတ်သားလိုသော Label ကို ရိုက်ပို့ပါ -\n"
        "<i>(ဥပမာ: DemoUser_01)</i>\n\n"
        "💡 <i>ရှိပြီးသား Customer ကို သက်တမ်းတိုးရန် သို့မဟုတ် Key ထပ်ထုတ်ရန် 'User စာရင်း & ရှာရန်' မှ ဝင်လုပ်နိုင်ပါတယ်။</i>"
    )
    await safe_edit_or_send(callback, text, reply_markup=cancel_admin_kb())
    await callback.answer()


@router.message(OfflineCreateState.waiting_name)
async def msg_offline_name(
    message: Message, state: FSMContext, db: Database
) -> None:
    display_name = (message.text or "").strip()
    if len(display_name) < 2 or len(display_name) > 50:
        await message.answer(
            "⚠️ နာမည်ကို စာလုံး ၂ လုံးမှ ၅၀ လုံးအတွင်း ရိုက်ပေးပါ။",
            reply_markup=cancel_admin_kb(),
        )
        return

    matches = await db.find_users_by_name(display_name, limit=5)
    if matches:
        await state.update_data(offline_name=display_name)
        rows = []
        for u in matches:
            tag = "TG" if u["source"] == "telegram" else "OFF"
            rows.append([
                InlineKeyboardButton(
                    text=f"👤 [{tag}] #{u['id']} {u['display_name']} (Key ထပ်ထုတ်)",
                    callback_data=f"adm:uview:{u['id']}",
                )
            ])
        rows.append([
            InlineKeyboardButton(
                text="➕ မဟုတ်ပါ — User အသစ်အဖြစ် ဆက်ဖန်တီးမည်",
                callback_data="adm:offline_force_new",
            )
        ])
        rows.append([
            InlineKeyboardButton(text="❌ မလုပ်တော့ပါ (Cancel)", callback_data="adm:cancel")
        ])
        await message.answer(
            f"⚠️ <b>'{html.escape(display_name)}' နှင့် တူညီ/ဆင်တူသော User ရှိနေပြီးသားပါ!</b>\n\n"
            "ရှိပြီးသား User ထဲ Key ထပ်ထုတ်လိုပါက အောက်ပါ User ကို နှိပ်ပါ — "
            "သို့မဟုတ် လူသစ်ဖြစ်ပါက 'User အသစ်အဖြစ် ဆက်ဖန်တီးမည်' ကို ရွေးပါ -",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        )
        return

    await _show_offline_plan_picker(message, state, db, display_name)


@router.callback_query(F.data == "adm:offline_force_new")
async def cb_offline_force_new(
    callback: CallbackQuery, state: FSMContext, db: Database
) -> None:
    data = await state.get_data()
    display_name = (data.get("offline_name") or "").strip()
    if not display_name:
        await callback.answer("Customer နာမည် မတွေ့ပါ — ပြန်စပါ။", show_alert=True)
        await state.clear()
        return

    await _show_offline_plan_picker(callback, state, db, display_name)
    await callback.answer()


@router.callback_query(
    OfflineCreateState.waiting_plan, F.data.startswith("adm:offline_plan:")
)
async def cb_offline_create_done(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    prov: ProvisioningService,
) -> None:
    plan_id = int(callback.data.split(":")[2])
    plan = await db.get_plan_by_id(plan_id)
    if not plan:
        await callback.answer("Plan မတွေ့ပါ။", show_alert=True)
        return

    data = await state.get_data()
    display_name = data["offline_name"]
    await state.clear()

    await callback.answer("Outline Key ထုတ်ပြီး Sync လုပ်နေပါသည်...")

    created_offline_user_id: int | None = None
    try:
        user = await db.create_offline_user(display_name=display_name)
        created_offline_user_id = user["id"]
        sub = await prov.create_new_subscription(
            user_id=user["id"],
            plan=plan,
            key_label=display_name,
            payment_mode="offline",
            performed_by="admin",
        )
    except Exception as exc:
        logger.exception("Failed to create offline key for '%s'", display_name)
        if created_offline_user_id is not None:
            await db.delete_offline_user_if_empty(created_offline_user_id)
        err_msg = str(exc).strip()
        err_text = f"{type(exc).__name__}: {err_msg}" if err_msg else type(exc).__name__
        await safe_edit_or_send(
            callback,
            f"❌ Key ထုတ်ရာတွင် Error ဖြစ်သွားပါသည် -\n<code>{html.escape(err_text)}</code>",
            reply_markup=back_to_admin_kb(),
        )
        return

    delivery_link = prov.get_delivery_link(sub)
    text = (
        "✅ <b>Offline Customer Key ထုတ်ပြီးပါပြီ!</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 Name: <b>{html.escape(display_name)}</b> (User #{user['id']})\n"
        f"📦 Plan: <b>{html.escape(plan['name'])}</b> ({int(plan['data_gb'])} GB)\n"
        f"💰 ဝင်ငွေစာရင်းသွင်းပြီး: <b>{plan['price_mmk']:,} MMK</b>\n"
        f"📅 သက်တမ်းကုန်ရက်: <b>{format_mmt(sub['expires_at'])}</b>\n"
        f"🆔 Outline Key ID: <code>{sub['outline_key_id']}</code>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "🔑 <b>Customer ပို့ရန် Link (နှိပ်ပြီး Copy ယူပါ):</b>\n"
        f"<code>{html.escape(delivery_link)}</code>"
    )
    await safe_edit_or_send(
        callback, text, reply_markup=with_copy_button(delivery_link, back_to_admin_kb())
    )
