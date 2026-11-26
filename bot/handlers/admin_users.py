from __future__ import annotations

import html

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.handlers.admin_menu import safe_edit_or_send
from bot.keyboards.admin_kb import (
    admin_key_detail_kb,
    back_to_admin_kb,
    cancel_admin_kb,
    plan_select_kb,
    user_detail_kb,
    user_filter_kb,
    user_list_kb,
    with_copy_button,
)
from bot.states.admin_states import (
    AdminAddKeyState,
    EditKeyLabelState,
    EditUserNameState,
    UserSearchState,
    WalletAdjustState,
)
from database.db import Database
from services.provisioning import ProvisioningService, format_mmt

router = Router(name="admin_users")

async def build_user_overview(
    user_id: int, db: Database
) -> tuple[str, list[dict], str] | None:
    user = await db.get_user_by_id(user_id)
    if not user:
        return None

    subs = await db.get_user_subscriptions(user_id, include_suspended=True)
    uname = f"@{user['username']}" if user["username"] else "-"
    tg_str = str(user["telegram_id"]) if user["telegram_id"] else "Offline"
    active_cnt = sum(1 for s in subs if s["status"] == "active")

    text = (
        f"👤 <b>User #{user['id']} — {html.escape(user['display_name'])}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🏷 Source: <b>{user['source'].upper()}</b> | TG ID: <code>{tg_str}</code>\n"
        f"🔗 Username: {html.escape(uname)}\n"
        f"💰 Wallet Balance: <b>{user['balance']:,} MMK</b>\n"
        f"🔑 Keys: <b>{len(subs)} ခု</b> (Active: {active_cnt})\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "စီမံလိုသည့် Key ကို နှိပ်ပါ (သို့မဟုတ်) အောက်ပါ ခလုတ်များကို ရွေးပါ -"
    )
    return text, subs, user["source"]


async def build_key_detail(
    sub_id: int, db: Database, prov: ProvisioningService
) -> tuple[str, dict] | None:
    sub = await db.get_subscription_by_id(sub_id)
    if not sub:
        return None
    user = await db.get_user_by_id(sub["user_id"])
    owner_name = user["display_name"] if user else f"User #{sub['user_id']}"

    used_str = f"0 / {sub['data_limit_gb']} GB"
    if sub["status"] in ("active", "expired"):
        try:
            used_gb, rem_gb = await prov.get_period_usage_stats(sub)
            used_str = f"{used_gb} GB used / {rem_gb} GB left (Limit: {sub['data_limit_gb']} GB)"
        except Exception:
            used_str = f"Error reading metrics (Limit: {sub['data_limit_gb']} GB)"

    text = (
        f"🔑 <b>Key #{sub['id']} — {html.escape(sub.get('key_label') or 'Default')}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 Owner: <b>{html.escape(owner_name)}</b> (User #{sub['user_id']})\n"
        f"📌 Status: <b>{sub['status'].upper()}</b>\n"
        f"📦 Plan: <b>{html.escape(sub.get('plan_name') or 'Trial / Custom')}</b>\n"
        f"🆔 Outline Key ID: <code>{sub['outline_key_id']}</code>\n"
        f"📊 Usage: <b>{used_str}</b>\n"
        f"📅 Expiry: <b>{format_mmt(sub['expires_at'])}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━"
    )
    return text, sub


@router.callback_query(F.data == "adm:users")
async def cb_users_menu(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await safe_edit_or_send(
        callback,
        "👥 <b>User စာရင်းနှင့် စီမံခန့်ခွဲမှု</b>\n\nကြည့်ရှုလိုသည့် အမျိုးအစားကို ရွေးပါ -",
        reply_markup=user_filter_kb(),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("adm:ulist:"))
async def cb_users_list(callback: CallbackQuery, db: Database) -> None:
    filter_type = callback.data.split(":")[2]
    users = await db.get_users_by_filter(filter_type)
    if not users:
        await safe_edit_or_send(
            callback,
            f"📋 Filter: <b>{filter_type.upper()}</b>\n\nUser မရှိသေးပါ။",
            reply_markup=user_filter_kb(),
        )
        await callback.answer()
        return

    await safe_edit_or_send(
        callback,
        f"📋 <b>Users ({filter_type.upper()}) — {len(users)} ဦး</b>\nအသေးစိတ်ကြည့်ရန် User ကို နှိပ်ပါ -",
        reply_markup=user_list_kb(users),
    )
    await callback.answer()


@router.callback_query(F.data == "adm:usearch")
async def cb_user_search_start(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(UserSearchState.waiting_keyword)
    await safe_edit_or_send(
        callback,
        "🔍 <b>User / Key ရှာဖွေရန်</b>\n\nနာမည်၊ Key Label၊ Telegram Username၊ Telegram ID သို့မဟုတ် Outline Key ID ကို ရိုက်ပို့ပါ -",
        reply_markup=cancel_admin_kb(),
    )
    await callback.answer()


@router.message(UserSearchState.waiting_keyword)
async def msg_user_search(message: Message, state: FSMContext, db: Database) -> None:
    keyword = (message.text or "").strip()
    await state.clear()
    users = await db.search_users(keyword)
    if not users:
        await message.answer(
            f"❌ '<code>{html.escape(keyword)}</code>' နှင့် ကိုက်ညီသော User မတွေ့ပါ။",
            reply_markup=user_filter_kb(),
        )
        return

    await message.answer(
        f"🔍 ရှာဖွေမှုရလဒ် ({len(users)} ဦး) -",
        reply_markup=user_list_kb(users),
    )


@router.callback_query(F.data.startswith("adm:uview:"))
async def cb_user_view(callback: CallbackQuery, db: Database) -> None:
    user_id = int(callback.data.split(":")[2])
    view = await build_user_overview(user_id, db)
    if not view:
        await callback.answer("User မတွေ့ပါ။", show_alert=True)
        return
    text, subs, source = view
    await safe_edit_or_send(
        callback, text, reply_markup=user_detail_kb(user_id, subs, source=source)
    )
    await callback.answer()


# -------------------- Add Extra Key to Existing User --------------------

@router.callback_query(F.data.startswith("adm:uaddkey:"))
async def cb_admin_add_key_start(callback: CallbackQuery, state: FSMContext) -> None:
    parts = callback.data.split(":")
    mode = parts[2]          # 'offline', 'wallet', or 'vip'
    user_id = int(parts[3])
    await state.update_data(addkey_user_id=user_id, addkey_mode=mode)
    await state.set_state(AdminAddKeyState.waiting_key_label)

    mode_label = {
        "offline": "OFFLINE PAID",
        "wallet": "WALLET မှဖြတ်",
        "vip": "🎁 VIP / FREE (0 MMK)",
    }.get(mode, mode.upper())

    await safe_edit_or_send(
        callback,
        f"➕ <b>User #{user_id} အတွက် Key အသစ်ထပ်ထုတ်ခြင်း ({mode_label})</b>\n\n"
        "Key Label နာမည် ရိုက်ထည့်ပေးပါ (ဥပမာ: Friend_MgMg, iPad) -",
        reply_markup=cancel_admin_kb(),
    )
    await callback.answer()


@router.message(AdminAddKeyState.waiting_key_label)
async def msg_admin_add_key_label(
    message: Message, state: FSMContext, db: Database
) -> None:
    label = (message.text or "").strip()
    if len(label) < 2 or len(label) > 40:
        await message.answer(
            "⚠️ Key Label ကို စာလုံး ၂ လုံးမှ ၄၀ လုံးအတွင်း ရိုက်ပေးပါ။",
            reply_markup=cancel_admin_kb(),
        )
        return

    data = await state.get_data()
    user_id = data["addkey_user_id"]
    mode = data["addkey_mode"]
    await state.update_data(addkey_label=label)
    await state.set_state(None)

    plans = await db.get_active_plans()
    # VIP mode jumps straight to the VIP free flow; skip plan list
    if mode == "vip":
        await message.answer(
            f"🏷 Key Label: <b>{html.escape(label)}</b>\n\n"
            "🎁 <b>VIP / Free Key ထုတ်ခြင်း (0 MMK)</b>\n\n"
            "ထုတ်ပေးမည့် Data Limit (GB) ကို ရိုက်ထည့်ပါ -\n"
            "<i>(ဥပမာ - 100, 200, 300)</i>",
            reply_markup=cancel_admin_kb(),
        )
        from bot.states.admin_states import VipFreeNewKeyState  # local import avoids circular
        await state.update_data(vip_context="addkey", vip_user_id=user_id, vip_label=label)
        await state.set_state(VipFreeNewKeyState.waiting_data_gb)
        return

    await message.answer(
        f"🏷 Key Label: <b>{html.escape(label)}</b>\nထုတ်ပေးမည့် Plan ကို ရွေးပါ -",
        reply_markup=plan_select_kb(
            plans,
            callback_prefix=f"adm:uaddkey_do:{mode}:{user_id}",
            show_vip_free=True,
            vip_free_callback=f"adm:uaddkey_vip_start:{user_id}:{label}",
        ),
    )


@router.callback_query(F.data.startswith("adm:uaddkey_do:"))
async def cb_admin_add_key_execute(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    prov: ProvisioningService,
    bot: Bot,
) -> None:
    parts = callback.data.split(":")
    mode = parts[2]
    user_id = int(parts[3])
    plan_id = int(parts[4])

    data = await state.get_data()
    label = data.get("addkey_label") or f"Key_{plan_id}"
    await state.clear()

    plan = await db.get_plan_by_id(plan_id)
    user = await db.get_user_by_id(user_id)
    if not plan or not user:
        await callback.answer("User သို့မဟုတ် Plan မတွေ့ပါ။", show_alert=True)
        return

    await callback.answer("Key အသစ် ထုတ်ပေးနေပါသည်...")

    try:
        sub = await prov.create_new_subscription(
            user_id=user_id,
            plan=plan,
            key_label=label,
            payment_mode=mode,
            performed_by="admin",
        )
    except ValueError as exc:
        await callback.message.answer(f"⚠️ {exc}", reply_markup=back_to_admin_kb())
        return
    except Exception as exc:
        await safe_edit_or_send(
            callback,
            f"❌ Error: <code>{html.escape(str(exc))}</code>",
            reply_markup=back_to_admin_kb(),
        )
        return

    delivery_link = prov.get_delivery_link(sub)
    if user.get("telegram_id"):
        try:
            await bot.send_message(
                chat_id=user["telegram_id"],
                text=(
                    f"✅ <b>Admin မှ သင့်အတွက် VPN Key အသစ် ({html.escape(label)}) ထုတ်ပေးလိုက်ပါပြီ!</b>\n"
                    f"📦 Plan: <b>{html.escape(plan['name'])}</b> ({int(plan['data_gb'])} GB)\n"
                    f"📅 Expiry: <b>{format_mmt(sub['expires_at'])}</b>\n\n"
                    "🔑 <b>VPN Link:</b>\n"
                    f"<code>{html.escape(delivery_link)}</code>"
                ),
                reply_markup=with_copy_button(delivery_link),
            )
        except Exception:
            pass

    text = (
        f"✅ <b>Key အသစ် ({html.escape(label)}) ထုတ်ပြီးပါပြီ!</b>\n\n"
        "🔑 <b>Link:</b>\n"
        f"<code>{html.escape(delivery_link)}</code>"
    )
    await safe_edit_or_send(
        callback,
        text,
        reply_markup=with_copy_button(
            delivery_link, admin_key_detail_kb(sub["id"], user_id, sub["status"])
        ),
    )


# -------------------- Per-Key View, Renew, Link, Revoke --------------------

@router.callback_query(F.data.startswith("adm:kview:"))
async def cb_key_view(
    callback: CallbackQuery, db: Database, prov: ProvisioningService
) -> None:
    sub_id = int(callback.data.split(":")[2])
    view = await build_key_detail(sub_id, db, prov)
    if not view:
        await callback.answer("Key မတွေ့ပါ။", show_alert=True)
        return
    text, sub = view
    await safe_edit_or_send(
        callback,
        text,
        reply_markup=admin_key_detail_kb(sub["id"], sub["user_id"], sub["status"]),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("adm:krenew_off:"))
async def cb_key_renew_offline(callback: CallbackQuery, db: Database) -> None:
    sub_id = int(callback.data.split(":")[2])
    plans = await db.get_active_plans()
    await safe_edit_or_send(
        callback,
        f"🔄 <b>Key #{sub_id} — သက်တမ်းတိုးရန် (Offline Paid)</b>",
        reply_markup=plan_select_kb(
            plans,
            callback_prefix=f"adm:krenew_do:offline:{sub_id}",
            show_vip_free=True,
            vip_free_callback=f"adm:krenew_vip:{sub_id}",
        ),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("adm:krenew_wal:"))
async def cb_key_renew_wallet(callback: CallbackQuery, db: Database) -> None:
    sub_id = int(callback.data.split(":")[2])
    plans = await db.get_active_plans()
    await safe_edit_or_send(
        callback,
        f"💳 <b>Key #{sub_id} — သက်တမ်းတိုးရန် (Wallet မှဖြတ်)</b>",
        reply_markup=plan_select_kb(
            plans,
            callback_prefix=f"adm:krenew_do:wallet:{sub_id}",
            show_vip_free=True,
            vip_free_callback=f"adm:krenew_vip:{sub_id}",
        ),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("adm:krenew_do:"))
async def cb_key_renew_execute(
    callback: CallbackQuery,
    db: Database,
    prov: ProvisioningService,
    bot: Bot,
) -> None:
    parts = callback.data.split(":")
    mode = parts[2]
    sub_id = int(parts[3])
    plan_id = int(parts[4])

    plan = await db.get_plan_by_id(plan_id)
    if not plan:
        await callback.answer("Plan မတွေ့ပါ။", show_alert=True)
        return

    await callback.answer("သက်တမ်းတိုးပြီး Sync လုပ်နေပါသည်...")

    try:
        updated = await prov.renew_subscription(
            sub_id=sub_id, plan=plan, payment_mode=mode, performed_by="admin"
        )
    except ValueError as exc:
        await callback.message.answer(f"⚠️ {exc}", reply_markup=back_to_admin_kb())
        return
    except Exception as exc:
        await safe_edit_or_send(
            callback,
            f"❌ Error: <code>{html.escape(str(exc))}</code>",
            reply_markup=back_to_admin_kb(),
        )
        return

    user = await db.get_user_by_id(updated["user_id"])
    label = updated.get("key_label") or f"Key #{updated['id']}"
    delivery_link = prov.get_delivery_link(updated)
    if user and user.get("telegram_id"):
        try:
            await bot.send_message(
                chat_id=user["telegram_id"],
                text=(
                    f"✅ <b>Admin မှ သင့် VPN Key ({html.escape(label)}) ကို သက်တမ်းတိုးပေးလိုက်ပါပြီ!</b>\n"
                    f"📦 Plan: <b>{html.escape(plan['name'])}</b> ({int(plan['data_gb'])} GB)\n"
                    f"📅 သက်တမ်းကုန်ရက်: <b>{format_mmt(updated['expires_at'])}</b>\n\n"
                    "🔑 <b>VPN Link (ရှိပြီးသားအတိုင်း ဆက်သုံးနိုင်ပါသည်):</b>\n"
                    f"<code>{html.escape(delivery_link)}</code>"
                ),
                reply_markup=with_copy_button(delivery_link),
            )
        except Exception:
            pass

    view = await build_key_detail(sub_id, db, prov)
    if view:
        text, sub = view
        await safe_edit_or_send(
            callback,
            f"✅ <b>သက်တမ်းတိုးပြီးပါပြီ!</b>\n\n{text}",
            reply_markup=with_copy_button(
                delivery_link,
                admin_key_detail_kb(sub["id"], sub["user_id"], sub["status"]),
            ),
        )


@router.callback_query(F.data.startswith("adm:klink:"))
async def cb_key_link(
    callback: CallbackQuery, db: Database, prov: ProvisioningService
) -> None:
    sub_id = int(callback.data.split(":")[2])
    sub = await db.get_subscription_by_id(sub_id)
    if not sub:
        await callback.answer("Key မတွေ့ပါ။", show_alert=True)
        return

    delivery_link = prov.get_delivery_link(sub)
    dyn_url = prov.build_dynamic_url(sub.get("dynamic_slug"), sub.get("key_label"))
    text = (
        f"🔑 <b>Key #{sub['id']} — {html.escape(sub.get('key_label') or 'Default')}</b>\n"
        f"Status: <b>{sub['status'].upper()}</b>\n\n"
        f"<b>Dynamic Key Link (Cloudflare):</b>\n<code>{html.escape(dyn_url or '-')}</code>\n\n"
        f"<b>Raw Outline Key:</b>\n<code>{html.escape(sub['access_url'])}</code>"
    )
    await callback.message.answer(text, reply_markup=with_copy_button(delivery_link))
    await callback.answer()


@router.callback_query(F.data.startswith("adm:ksuspend:"))
async def cb_key_suspend(
    callback: CallbackQuery, db: Database, prov: ProvisioningService
) -> None:
    sub_id = int(callback.data.split(":")[2])
    sub = await db.get_subscription_by_id(sub_id)
    if not sub:
        await callback.answer("Key မတွေ့ပါ။", show_alert=True)
        return

    await callback.answer("Key ခေတ္တပိတ်နေပါသည်...")
    try:
        await prov.suspend_subscription(sub)
    except Exception as exc:
        msg = str(exc).strip() or type(exc).__name__
        await safe_edit_or_send(
            callback,
            f"❌ Suspend Error: <code>{html.escape(msg)}</code>",
            reply_markup=admin_key_detail_kb(sub_id, sub["user_id"], sub["status"]),
        )
        return

    view = await build_key_detail(sub_id, db, prov)
    if view:
        text, updated = view
        await safe_edit_or_send(
            callback,
            f"⏸ <b>Key #{sub_id} ကို ခေတ္တပိတ်လိုက်ပါပြီ (Suspended)။</b>\n\n{text}",
            reply_markup=admin_key_detail_kb(updated["id"], updated["user_id"], updated["status"]),
        )


@router.callback_query(F.data.startswith("adm:kresume:"))
async def cb_key_resume(
    callback: CallbackQuery, db: Database, prov: ProvisioningService
) -> None:
    sub_id = int(callback.data.split(":")[2])
    sub = await db.get_subscription_by_id(sub_id)
    if not sub:
        await callback.answer("Key မတွေ့ပါ။", show_alert=True)
        return

    await callback.answer("Key ပြန်ဖွင့်နေပါသည်...")
    try:
        await prov.resume_subscription(sub)
    except Exception as exc:
        msg = str(exc).strip() or type(exc).__name__
        await safe_edit_or_send(
            callback,
            f"⚠️ Resume Error: <code>{html.escape(msg)}</code>",
            reply_markup=admin_key_detail_kb(sub_id, sub["user_id"], sub["status"]),
        )
        return

    view = await build_key_detail(sub_id, db, prov)
    if view:
        text, updated = view
        await safe_edit_or_send(
            callback,
            f"▶️ <b>Key #{sub_id} ကို ပြန်ဖွင့်ပေးလိုက်ပါပြီ (Active)။</b>\n\n{text}",
            reply_markup=admin_key_detail_kb(updated["id"], updated["user_id"], updated["status"]),
        )


@router.callback_query(F.data.startswith("adm:kdelete:"))
async def cb_key_delete_prompt(callback: CallbackQuery) -> None:
    sub_id = int(callback.data.split(":")[2])
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="⚠️ သေချာပါသည် — Key အပြီးဖျက်မည်",
                    callback_data=f"adm:kdelete_ok:{sub_id}",
                )
            ],
            [InlineKeyboardButton(text="⬅️ ပြန်သွားရန်", callback_data=f"adm:kview:{sub_id}")],
        ]
    )
    await safe_edit_or_send(
        callback,
        f"⚠️ <b>Key #{sub_id} ကို Outline Server နှင့် Bot စာရင်းမှ အပြီးတိုင် ဖျက်သိမ်းရန် (Revoke) သေချာပါသလား?</b>",
        reply_markup=kb,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("adm:kdelete_ok:"))
async def cb_key_delete_execute(
    callback: CallbackQuery, db: Database, prov: ProvisioningService
) -> None:
    sub_id = int(callback.data.split(":")[2])
    sub = await db.get_subscription_by_id(sub_id)
    if not sub:
        await callback.answer("Key မတွေ့ပါ။", show_alert=True)
        return

    await callback.answer("Key ကို ဖျက်သိမ်းနေပါသည်...")
    try:
        await prov.revoke_subscription(sub, delete_record=True)
    except Exception as exc:
        msg = str(exc).strip() or type(exc).__name__
        await safe_edit_or_send(
            callback,
            f"❌ Revoke Error: <code>{html.escape(msg)}</code>",
            reply_markup=admin_key_detail_kb(sub_id, sub["user_id"], sub["status"]),
        )
        return

    view = await build_user_overview(sub["user_id"], db)
    if view:
        text, subs, source = view
        await safe_edit_or_send(
            callback,
            f"🗑️ <b>Key #{sub_id} ကို အပြီးတိုင် ဖျက်သိမ်းပြီးပါပြီ။</b>\n\n{text}",
            reply_markup=user_detail_kb(sub["user_id"], subs, source=source),
        )


@router.callback_query(F.data.startswith("adm:udel:"))
async def cb_offline_user_delete_prompt(callback: CallbackQuery, db: Database) -> None:
    user_id = int(callback.data.split(":")[2])
    user = await db.get_user_by_id(user_id)
    if not user or user["source"] != "offline":
        await callback.answer("Offline User မတွေ့ပါ။", show_alert=True)
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="⚠️ သေချာပါသည် — Offline User ဖျက်မည်",
                    callback_data=f"adm:udel_ok:{user_id}",
                )
            ],
            [InlineKeyboardButton(text="⬅️ ပြန်သွားရန်", callback_data=f"adm:uview:{user_id}")],
        ]
    )
    await safe_edit_or_send(
        callback,
        f"⚠️ <b>Offline User #{user_id} ({html.escape(user['display_name'])}) နှင့် ၎င်း၏ Key အားလုံးကို ဖျက်ပစ်ရန် သေချာပါသလား?</b>",
        reply_markup=kb,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("adm:udel_ok:"))
async def cb_offline_user_delete_execute(
    callback: CallbackQuery, db: Database, prov: ProvisioningService
) -> None:
    user_id = int(callback.data.split(":")[2])
    user = await db.get_user_by_id(user_id)
    if not user or user["source"] != "offline":
        await callback.answer("Offline User မတွေ့ပါ။", show_alert=True)
        return

    await callback.answer("Offline User ဖျက်နေပါသည်...")
    try:
        await prov.delete_offline_user(user_id)
    except Exception as exc:
        msg = str(exc).strip() or type(exc).__name__
        await safe_edit_or_send(
            callback,
            f"❌ Delete User Error: <code>{html.escape(msg)}</code>",
            reply_markup=back_to_admin_kb(),
        )
        return

    await safe_edit_or_send(
        callback,
        f"🗑️ <b>Offline User #{user_id} ({html.escape(user['display_name'])}) ကို ဖျက်သိမ်းပြီးပါပြီ။</b>",
        reply_markup=user_filter_kb(),
    )


# -------------------- Manual Wallet Adjust (+/-) --------------------

@router.callback_query(F.data.startswith("adm:uwallet:"))
async def cb_wallet_adjust_start(callback: CallbackQuery, state: FSMContext) -> None:
    user_id = int(callback.data.split(":")[2])
    await state.update_data(target_user_id=user_id)
    await state.set_state(WalletAdjustState.waiting_amount)
    await safe_edit_or_send(
        callback,
        f"💰 <b>User #{user_id} Wallet ငွေထည့် / နုတ်ခြင်း</b>\n\n"
        "ပမာဏကို ရိုက်ပို့ပါ -\n"
        "• ငွေထည့်ရန်: <code>5000</code>\n"
        "• ငွေနုတ်ရန်: <code>-2000</code>",
        reply_markup=cancel_admin_kb(),
    )
    await callback.answer()


@router.message(WalletAdjustState.waiting_amount)
async def msg_wallet_adjust_confirm(
    message: Message,
    state: FSMContext,
    db: Database,
    bot: Bot,
) -> None:
    raw = (message.text or "").replace(",", "").strip()
    try:
        amount = int(raw)
        if amount == 0:
            raise ValueError("Zero amount")
    except ValueError:
        await message.answer(
            "⚠️ ဂဏန်းအမှန် ရိုက်ထည့်ပေးပါ (ဥပမာ- 5000 သို့မဟုတ် -2000)",
            reply_markup=cancel_admin_kb(),
        )
        return

    data = await state.get_data()
    user_id = data["target_user_id"]
    await state.clear()

    try:
        new_balance = await db.adjust_balance(
            user_id=user_id,
            amount_mmk=amount,
            tx_type="admin_adjust",
            description="Manual adjustment by Admin",
        )
    except ValueError as exc:
        await message.answer(f"❌ {exc}", reply_markup=back_to_admin_kb())
        return

    user = await db.get_user_by_id(user_id)
    if user and user.get("telegram_id"):
        sign = "+" if amount > 0 else ""
        try:
            await bot.send_message(
                chat_id=user["telegram_id"],
                text=(
                    f"💰 <b>Admin မှ သင့် Wallet ကို ပြင်ဆင်ပေးလိုက်ပါပြီ</b>\n"
                    f"• ပမာဏ: <b>{sign}{amount:,} MMK</b>\n"
                    f"• လက်ရှိ Wallet လက်ကျန်: <b>{new_balance:,} MMK</b>"
                ),
            )
        except Exception:
            pass

    view = await build_user_overview(user_id, db)
    if view:
        text, subs, source = view
        await message.answer(
            f"✅ Wallet ပြင်ဆင်ပြီးပါပြီ။\n\n{text}",
            reply_markup=user_detail_kb(user_id, subs, source=source),
        )


# -------------------- Edit User Name & Key Label --------------------

@router.callback_query(F.data.startswith("adm:uedit_name:"))
async def cb_edit_user_name_start(callback: CallbackQuery, state: FSMContext, db: Database) -> None:
    user_id = int(callback.data.split(":")[2])
    user = await db.get_user_by_id(user_id)
    if not user:
        await callback.answer("User မတွေ့ပါ။", show_alert=True)
        return
    await state.update_data(edit_name_user_id=user_id)
    await state.set_state(EditUserNameState.waiting_name)
    await safe_edit_or_send(
        callback,
        f"✏️ <b>User #{user_id} နာမည်ပြင်ဆင်ခြင်း</b>\n"
        f"လက်ရှိနာမည်: <b>{html.escape(user['display_name'])}</b>\n\n"
        "နာမည်အသစ် ရိုက်ပို့ပေးပါ -",
        reply_markup=cancel_admin_kb(),
    )
    await callback.answer()


@router.message(EditUserNameState.waiting_name)
async def msg_edit_user_name_save(
    message: Message, state: FSMContext, db: Database
) -> None:
    new_name = (message.text or "").strip()
    if len(new_name) < 2 or len(new_name) > 50:
        await message.answer(
            "⚠️ နာမည်ကို စာလုံး ၂ လုံးမှ ၅၀ လုံးအတွင်း ရိုက်ပေးပါ။",
            reply_markup=cancel_admin_kb(),
        )
        return

    data = await state.get_data()
    user_id = data["edit_name_user_id"]
    await state.clear()

    await db.update_user_display_name(user_id, new_name)
    view = await build_user_overview(user_id, db)
    if view:
        text, subs, source = view
        await message.answer(
            f"✅ User နာမည်ကို <b>{html.escape(new_name)}</b> သို့ ပြင်ဆင်ပြီးပါပြီ။\n\n{text}",
            reply_markup=user_detail_kb(user_id, subs, source=source),
        )


@router.callback_query(F.data.startswith("adm:kedit_label:"))
async def cb_edit_key_label_start(callback: CallbackQuery, state: FSMContext, db: Database) -> None:
    sub_id = int(callback.data.split(":")[2])
    sub = await db.get_subscription_by_id(sub_id)
    if not sub:
        await callback.answer("Key မတွေ့ပါ။", show_alert=True)
        return
    current_label = sub.get("key_label") or f"Key #{sub_id}"
    await state.update_data(edit_label_sub_id=sub_id)
    await state.set_state(EditKeyLabelState.waiting_label)
    await safe_edit_or_send(
        callback,
        f"✏️ <b>Key #{sub_id} Label ပြင်ဆင်ခြင်း</b>\n"
        f"လက်ရှိ Label: <b>{html.escape(current_label)}</b>\n\n"
        "Key Label အသစ် ရိုက်ပို့ပေးပါ -",
        reply_markup=cancel_admin_kb(),
    )
    await callback.answer()


@router.message(EditKeyLabelState.waiting_label)
async def msg_edit_key_label_save(
    message: Message, state: FSMContext, db: Database, prov: ProvisioningService
) -> None:
    new_label = (message.text or "").strip()
    if len(new_label) < 2 or len(new_label) > 40:
        await message.answer(
            "⚠️ Key Label ကို စာလုံး ၂ လုံးမှ ၄၀ လုံးအတွင်း ရိုက်ပေးပါ။",
            reply_markup=cancel_admin_kb(),
        )
        return

    data = await state.get_data()
    sub_id = data["edit_label_sub_id"]
    await state.clear()

    sub = await db.get_subscription_by_id(sub_id)
    if not sub:
        await message.answer("⚠️ Key မတွေ့ပါ။", reply_markup=back_to_admin_kb())
        return

    await db.update_subscription(sub_id, key_label=new_label)
    try:
        await prov.outline.rename_key(
            str(sub["outline_key_id"]), f"{new_label} (U#{sub['user_id']})"
        )
    except Exception:
        pass

    view = await build_key_detail(sub_id, db, prov)
    if view:
        text, updated = view
        await message.answer(
            f"✅ Key Label ကို <b>{html.escape(new_label)}</b> သို့ ပြင်ဆင်ပြီးပါပြီ။\n\n{text}",
            reply_markup=admin_key_detail_kb(updated["id"], updated["user_id"], updated["status"]),
        )

