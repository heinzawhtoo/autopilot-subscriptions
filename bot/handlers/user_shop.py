from __future__ import annotations

import html

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.handlers.user_menu import ensure_user, safe_edit_user
from bot.keyboards.user_kb import (
    back_to_user_kb,
    buy_mode_kb,
    confirm_buy_kb,
    insufficient_balance_kb,
    user_key_select_kb,
    user_plans_kb,
    with_copy_button,
)
from bot.states.user_states import BuyNewKeyState
from config import ADMIN_IDS
from database.db import Database
from services.provisioning import ProvisioningService, format_mmt

router = Router(name="user_shop")


def format_plans_list_text(
    title: str, balance: int, plans: list[dict]
) -> str:
    lines = [
        f"🛒 <b>{title}</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"💳 သင့် Wallet လက်ကျန်: <b>{balance:,} MMK</b>\n",
        "ဝယ်ယူလိုသော Plan ခလုတ်ကို နှိပ်နိုင်ပါသည် -\n",
    ]
    for p in plans:
        lines.append(
            f"📦 <b>{html.escape(p['name'])}</b>\n"
            f"  ├ 📊 Data Allocation: <b>{int(p['data_gb'])} GB</b>\n"
            f"  ├ 📅 Duration: <b>{p['duration_days']} Days</b>\n"
            f"  └ 💰 Price: <b>{p['price_mmk']:,} MMK</b>\n"
        )
    lines.append("━━━━━━━━━━━━━━━━━━━━")
    return "\n".join(lines)


@router.callback_query(F.data == "usr:plans")
async def cb_user_plans(
    callback: CallbackQuery, state: FSMContext, db: Database
) -> None:
    await state.clear()
    user = await ensure_user(callback.from_user, db)
    plans = await db.get_active_plans()
    if not plans:
        await safe_edit_user(
            callback,
            "⚠️ လောလောဆယ် ရောင်းချနေသော VPN Plan မရှိသေးပါ။",
            reply_markup=back_to_user_kb(),
        )
        await callback.answer()
        return

    subs = await db.get_user_subscriptions(user["id"])
    # First-time buyers go straight to plan selection
    if not subs:
        text = format_plans_list_text("VPN Packages & Plans", user["balance"], plans)
        await safe_edit_user(
            callback,
            text,
            reply_markup=user_plans_kb(plans, callback_prefix="usr:buy_new"),
        )
        await callback.answer()
        return

    # Existing users choose between renewing an existing key or buying an additional key
    text = (
        "🛒 <b>VPN ဝယ်ယူခြင်း / သက်တမ်းတိုးခြင်း</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🔑 လက်ရှိပိုင်ဆိုင်သော Key အရေအတွက်: <b>{len(subs)} ခု</b>\n"
        f"💳 Wallet လက်ကျန်ငွေ: <b>{user['balance']:,} MMK</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "ပြုလုပ်လိုသည့် အမျိုးအစားကို ရွေးချယ်ပါ -"
    )
    await safe_edit_user(callback, text, reply_markup=buy_mode_kb())
    await callback.answer()


# -------------------- Flow A: Renew Existing Key --------------------

@router.callback_query(F.data == "usr:mode_renew")
async def cb_mode_renew(callback: CallbackQuery, db: Database) -> None:
    user = await ensure_user(callback.from_user, db)
    subs = await db.get_user_subscriptions(user["id"])
    plans = await db.get_active_plans()
    if not subs or not plans:
        await callback.answer("သက်တမ်းတိုးရန် Key သို့မဟုတ် Plan မရှိပါ။", show_alert=True)
        return

    if len(subs) == 1:
        sub = subs[0]
        label = sub.get("key_label") or user["display_name"]
        text = format_plans_list_text(
            f"သက်တမ်းတိုးရန် — {label}", user["balance"], plans
        )
        await safe_edit_user(
            callback,
            text,
            reply_markup=user_plans_kb(plans, callback_prefix=f"usr:buy_ren:{sub['id']}"),
        )
        await callback.answer()
        return

    await safe_edit_user(
        callback,
        "🔄 <b>သက်တမ်းတိုးလိုသည့် Key ကို ရွေးချယ်ပါ -</b>",
        reply_markup=user_key_select_kb(subs, callback_prefix="usr:ren_pick"),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("usr:ren_pick:"))
async def cb_renew_pick_key(callback: CallbackQuery, db: Database) -> None:
    sub_id = int(callback.data.split(":")[2])
    user = await ensure_user(callback.from_user, db)
    sub = await db.get_subscription_by_id(sub_id)
    if not sub or sub["user_id"] != user["id"]:
        await callback.answer("Key မတွေ့ပါ။", show_alert=True)
        return

    plans = await db.get_active_plans()
    label = sub.get("key_label") or f"Key #{sub['id']}"
    text = format_plans_list_text(
        f"သက်တမ်းတိုးရန် — {label}", user["balance"], plans
    )
    await safe_edit_user(
        callback,
        text,
        reply_markup=user_plans_kb(plans, callback_prefix=f"usr:buy_ren:{sub_id}"),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("usr:buy_ren:"))
async def cb_buy_renew_preview(callback: CallbackQuery, db: Database) -> None:
    parts = callback.data.split(":")
    sub_id = int(parts[2])
    plan_id = int(parts[3])

    user = await ensure_user(callback.from_user, db)
    sub = await db.get_subscription_by_id(sub_id)
    plan = await db.get_plan_by_id(plan_id)

    if not sub or sub["user_id"] != user["id"] or not plan or plan["is_active"] != 1:
        await callback.answer("Key သို့မဟုတ် Plan မတွေ့ပါ။", show_alert=True)
        return

    price = int(plan["price_mmk"])
    balance = int(user["balance"])
    if balance < price:
        shortfall = price - balance
        text = (
            "⚠️ <b>Wallet လက်ကျန်ငွေ မလုံလောက်ပါ</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"📦 Plan: <b>{html.escape(plan['name'])}</b>\n"
            f"💰 ကျသင့်ငွေ: <b>{price:,} MMK</b>\n"
            f"💳 လက်ရှိ Wallet: <b>{balance:,} MMK</b>\n"
            f"➕ ထပ်ဖြည့်ရန်လိုအပ်ငွေ: <b>{shortfall:,} MMK</b>\n"
            "━━━━━━━━━━━━━━━━━━━━"
        )
        await safe_edit_user(callback, text, reply_markup=insufficient_balance_kb())
        await callback.answer()
        return

    label = sub.get("key_label") or f"Key #{sub['id']}"
    text = (
        "🔄 <b>သက်တမ်းတိုးမှု အတည်ပြုရန်</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🏷 Key Name: <b>{html.escape(label)}</b>\n"
        f"📦 Plan: <b>{html.escape(plan['name'])}</b>\n"
        f"📊 Data: <b>{int(plan['data_gb'])} GB</b> | 📅 <b>+{plan['duration_days']} Days</b>\n"
        f"💰 ကျသင့်ငွေ: <b>{price:,} MMK</b>\n"
        f"💳 ဝယ်ပြီးကျန်မည့် Wallet: <b>{balance - price:,} MMK</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "အတည်ပြု သက်တမ်းတိုးရန် သေချာပါသလား?"
    )
    await safe_edit_user(
        callback, text, reply_markup=confirm_buy_kb(f"usr:cfm_ren:{sub_id}:{plan_id}")
    )
    await callback.answer()


@router.callback_query(F.data.startswith("usr:cfm_ren:"))
async def cb_buy_renew_execute(
    callback: CallbackQuery,
    db: Database,
    prov: ProvisioningService,
    bot: Bot,
) -> None:
    parts = callback.data.split(":")
    sub_id = int(parts[2])
    plan_id = int(parts[3])

    user = await ensure_user(callback.from_user, db)
    sub = await db.get_subscription_by_id(sub_id)
    plan = await db.get_plan_by_id(plan_id)
    if not sub or sub["user_id"] != user["id"] or not plan or plan["is_active"] != 1:
        await callback.answer("Key သို့မဟုတ် Plan မတွေ့ပါ။", show_alert=True)
        return

    await callback.answer("သက်တမ်းတိုးပေးနေပါသည်...")

    try:
        updated = await prov.renew_subscription(
            sub_id=sub_id, plan=plan, payment_mode="wallet", performed_by="user"
        )
    except ValueError as exc:
        await safe_edit_user(
            callback, f"⚠️ {html.escape(str(exc))}", reply_markup=insufficient_balance_kb()
        )
        return
    except Exception as exc:
        await safe_edit_user(
            callback,
            f"❌ Server အမှားဖြစ်ပွားပါသည် (Wallet ငွေကို ပြန်အမ်းပေးထားပါသည်) -\n"
            f"<code>{html.escape(str(exc))}</code>",
            reply_markup=back_to_user_kb(),
        )
        return

    refreshed_user = await db.get_user_by_id(user["id"])
    delivery_link = prov.get_delivery_link(updated)
    label = updated.get("key_label") or f"Key #{updated['id']}"

    text = (
        "🎉 <b>VPN သက်တမ်းတိုးခြင်း အောင်မြင်ပါပြီ!</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🏷 Key Name: <b>{html.escape(label)}</b>\n"
        f"📦 Plan: <b>{html.escape(plan['name'])}</b> ({int(plan['data_gb'])} GB)\n"
        f"📅 သက်တမ်းကုန်ရက်အသစ်: <b>{format_mmt(updated['expires_at'])}</b>\n"
        f"💳 Wallet လက်ကျန်: <b>{refreshed_user['balance']:,} MMK</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "🔑 <b>VPN Link (ရှိပြီးသားအတိုင်း ဆက်သုံးနိုင်ပါသည်):</b>\n"
        f"<code>{html.escape(delivery_link)}</code>"
    )
    await safe_edit_user(
        callback, text, reply_markup=with_copy_button(delivery_link, back_to_user_kb())
    )

    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(
                chat_id=admin_id,
                text=(
                    f"🔄 <b>Wallet Renew</b>\n"
                    f"👤 {html.escape(user['display_name'])} (#{user['id']})\n"
                    f"🏷 Key: <b>{html.escape(label)}</b>\n"
                    f"📦 {html.escape(plan['name'])} — <b>{plan['price_mmk']:,} MMK</b>\n"
                    f"📅 Exp: {format_mmt(updated['expires_at'])}"
                ),
            )
        except Exception:
            pass


# -------------------- Flow B: Buy Brand-New Key (Self / Friend) --------------------

@router.callback_query(F.data == "usr:mode_new")
async def cb_mode_new_key(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(BuyNewKeyState.waiting_key_label)
    await safe_edit_user(
        callback,
        "➕ <b>VPN Key အသစ် ထပ်မံဝယ်ယူခြင်း</b>\n\n"
        "ဤ Key အတွက် မှတ်သားလိုသော နာမည် (Label) ကို ရိုက်ထည့်ပေးပါ -\n"
        "<i>(ဥပမာ: KoZaw, My_iPad, Sister)</i>",
        reply_markup=back_to_user_kb(),
    )
    await callback.answer()


@router.message(BuyNewKeyState.waiting_key_label)
async def msg_new_key_label(
    message: Message, state: FSMContext, db: Database
) -> None:
    label = (message.text or "").strip()
    if len(label) < 2 or len(label) > 35:
        await message.answer(
            "⚠️ နာမည်ကို စာလုံး ၂ လုံးမှ ၃၅ လုံးအတွင်း ရိုက်ပေးပါ။",
            reply_markup=back_to_user_kb(),
        )
        return

    user = await ensure_user(message.from_user, db)
    plans = await db.get_active_plans()
    await state.update_data(new_key_label=label)
    await state.set_state(None)

    text = format_plans_list_text(f"Key အသစ် ({label})", user["balance"], plans)
    await message.answer(
        text, reply_markup=user_plans_kb(plans, callback_prefix="usr:buy_new")
    )


@router.callback_query(F.data.startswith("usr:buy_new:"))
async def cb_buy_new_preview(
    callback: CallbackQuery, state: FSMContext, db: Database
) -> None:
    plan_id = int(callback.data.split(":")[2])
    user = await ensure_user(callback.from_user, db)
    plan = await db.get_plan_by_id(plan_id)

    if not plan or plan["is_active"] != 1:
        await callback.answer("ဒီ Plan ကို မရရှိနိုင်တော့ပါ။", show_alert=True)
        return

    price = int(plan["price_mmk"])
    balance = int(user["balance"])
    if balance < price:
        shortfall = price - balance
        text = (
            "⚠️ <b>Wallet လက်ကျန်ငွေ မလုံလောက်ပါ</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"📦 Plan: <b>{html.escape(plan['name'])}</b>\n"
            f"💰 ကျသင့်ငွေ: <b>{price:,} MMK</b>\n"
            f"💳 လက်ရှိ Wallet: <b>{balance:,} MMK</b>\n"
            f"➕ ထပ်ဖြည့်ရန်လိုအပ်ငွေ: <b>{shortfall:,} MMK</b>\n"
            "━━━━━━━━━━━━━━━━━━━━"
        )
        await safe_edit_user(callback, text, reply_markup=insufficient_balance_kb())
        await callback.answer()
        return

    data = await state.get_data()
    label = data.get("new_key_label") or user["display_name"]
    text = (
        "🛒 <b>Key အသစ် ဝယ်ယူမှု အတည်ပြုရန်</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🏷 Key Name: <b>{html.escape(label)}</b>\n"
        f"📦 Plan: <b>{html.escape(plan['name'])}</b>\n"
        f"📊 Data: <b>{int(plan['data_gb'])} GB</b> | 📅 <b>{plan['duration_days']} Days</b>\n"
        f"💰 ကျသင့်ငွေ: <b>{price:,} MMK</b>\n"
        f"💳 ဝယ်ပြီးကျန်မည့် Wallet: <b>{balance - price:,} MMK</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "အတည်ပြု ဝယ်ယူရန် သေချာပါသလား?"
    )
    await safe_edit_user(
        callback, text, reply_markup=confirm_buy_kb(f"usr:cfm_new:{plan_id}")
    )
    await callback.answer()


@router.callback_query(F.data.startswith("usr:cfm_new:"))
async def cb_buy_new_execute(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    prov: ProvisioningService,
    bot: Bot,
) -> None:
    plan_id = int(callback.data.split(":")[2])
    user = await ensure_user(callback.from_user, db)
    plan = await db.get_plan_by_id(plan_id)

    if not plan or plan["is_active"] != 1:
        await callback.answer("ဒီ Plan ကို မရရှိနိုင်တော့ပါ။", show_alert=True)
        return

    data = await state.get_data()
    label = data.get("new_key_label") or user["display_name"]
    await state.clear()

    await callback.answer("VPN Key အသစ် ထုတ်ပေးနေပါသည်...")

    try:
        sub = await prov.create_new_subscription(
            user_id=user["id"],
            plan=plan,
            key_label=label,
            payment_mode="wallet",
            performed_by="user",
        )
    except ValueError as exc:
        await safe_edit_user(
            callback, f"⚠️ {html.escape(str(exc))}", reply_markup=insufficient_balance_kb()
        )
        return
    except Exception as exc:
        await safe_edit_user(
            callback,
            f"❌ Server အမှားဖြစ်ပွားပါသည် (Wallet ငွေကို ပြန်အမ်းပေးထားပါသည်) -\n"
            f"<code>{html.escape(str(exc))}</code>",
            reply_markup=back_to_user_kb(),
        )
        return

    refreshed_user = await db.get_user_by_id(user["id"])
    delivery_link = prov.get_delivery_link(sub)

    text = (
        "🎉 <b>VPN Key အသစ် ဝယ်ယူခြင်း အောင်မြင်ပါပြီ!</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🏷 Key Name: <b>{html.escape(label)}</b>\n"
        f"📦 Plan: <b>{html.escape(plan['name'])}</b> ({int(plan['data_gb'])} GB)\n"
        f"📅 သက်တမ်းကုန်ရက်: <b>{format_mmt(sub['expires_at'])}</b>\n"
        f"💳 Wallet လက်ကျန်: <b>{refreshed_user['balance']:,} MMK</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "🔑 <b>သင့် VPN Link (နှိပ်ပြီး Copy ယူပါ):</b>\n"
        f"<code>{html.escape(delivery_link)}</code>"
    )
    await safe_edit_user(
        callback, text, reply_markup=with_copy_button(delivery_link, back_to_user_kb())
    )

    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(
                chat_id=admin_id,
                text=(
                    f"🛒 <b>New Wallet Key Created</b>\n"
                    f"👤 {html.escape(user['display_name'])} (#{user['id']})\n"
                    f"🏷 Key: <b>{html.escape(label)}</b>\n"
                    f"📦 {html.escape(plan['name'])} — <b>{plan['price_mmk']:,} MMK</b>\n"
                    f"📅 Exp: {format_mmt(sub['expires_at'])}"
                ),
            )
        except Exception:
            pass

