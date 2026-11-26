from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.keyboards.user_kb import (
    back_to_user_kb,
    user_key_select_kb,
    user_main_kb,
    with_copy_button,
)
from bot.states.user_states import TrialRegisterState
from database.db import Database
from services.provisioning import ProvisioningService, format_mmt

router = Router(name="user_menu")


async def safe_edit_user(callback: CallbackQuery, text: str, reply_markup=None) -> None:
    try:
        await callback.message.edit_text(text, reply_markup=reply_markup)
    except TelegramBadRequest:
        await callback.message.answer(text, reply_markup=reply_markup)


async def ensure_user(tg_user, db: Database) -> dict:
    display_name = tg_user.full_name or tg_user.username or f"User_{tg_user.id}"
    return await db.get_or_create_telegram_user(
        telegram_id=tg_user.id,
        username=tg_user.username,
        display_name=display_name,
    )


async def build_welcome(display_name: str, db: Database):
    settings = await db.get_all_settings()
    text = (
        f"မင်္ဂလာပါ <b>{html.escape(display_name)}</b> 🙏\n\n"
        "အောက်ပါ Menu ခလုတ်များကို အသုံးပြု၍ ဝန်ဆောင်မှုများကို ရယူနိုင်ပါသည်။"
    )
    kb = user_main_kb(settings["contact_fb"], settings["contact_tg"])
    return text, kb


async def render_single_key_stats(
    user: dict, sub: dict, prov: ProvisioningService
) -> str:
    try:
        used_gb, remaining_gb = await prov.get_period_usage_stats(sub)
    except Exception:
        used_gb, remaining_gb = 0.0, float(sub["data_limit_gb"])

    status_badge = "🟢 Active" if sub["status"] == "active" else f"🔴 {sub['status'].upper()}"
    plan_label = sub.get("plan_name") or "Trial / Custom"
    key_label = sub.get("key_label") or user["display_name"]

    return (
        "📊 💡 <b>လက်ကျန် အချက်အလက်များ (VPN Stats)</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🏷 Key Name: <b>{html.escape(key_label)}</b>\n"
        f"📌 Status: <b>{status_badge}</b>\n"
        f"📦 Current Plan: <b>{html.escape(plan_label)}</b>\n"
        f"📅 Expiry Date: <b>{format_mmt(sub['expires_at'])}</b>\n"
        f"📊 Total Used: <b>{used_gb} GB</b>\n"
        f"📦 Total Data Allocation: <b>{sub['data_limit_gb']} GB</b>\n"
        "----------------------------------------\n"
        f"⏳ Data Remaining: <b>{remaining_gb} GB</b>\n"
        f"💳 Wallet Balance: <b>{user['balance']:,} MMK</b>\n"
        "━━━━━━━━━━━━━━━━━━━━"
    )


def render_single_key_link(
    user: dict, sub: dict, prov: ProvisioningService
) -> str:
    key_label = sub.get("key_label") or user["display_name"]
    delivery_link = prov.get_delivery_link(sub)
    status_note = ""
    if sub["status"] != "active":
        status_note = (
            "\n⚠️ <i>ဤ Key သည် သက်တမ်းကုန်နေပါသည်။ ပြန်လည်အသုံးပြုရန် "
            "VPN ဝယ်ရန် ➔ လက်ရှိ Key သက်တမ်းတိုးမည် မှ တိုးပေးပါ။</i>\n"
        )

    return (
        "🔑 <b>သင့်ရဲ့ VPN Access Link</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🏷 Key Name: <b>{html.escape(key_label)}</b>\n"
        f"🔗 Link:\n<code>{html.escape(delivery_link)}</code>\n"
        "━━━━━━━━━━━━━━━━━━━━"
        f"{status_note}\n"
        "💡 <i>အပေါ်က Link ကို နှိပ်ပြီး ကူးယူ (Copy) နိုင်ပါသည်။</i>"
    )


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext, db: Database) -> None:
    await state.clear()
    user = await ensure_user(message.from_user, db)
    text, kb = await build_welcome(user["display_name"], db)
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data == "usr:menu")
async def cb_user_menu(callback: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.clear()
    user = await ensure_user(callback.from_user, db)
    text, kb = await build_welcome(user["display_name"], db)
    await safe_edit_user(callback, text, reply_markup=kb)
    await callback.answer()


# -------------------- Free Trial / Registration --------------------

@router.callback_query(F.data == "usr:trial")
async def cb_user_trial(callback: CallbackQuery, state: FSMContext, db: Database) -> None:
    user = await ensure_user(callback.from_user, db)
    existing = await db.get_user_subscriptions(user["id"], include_suspended=True)

    if user.get("trial_used") or existing:
        await safe_edit_user(
            callback,
            "ℹ️ သင့်အကောင့်သည် ဖွင့်ပြီးသား (သို့မဟုတ်) အစမ်းသုံး ရယူပြီးသား ဖြစ်ပါသည်။\n\n"
            "• လက်ကျန်စစ်ရန် ➔ <b>📊 လက်ကျန်စစ်ရန်</b>\n"
            "• သက်တမ်းတိုးရန် / Key အသစ်ဝယ်ရန် ➔ <b>🛒 VPN ဝယ်ရန် (Plans)</b>",
            reply_markup=back_to_user_kb(),
        )
        await callback.answer()
        return

    trial_days = await db.get_setting("trial_days", "1")
    trial_gb = await db.get_setting("trial_gb", "2")
    await state.set_state(TrialRegisterState.waiting_username)
    await safe_edit_user(
        callback,
        f"🎁 <b>အကောင့်ဖွင့်ရန် / အစမ်းသုံး ({trial_days} ရက် • {trial_gb} GB)</b>\n\n"
        "👤 ကျေးဇူးပြု၍ အသုံးပြုလိုသော Username ကို ရိုက်ထည့်ပေးပါ -\n\n"
        "<i>နမူနာ: mgmg</i>",
        reply_markup=back_to_user_kb(),
    )
    await callback.answer()


@router.message(TrialRegisterState.waiting_username)
async def msg_trial_username(
    message: Message,
    state: FSMContext,
    db: Database,
    prov: ProvisioningService,
) -> None:
    chosen_name = (message.text or "").strip()
    if len(chosen_name) < 2 or len(chosen_name) > 40:
        await message.answer(
            "⚠️ Username ကို စာလုံး ၂ လုံးမှ ၄၀ လုံးအတွင်း ရိုက်ထည့်ပေးပါ။",
            reply_markup=back_to_user_kb(),
        )
        return

    await state.clear()
    user = await ensure_user(message.from_user, db)
    await db.update_user_display_name(user["id"], chosen_name)

    try:
        sub = await prov.provision_free_trial(user["id"], key_label=chosen_name)
    except ValueError as exc:
        await message.answer(f"ℹ️ {exc}", reply_markup=back_to_user_kb())
        return
    except Exception as exc:
        await message.answer(
            f"❌ Key ထုတ်ရာတွင် အမှားဖြစ်ပွားပါသည် -\n<code>{html.escape(str(exc))}</code>",
            reply_markup=back_to_user_kb(),
        )
        return

    delivery_link = prov.get_delivery_link(sub)
    text = (
        "🎉 <b>အကောင့်ဖွင့်ခြင်း နှင့် အစမ်းသုံး Key ရယူခြင်း အောင်မြင်ပါပြီ!</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🏷 Key Name: <b>{html.escape(chosen_name)}</b>\n"
        f"📦 Data: <b>{sub['data_limit_gb']} GB</b>\n"
        f"📅 သက်တမ်းကုန်ရက်: <b>{format_mmt(sub['expires_at'])}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "🔑 <b>သင့်ရဲ့ VPN Key (နှိပ်ပြီး Copy ယူပါ):</b>\n"
        f"<code>{html.escape(delivery_link)}</code>\n\n"
        "💡 <i>Outline App ထဲတွင် Add Server နှိပ်ပြီး Paste ချကာ ချိတ်ဆက်နိုင်ပါသည်။</i>"
    )
    await message.answer(
        text, reply_markup=with_copy_button(delivery_link, back_to_user_kb())
    )


# -------------------- Multi-Key VPN Stats --------------------

@router.callback_query(F.data == "usr:stats")
async def cb_user_stats(
    callback: CallbackQuery, db: Database, prov: ProvisioningService
) -> None:
    await callback.answer("အချက်အလက်များ စစ်ဆေးနေပါသည်...")
    user = await ensure_user(callback.from_user, db)
    subs = await db.get_user_subscriptions(user["id"])

    if not subs:
        text = (
            "📊 <b>လက်ကျန် အချက်အလက်များ (VPN Stats)</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"👤 Account: <b>{html.escape(user['display_name'])}</b>\n"
            "📌 Status: <b>Key မရှိသေးပါ</b>\n"
            f"💳 Wallet Balance: <b>{user['balance']:,} MMK</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "💡 <i>'🎁 အကောင့်ဖွင့်ရန်/အစမ်းသုံး' သို့မဟုတ် '🛒 VPN ဝယ်ရန်' မှ စတင်နိုင်ပါသည်။</i>"
        )
        await safe_edit_user(callback, text, reply_markup=back_to_user_kb())
        return

    if len(subs) == 1:
        text = await render_single_key_stats(user, subs[0], prov)
        await safe_edit_user(callback, text, reply_markup=back_to_user_kb())
        return

    await safe_edit_user(
        callback,
        f"📊 <b>လက်ကျန်စစ်လိုသည့် Key ကို ရွေးချယ်ပါ</b>\n"
        f"💳 Wallet Balance: <b>{user['balance']:,} MMK</b>",
        reply_markup=user_key_select_kb(subs, callback_prefix="usr:stats_k"),
    )


@router.callback_query(F.data.startswith("usr:stats_k:"))
async def cb_user_stats_key(
    callback: CallbackQuery, db: Database, prov: ProvisioningService
) -> None:
    sub_id = int(callback.data.split(":")[2])
    user = await ensure_user(callback.from_user, db)
    sub = await db.get_subscription_by_id(sub_id)
    if not sub or sub["user_id"] != user["id"]:
        await callback.answer("Key မတွေ့ပါ။", show_alert=True)
        return

    text = await render_single_key_stats(user, sub, prov)
    await safe_edit_user(callback, text, reply_markup=back_to_user_kb())
    await callback.answer()


# -------------------- Multi-Key VPN Link --------------------

@router.callback_query(F.data == "usr:link")
async def cb_user_link(
    callback: CallbackQuery, db: Database, prov: ProvisioningService
) -> None:
    user = await ensure_user(callback.from_user, db)
    subs = await db.get_user_subscriptions(user["id"])

    if not subs:
        await safe_edit_user(
            callback,
            "🔑 သင့်အကောင့်တွင် VPN Link မရှိသေးပါ။\n\n"
            "ပင်မမီနူးမှ <b>🎁 အကောင့်ဖွင့်ရန်/အစမ်းသုံး</b> သို့မဟုတ် <b>🛒 VPN ဝယ်ရန်</b> ကို နှိပ်ပါ။",
            reply_markup=back_to_user_kb(),
        )
        await callback.answer()
        return

    if len(subs) == 1:
        text = render_single_key_link(user, subs[0], prov)
        delivery_link = prov.get_delivery_link(subs[0])
        await safe_edit_user(
            callback, text, reply_markup=with_copy_button(delivery_link, back_to_user_kb())
        )
        await callback.answer()
        return

    await safe_edit_user(
        callback,
        "🔑 <b>Link ကူးယူလိုသည့် Key ကို ရွေးချယ်ပါ -</b>",
        reply_markup=user_key_select_kb(subs, callback_prefix="usr:link_k"),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("usr:link_k:"))
async def cb_user_link_key(
    callback: CallbackQuery, db: Database, prov: ProvisioningService
) -> None:
    sub_id = int(callback.data.split(":")[2])
    user = await ensure_user(callback.from_user, db)
    sub = await db.get_subscription_by_id(sub_id)
    if not sub or sub["user_id"] != user["id"]:
        await callback.answer("Key မတွေ့ပါ။", show_alert=True)
        return

    text = render_single_key_link(user, sub, prov)
    delivery_link = prov.get_delivery_link(sub)
    await safe_edit_user(
        callback, text, reply_markup=with_copy_button(delivery_link, back_to_user_kb())
    )
    await callback.answer()


# -------------------- User Guide --------------------

@router.callback_query(F.data == "usr:guide")
async def cb_user_guide(callback: CallbackQuery) -> None:
    text = (
        "📖 <b>Outline VPN အသုံးပြုနည်း (User Guide)</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "<b>၁။ Outline App ဒေါင်းလုဒ်ဆွဲပါ</b>\n"
        "• Android (Play Store) / iOS (App Store) / Windows / Mac တွင် <b>Outline Client</b> ကို ဒေါင်းလုဒ်ဆွဲပါ။\n\n"
        "<b>၂။ VPN Key ကူးယူပါ</b>\n"
        "• ဤ Bot ၏ <b>🔑 VPN Link ယူရန်</b> ခလုတ်ကို နှိပ်ပြီး Link ကို နှိပ်ကာ Copy ကူးပါ။\n\n"
        "<b>၃။ ချိတ်ဆက်အသုံးပြုပါ</b>\n"
        "• Outline App ကို ဖွင့်ပါ ➔ ညာဘက်အပေါ်ထောင့် <b>(+)</b> ကိုနှိပ်ပါ ➔ ကူးထားသော Link ကို Paste ချပြီး <b>Add Server</b> ➔ <b>Connect</b> နှိပ်၍ အသုံးပြုနိုင်ပါပြီ။\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "💡 <i>သက်တမ်းတိုးပြီးသည့်အခါ Link အသစ်ထပ်ထည့်ရန် မလိုဘဲ ရှိပြီးသား Key ဖြင့် ဆက်လက်အသုံးပြုနိုင်ပါသည်။</i>"
    )
    await safe_edit_user(callback, text, reply_markup=back_to_user_kb())
    await callback.answer()

