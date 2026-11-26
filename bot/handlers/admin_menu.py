from __future__ import annotations

import asyncio
import html
from datetime import datetime, timezone
from pathlib import Path

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, FSInputFile, Message

from bot.keyboards.admin_kb import (
    admin_logs_kb,
    admin_main_kb,
    admin_settings_kb,
    back_to_admin_kb,
    broadcast_target_kb,
    cancel_admin_kb,
    cancel_plan_edit_kb,
    plan_delete_confirm_kb,
    plan_detail_kb,
    plans_manage_kb,
)
from bot.states.admin_states import (
    AddPlanState,
    BroadcastState,
    EditPlanState,
    EditSettingState,
)
from config import BASE_DIR, CF_SYNC_ENABLED, DB_PATH, OUTLINE_PREFIX
from database.db import Database, MMT_TZ
from services.cloudflare_sync import CloudflareSyncService
from services.outline_api import OutlineClient
from services.provisioning import format_mmt

router = Router(name="admin_menu")

SETTING_LABELS: dict[str, str] = {
    "kpay_number": "KBZPay ဖုန်းနံပါတ်",
    "kpay_name": "KBZPay အကောင့်နာမည်",
    "wavepay_number": "WavePay ဖုန်းနံပါတ်",
    "wavepay_name": "WavePay အကောင့်နာမည်",
    "contact_fb": "Contact Admin (FB) Link (https://...)",
    "contact_tg": "Contact Admin (TG) Link (https://t.me/...)",
    "trial_days": "Free Trial ရက်အရေအတွက် (ဂဏန်း)",
    "trial_gb": "Free Trial Data ပမာဏ GB (ဂဏန်း)",
}


async def safe_edit_or_send(
    callback: CallbackQuery, text: str, reply_markup=None
) -> None:
    try:
        await callback.message.edit_text(text, reply_markup=reply_markup)
    except TelegramBadRequest:
        await callback.message.answer(text, reply_markup=reply_markup)


async def render_dashboard(db: Database) -> tuple[str, int]:
    stats = await db.get_dashboard_stats()
    cf_badge = "🟢 ON" if CF_SYNC_ENABLED else "⚪ OFF"
    prefix_badge = "🟢 ON" if OUTLINE_PREFIX else "⚪ OFF"
    text = (
        "🛠 <b>Admin Control Panel</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"👥 Active Keys: <b>{stats['active_total']}</b> "
        f"(TG: {stats['active_tg']} | Offline: {stats['active_off']})\n"
        f"👤 Total Users: <b>{stats['total_users']}</b>\n"
        f"⏳ ၃ ရက်အတွင်း ကုန်မည့် Key: <b>{stats['expiring_3d']}</b>\n"
        f"💳 Pending Top-ups: <b>{stats['pending_topups']}</b>\n"
        f"💰 ယနေ့ ဝင်ငွေ: <b>{stats['today_revenue']:,} MMK</b>\n"
        f"📅 ယခုလ ဝင်ငွေ: <b>{stats['month_revenue']:,} MMK</b>\n"
        f"☁️ Cloudflare Sync: <b>{cf_badge}</b> | Transport Prefix: <b>{prefix_badge}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━"
    )
    return text, stats["pending_topups"]


@router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext, db: Database) -> None:
    await state.clear()
    text, pending = await render_dashboard(db)
    await message.answer(text, reply_markup=admin_main_kb(pending))


@router.callback_query(F.data == "adm:menu")
async def cb_admin_menu(callback: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.clear()
    text, pending = await render_dashboard(db)
    await safe_edit_or_send(callback, text, reply_markup=admin_main_kb(pending))
    await callback.answer()


@router.callback_query(F.data == "adm:cancel")
async def cb_admin_cancel(callback: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.clear()
    text, pending = await render_dashboard(db)
    await safe_edit_or_send(
        callback,
        f"❌ လုပ်ဆောင်ချက်ကို ပယ်ဖျက်လိုက်ပါပြီ။\n\n{text}",
        reply_markup=admin_main_kb(pending),
    )
    await callback.answer()


# -------------------- Manual Cloudflare Sync --------------------

@router.callback_query(F.data == "adm:cf_sync")
async def cb_admin_cf_sync(
    callback: CallbackQuery, cf_sync: CloudflareSyncService
) -> None:
    await callback.answer("Cloudflare Pages သို့ Sync လုပ်နေပါသည်...")
    ok, msg = await cf_sync.sync_all()
    icon = "✅" if ok else "❌"

    if OUTLINE_PREFIX:
        prefix_desc = f"🟢 ON (<code>{html.escape(repr(OUTLINE_PREFIX))}</code>)"
    else:
        prefix_desc = "⚪ OFF (Transport Prefix မသုံးထားပါ)"

    text = (
        f"{icon} <b>Cloudflare Pages Dynamic Key Sync</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"📡 Transport Prefix အခြေအနေ: <b>{prefix_desc}</b>\n"
        f"📝 Sync ရလဒ်: <code>{html.escape(msg)}</code>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "💡 <i>Key အသစ်ထုတ်စရာမလိုဘဲ Dynamic Key (ssconf://) JSON အားလုံးကို "
        "Cloudflare ပေါ်တွင် ချက်ချင်း အသစ်ပြန်တင်ပြီး ဖြစ်ပါသည်။</i>"
    )
    await safe_edit_or_send(
        callback,
        text,
        reply_markup=back_to_admin_kb(),
    )


# -------------------- Revenue & Server Stats --------------------

@router.callback_query(F.data == "adm:stats")
async def cb_admin_stats(
    callback: CallbackQuery, db: Database, outline: OutlineClient
) -> None:
    stats = await db.get_dashboard_stats()
    try:
        server_info = await outline.get_server_info()
        keys = await outline.list_keys()
        metrics = await outline.get_transfer_metrics()
        total_gb = round(sum(metrics.values()) / (1024 ** 3), 2)
        server_name = html.escape(str(server_info.get("name", "Outline Server")))

        key_names = {str(k["id"]): k.get("name") or f"Key #{k['id']}" for k in keys}
        top_keys = sorted(metrics.items(), key=lambda x: x[1], reverse=True)[:5]
        top_lines = []
        for idx, (kid, b_used) in enumerate(top_keys, start=1):
            gb_used = round(b_used / (1024 ** 3), 2)
            kname = html.escape(key_names.get(str(kid), f"Key #{kid}"))
            top_lines.append(f"{idx}. {kname}: <b>{gb_used} GB</b>")
        top_text = "\n".join(top_lines) if top_lines else "No transfer data yet."

        server_block = (
            f"🖥 Server: <b>{server_name}</b>\n"
            f"🔑 Total Outline Keys: <b>{len(keys)}</b>\n"
            f"📡 30-Day Server Traffic: <b>{total_gb} GB</b>\n\n"
            f"🔥 <b>Top 5 Bandwidth Usage:</b>\n{top_text}"
        )
    except Exception as exc:
        server_block = f"⚠️ Outline API error: <code>{html.escape(str(exc))}</code>"

    text = (
        "📊 <b>ဝင်ငွေ & Server အခြေအနေ</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"💰 ယနေ့ ဝင်ငွေ: <b>{stats['today_revenue']:,} MMK</b>\n"
        f"📅 ယခုလ ဝင်ငွေ: <b>{stats['month_revenue']:,} MMK</b>\n"
        f"👥 Active Keys: <b>{stats['active_total']}</b> "
        f"(TG: {stats['active_tg']} | Offline: {stats['active_off']})\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"{server_block}"
    )
    await safe_edit_or_send(callback, text, reply_markup=back_to_admin_kb())
    await callback.answer()


# -------------------- Payment & Bot Settings --------------------

async def render_settings_text(db: Database) -> str:
    s = await db.get_all_settings()
    prefix_desc = (
        f"🟢 ON (<code>{html.escape(repr(OUTLINE_PREFIX))}</code>)"
        if OUTLINE_PREFIX
        else "⚪ OFF"
    )
    return (
        "⚙️ <b>Payment & Bot Settings</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"💙 <b>KBZPay:</b> <code>{html.escape(s['kpay_number'])}</code> "
        f"({html.escape(s['kpay_name'])})\n"
        f"💛 <b>WavePay:</b> <code>{html.escape(s['wavepay_number'])}</code> "
        f"({html.escape(s['wavepay_name'])})\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🌐 <b>FB Link:</b> {html.escape(s['contact_fb'])}\n"
        f"✈️ <b>TG Link:</b> {html.escape(s['contact_tg'])}\n"
        f"🎁 <b>Free Trial:</b> {html.escape(s['trial_days'])} Days / {html.escape(s['trial_gb'])} GB\n"
        f"📡 <b>Transport Prefix:</b> {prefix_desc}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "ပြင်ဆင်လိုသည့် ခလုတ်ကို နှိပ်ပါ -"
    )


@router.callback_query(F.data == "adm:settings")
async def cb_admin_settings(callback: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.clear()
    text = await render_settings_text(db)
    await safe_edit_or_send(callback, text, reply_markup=admin_settings_kb())
    await callback.answer()


@router.callback_query(F.data.startswith("adm:set_edit:"))
async def cb_setting_edit_start(callback: CallbackQuery, state: FSMContext) -> None:
    key = callback.data.split(":")[2]
    label = SETTING_LABELS.get(key, key)
    await state.update_data(setting_key=key)
    await state.set_state(EditSettingState.waiting_value)
    await safe_edit_or_send(
        callback,
        f"✏️ <b>{html.escape(label)}</b> အသစ်ကို ရိုက်ပို့ပေးပါ -",
        reply_markup=cancel_admin_kb(),
    )
    await callback.answer()


@router.message(EditSettingState.waiting_value)
async def msg_setting_edit_save(
    message: Message, state: FSMContext, db: Database
) -> None:
    data = await state.get_data()
    key = data["setting_key"]
    val = (message.text or "").strip()

    if key in ("trial_days", "trial_gb"):
        try:
            num = float(val)
            if num <= 0:
                raise ValueError
            if key == "trial_days":
                val = str(int(num))
        except ValueError:
            await message.answer(
                "⚠️ ဂဏန်းအမှန် ရိုက်ထည့်ပေးပါ။", reply_markup=cancel_admin_kb()
            )
            return
    elif key in ("contact_fb", "contact_tg"):
        if not val.startswith(("http://", "https://")):
            await message.answer(
                "⚠️ Link သည် <code>https://</code> ဖြင့် စတင်ရပါမည်။",
                reply_markup=cancel_admin_kb(),
            )
            return
    elif not val:
        await message.answer("⚠️ တန်ဖိုး ရိုက်ထည့်ပေးပါ။", reply_markup=cancel_admin_kb())
        return

    await db.set_setting(key, val)
    await state.clear()
    text = await render_settings_text(db)
    await message.answer(
        f"✅ Setting ပြင်ဆင်ပြီးပါပြီ။\n\n{text}", reply_markup=admin_settings_kb()
    )


# -------------------- Financial & Renewal Logs --------------------

@router.callback_query(F.data == "adm:logs")
async def cb_admin_logs_menu(callback: CallbackQuery) -> None:
    await safe_edit_or_send(
        callback,
        "📜 <b>ငွေသွင်း နှင့် Renewal မှတ်တမ်းများ</b>\n\nကြည့်ရှုလိုသည့် မှတ်တမ်းကို ရွေးချယ်ပါ -",
        reply_markup=admin_logs_kb(),
    )
    await callback.answer()


@router.callback_query(F.data == "adm:logs_tx")
async def cb_admin_logs_tx(callback: CallbackQuery, db: Database) -> None:
    rows = await db.get_recent_transactions(limit=15)
    if not rows:
        text = "💵 <b>ငွေသွင်း/ငွေထွက် မှတ်တမ်း</b>\n\nမှတ်တမ်း မရှိသေးပါ။"
    else:
        lines = ["💵 <b>နောက်ဆုံး ငွေသွင်း/ငွေထွက် မှတ်တမ်း (၁၅ ခု)</b>\n"]
        for r in rows:
            sign = "+" if r["amount_mmk"] >= 0 else ""
            bal_str = f" (Bal: {r['balance_after']:,})" if r["balance_after"] is not None else ""
            lines.append(
                f"• <b>#{r['id']}</b> {html.escape(r['display_name'])} | "
                f"<code>{r['type']}</code> | <b>{sign}{r['amount_mmk']:,} MMK</b>{bal_str}\n"
                f"  <i>{html.escape(r['description'] or '-')} • {format_mmt(r['created_at'])}</i>"
            )
        text = "\n".join(lines)
    await safe_edit_or_send(callback, text, reply_markup=admin_logs_kb())
    await callback.answer()


@router.callback_query(F.data == "adm:logs_renew")
async def cb_admin_logs_renew(callback: CallbackQuery, db: Database) -> None:
    rows = await db.get_recent_renewals(limit=15)
    if not rows:
        text = "🔄 <b>Renewal မှတ်တမ်း</b>\n\nမှတ်တမ်း မရှိသေးပါ။"
    else:
        lines = ["🔄 <b>နောက်ဆုံး Key ထုတ်/သက်တမ်းတိုး မှတ်တမ်း (၁၅ ခု)</b>\n"]
        for r in rows:
            klabel = f" [{html.escape(r['key_label'])}]" if r.get("key_label") else ""
            lines.append(
                f"• <b>#{r['id']}</b> {html.escape(r['display_name'])}{klabel} "
                f"[<code>{r['action'].upper()}</code>/{r['payment_mode']}]\n"
                f"  {html.escape(r['plan_name'])} ({r['amount_mmk']:,} MMK) ➔ Exp: <b>{format_mmt(r['new_expires_at'])}</b>"
            )
        text = "\n".join(lines)
    await safe_edit_or_send(callback, text, reply_markup=admin_logs_kb())
    await callback.answer()


# -------------------- Plans Management --------------------

def format_plan_detail_text(plan: dict[str, Any]) -> str:
    """Format Burmese text for a specific plan's details and settings."""
    status_icon = "✅ ဖွင့်ထားသည် (Active)" if plan["is_active"] == 1 else "⛔ ပိတ်ထားသည် (Hidden)"
    return (
        f"📦 <b>Plan အသေးစိတ် & ပြင်ဆင်ရန် (#{plan['id']})</b>\n\n"
        f"• Plan အမည်: <b>{html.escape(plan['name'])}</b>\n"
        f"• Data ပမာဏ: <b>{int(plan['data_gb']) if plan['data_gb'].is_integer() else plan['data_gb']} GB</b>\n"
        f"• သက်တမ်း: <b>{plan['duration_days']} ရက်</b>\n"
        f"• စျေးနှုန်း: <b>{plan['price_mmk']:,} MMK</b>\n"
        f"• အခြေအနေ: <b>{status_icon}</b>\n\n"
        "ပြင်ဆင်လိုသည့် အချက်အလက်ကို ရွေးချယ်ပါ -"
    )


@router.callback_query(F.data == "adm:plans")
async def cb_admin_plans(callback: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.clear()
    plans = await db.get_all_plans()
    text = (
        "📦 <b>VPN Plans စီမံခန့်ခွဲမှု</b>\n\n"
        "စျေးနှုန်း သို့မဟုတ် Plan အချက်အလက်များ ပြင်ဆင်ရန် သက်ဆိုင်ရာ Plan ကို နှိပ်ပါ -"
    )
    await safe_edit_or_send(callback, text, reply_markup=plans_manage_kb(plans))
    await callback.answer()


@router.callback_query(F.data.startswith("adm:plan_view:"))
async def cb_plan_view(callback: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.clear()
    plan_id = int(callback.data.split(":")[2])
    plan = await db.get_plan_by_id(plan_id)
    if not plan:
        await callback.answer("Plan မတွေ့ပါ။", show_alert=True)
        return
    text = format_plan_detail_text(plan)
    await safe_edit_or_send(callback, text, reply_markup=plan_detail_kb(plan))
    await callback.answer()


@router.callback_query(F.data.startswith("adm:plan_toggle:"))
async def cb_plan_toggle(callback: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.clear()
    plan_id = int(callback.data.split(":")[2])
    new_state = await db.toggle_plan_active(plan_id)
    if new_state is None:
        await callback.answer("Plan မတွေ့ပါ။", show_alert=True)
        return
    plan = await db.get_plan_by_id(plan_id)
    if not plan:
        await callback.answer("Plan မတွေ့ပါ။", show_alert=True)
        return
    status_msg = "Plan ဖွင့်လိုက်ပါပြီ (Active)" if new_state == 1 else "Plan ပိတ်လိုက်ပါပြီ (Hidden)"
    await callback.answer(status_msg)
    text = format_plan_detail_text(plan)
    await safe_edit_or_send(callback, text, reply_markup=plan_detail_kb(plan))


@router.callback_query(F.data.startswith("adm:plan_edit:"))
async def cb_plan_edit_field(callback: CallbackQuery, state: FSMContext, db: Database) -> None:
    parts = callback.data.split(":")
    plan_id = int(parts[2])
    field = parts[3]  # price, data_gb, duration_days, name

    plan = await db.get_plan_by_id(plan_id)
    if not plan:
        await callback.answer("Plan မတွေ့ပါ။", show_alert=True)
        return

    await state.update_data(edit_plan_id=plan_id, edit_plan_field=field)
    await state.set_state(EditPlanState.waiting_value)

    field_prompts = {
        "price": (
            f"💰 <b>စျေးနှုန်း ပြင်ဆင်ခြင်း</b> ({html.escape(plan['name'])})\n\n"
            f"လက်ရှိ စျေးနှုန်း: <b>{plan['price_mmk']:,} MMK</b>\n\n"
            "စျေးနှုန်းအသစ် (MMK) ကို ဂဏန်းချည်း သီးသန့် ရိုက်ပို့ပေးပါ -\n"
            "<i>(နမူနာ: <code>3500</code>)</i>"
        ),
        "data_gb": (
            f"📊 <b>Data (GB) ပြင်ဆင်ခြင်း</b> ({html.escape(plan['name'])})\n\n"
            f"လက်ရှိ Data ပမာဏ: <b>{int(plan['data_gb']) if plan['data_gb'].is_integer() else plan['data_gb']} GB</b>\n\n"
            "Data ပမာဏအသစ် (GB) ကို ဂဏန်းချည်း သီးသန့် ရိုက်ပို့ပေးပါ -\n"
            "<i>(နမူနာ: <code>150</code>)</i>"
        ),
        "duration_days": (
            f"📅 <b>သက်တမ်း (ရက်) ပြင်ဆင်ခြင်း</b> ({html.escape(plan['name'])})\n\n"
            f"လက်ရှိ သက်တမ်း: <b>{plan['duration_days']} ရက်</b>\n\n"
            "သက်တမ်းအသစ် (ရက်ပေါင်း) ကို ဂဏန်းချည်း သီးသန့် ရိုက်ပို့ပေးပါ -\n"
            "<i>(နမူနာ: <code>30</code>)</i>"
        ),
        "name": (
            f"✏️ <b>Plan အမည် ပြင်ဆင်ခြင်း</b>\n\n"
            f"လက်ရှိ အမည်: <b>{html.escape(plan['name'])}</b>\n\n"
            "Plan အမည်အသစ်ကို ရိုက်ပို့ပေးပါ -\n"
            "<i>(နမူနာ: <code>Standard 120GB (1 Month)</code>)</i>"
        ),
    }

    prompt_text = field_prompts.get(field, "တန်ဖိုးအသစ် ရိုက်ထည့်ပေးပါ -")
    await safe_edit_or_send(callback, prompt_text, reply_markup=cancel_plan_edit_kb(plan_id))
    await callback.answer()


@router.message(EditPlanState.waiting_value)
async def msg_plan_edit_save(
    message: Message, state: FSMContext, db: Database
) -> None:
    data = await state.get_data()
    plan_id = data.get("edit_plan_id")
    field = data.get("edit_plan_field")
    if not plan_id or not field:
        await state.clear()
        return

    raw_val = (message.text or "").strip()
    update_kwargs: dict[str, Any] = {}
    success_desc = ""

    if field == "price":
        try:
            val = int(raw_val.replace(",", ""))
            if val < 0:
                raise ValueError
            update_kwargs["price_mmk"] = val
            success_desc = f"စျေးနှုန်းကို <b>{val:,} MMK</b> သို့"
        except ValueError:
            await message.answer(
                "⚠️ စျေးနှုန်းကို ဂဏန်းအမှန် (၀ သို့မဟုတ် အပေါင်းဂဏန်း) ရိုက်ထည့်ပေးပါ။",
                reply_markup=cancel_plan_edit_kb(plan_id),
            )
            return

    elif field == "data_gb":
        try:
            val = float(raw_val)
            if val <= 0:
                raise ValueError
            update_kwargs["data_gb"] = val
            val_str = int(val) if val.is_integer() else val
            success_desc = f"Data ပမာဏကို <b>{val_str} GB</b> သို့"
        except ValueError:
            await message.answer(
                "⚠️ Data (GB) ကို ၀ ထက်ကြီးသော ဂဏန်းအမှန် ရိုက်ထည့်ပေးပါ။",
                reply_markup=cancel_plan_edit_kb(plan_id),
            )
            return

    elif field == "duration_days":
        try:
            val = int(raw_val)
            if val <= 0:
                raise ValueError
            update_kwargs["duration_days"] = val
            success_desc = f"သက်တမ်းကို <b>{val} ရက်</b> သို့"
        except ValueError:
            await message.answer(
                "⚠️ သက်တမ်း (ရက်) ကို ၀ ထက်ကြီးသော ကိန်းပြည့်ဂဏန်း ရိုက်ထည့်ပေးပါ။",
                reply_markup=cancel_plan_edit_kb(plan_id),
            )
            return

    elif field == "name":
        if not raw_val:
            await message.answer(
                "⚠️ Plan အမည် အလွတ်မဖြစ်ရပါ။ ပြန်လည်ရိုက်ထည့်ပေးပါ။",
                reply_markup=cancel_plan_edit_kb(plan_id),
            )
            return
        update_kwargs["name"] = raw_val
        success_desc = f"Plan အမည်ကို <b>{html.escape(raw_val)}</b> သို့"

    await db.update_plan(plan_id, **update_kwargs)
    await state.clear()

    plan = await db.get_plan_by_id(plan_id)
    if not plan:
        await message.answer("✅ ပြင်ဆင်ပြီးပါပြီ။", reply_markup=back_to_admin_kb())
        return

    text = (
        f"✅ Plan #{plan_id} ၏ {success_desc} အောင်မြင်စွာ ပြင်ဆင်လိုက်ပါပြီ။\n\n"
        + format_plan_detail_text(plan)
    )
    await message.answer(text, reply_markup=plan_detail_kb(plan))


@router.callback_query(F.data.startswith("adm:plan_del_ask:"))
async def cb_plan_del_ask(callback: CallbackQuery, db: Database) -> None:
    plan_id = int(callback.data.split(":")[2])
    plan = await db.get_plan_by_id(plan_id)
    if not plan:
        await callback.answer("Plan မတွေ့ပါ။", show_alert=True)
        return
    text = (
        f"⚠️ <b>Plan ဖျက်ရန် သေချာပါသလား?</b>\n\n"
        f"• Plan: <b>{html.escape(plan['name'])}</b> ({int(plan['data_gb'])}GB / {plan['price_mmk']:,} MMK)\n\n"
        "<i>မှတ်ချက် - ဤ Plan အား ဖျက်လိုက်ပါက User များ ဝယ်ယူ/သက်တမ်းတိုးစာရင်းတွင် ပေါ်တော့မည် မဟုတ်ပါ။ "
        "လက်ရှိ သုံးစွဲနေသော Customer များ၏ key များကိုမူ ထိခိုက်မည် မဟုတ်ပါ။</i>"
    )
    await safe_edit_or_send(callback, text, reply_markup=plan_delete_confirm_kb(plan_id))
    await callback.answer()


@router.callback_query(F.data.startswith("adm:plan_del_yes:"))
async def cb_plan_del_yes(callback: CallbackQuery, db: Database) -> None:
    plan_id = int(callback.data.split(":")[2])
    await db.delete_plan(plan_id)
    plans = await db.get_all_plans()
    await callback.answer("Plan ကို ဖျက်လိုက်ပါပြီ။", show_alert=True)
    text = (
        f"🗑️ Plan #{plan_id} ကို အောင်မြင်စွာ ဖျက်လိုက်ပါပြီ။\n\n"
        "📦 <b>VPN Plans စီမံခန့်ခွဲမှု</b>\n\n"
        "စျေးနှုန်း သို့မဟုတ် Plan အချက်အလက်များ ပြင်ဆင်ရန် သက်ဆိုင်ရာ Plan ကို နှိပ်ပါ -"
    )
    await safe_edit_or_send(callback, text, reply_markup=plans_manage_kb(plans))


@router.callback_query(F.data == "adm:plan_add")
async def cb_plan_add(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AddPlanState.waiting_plan_input)
    text = (
        "➕ <b>Plan အသစ် ထည့်သွင်းခြင်း</b>\n\n"
        "အောက်ပါပုံစံအတိုင်း <code>|</code> ခံပြီး ရိုက်ပို့ပေးပါ -\n"
        "<code>Plan Name | Data(GB) | Days | Price(MMK)</code>\n\n"
        "<i>နမူနာ:</i>\n"
        "<code>Family 450GB (1 Month) | 450 | 30 | 8000</code>"
    )
    await safe_edit_or_send(callback, text, reply_markup=cancel_admin_kb())
    await callback.answer()


@router.message(AddPlanState.waiting_plan_input)
async def msg_plan_add_input(
    message: Message, state: FSMContext, db: Database
) -> None:
    raw = (message.text or "").strip()
    parts = [p.strip() for p in raw.split("|")]
    if len(parts) != 4:
        await message.answer(
            "⚠️ Format မှားနေပါတယ်။ <code>Name | GB | Days | Price</code> ပုံစံအတိုင်း ပြန်ရိုက်ပေးပါ။",
            reply_markup=cancel_admin_kb(),
        )
        return

    try:
        name = parts[0]
        data_gb = float(parts[1])
        days = int(parts[2])
        price = int(parts[3])
        if not name or data_gb <= 0 or days <= 0 or price < 0:
            raise ValueError("Invalid numeric values")
    except ValueError:
        await message.answer(
            "⚠️ GB, Days, Price များကို ဂဏန်းအမှန် ရိုက်ထည့်ပေးပါ။",
            reply_markup=cancel_admin_kb(),
        )
        return

    plan_id = await db.add_plan(name, data_gb, days, price)
    await state.clear()
    plans = await db.get_all_plans()
    await message.answer(
        f"✅ Plan အသစ် (#{plan_id}) ထည့်သွင်းပြီးပါပြီ။",
        reply_markup=plans_manage_kb(plans),
    )


# -------------------- Broadcast --------------------

@router.callback_query(F.data == "adm:broadcast")
async def cb_broadcast_menu(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await safe_edit_or_send(
        callback,
        "📢 <b>Broadcast စာပို့ရန်</b>\n\nစာပို့လိုသည့် User အုပ်စုကို ရွေးချယ်ပါ -",
        reply_markup=broadcast_target_kb(),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("adm:bc_target:"))
async def cb_broadcast_target(callback: CallbackQuery, state: FSMContext) -> None:
    target = callback.data.split(":")[2]
    await state.update_data(bc_target=target)
    await state.set_state(BroadcastState.waiting_message)
    await safe_edit_or_send(
        callback,
        f"📢 Target: <b>{target.upper()}</b>\n\nပို့လိုသည့် စာသား (သို့မဟုတ် ပုံ+စာ) ကို ရိုက်ပို့လိုက်ပါ။",
        reply_markup=cancel_admin_kb(),
    )
    await callback.answer()


@router.message(BroadcastState.waiting_message)
async def msg_broadcast_send(
    message: Message, state: FSMContext, db: Database, bot: Bot
) -> None:
    data = await state.get_data()
    target = data.get("bc_target", "all")
    await state.clear()

    tg_ids = await db.get_broadcast_targets(target)
    if not tg_ids:
        await message.answer(
            "ပို့ရန် Telegram User မရှိသေးပါ။", reply_markup=back_to_admin_kb()
        )
        return

    sent = 0
    failed = 0
    for tg_id in tg_ids:
        try:
            await bot.copy_message(
                chat_id=tg_id,
                from_chat_id=message.chat.id,
                message_id=message.message_id,
            )
            sent += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.05)

    await message.answer(
        f"✅ Broadcast ပို့ပြီးပါပြီ။\n• အောင်မြင်: <b>{sent}</b>\n• မအောင်မြင်: <b>{failed}</b>",
        reply_markup=back_to_admin_kb(),
    )


# -------------------- Backup (SQLite DB + 3 CSV Exports) --------------------

@router.callback_query(F.data == "adm:backup")
async def cb_admin_backup(callback: CallbackQuery, db: Database) -> None:
    await callback.answer("Backup ဖိုင်များ ပြင်ဆင်နေပါသည်...")
    ts = datetime.now(MMT_TZ).strftime("%Y%m%d_%H%M%S")
    backup_dir = BASE_DIR / "backups"

    cust_csv = await db.export_customers_csv(backup_dir / f"customers_{ts}.csv")
    tx_csv = await db.export_transactions_csv(backup_dir / f"transactions_{ts}.csv")
    ren_csv = await db.export_renewals_csv(backup_dir / f"renewals_{ts}.csv")
    db_file = Path(DB_PATH)

    if db_file.exists():
        await callback.message.answer_document(
            FSInputFile(db_file, filename=f"vpn_bot_{ts}.db"),
            caption="💾 SQLite Database Backup",
        )
    await callback.message.answer_document(
        FSInputFile(cust_csv, filename=cust_csv.name),
        caption="👥 Customer & Multi-Key List CSV",
    )
    await callback.message.answer_document(
        FSInputFile(tx_csv, filename=tx_csv.name),
        caption="💵 Transactions (ငွေသွင်း/ငွေထွက်) CSV",
    )
    await callback.message.answer_document(
        FSInputFile(ren_csv, filename=ren_csv.name),
        caption="🔄 Renewal History CSV",
        reply_markup=back_to_admin_kb(),
    )

