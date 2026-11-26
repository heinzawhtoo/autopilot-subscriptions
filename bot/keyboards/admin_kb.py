from __future__ import annotations

from typing import Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.keyboards.common import make_copy_link_button, with_copy_button


def admin_main_kb(pending_topups: int = 0) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    topup_label = (
        f"💳 ငွေဖြည့်အတည်ပြုရန် ({pending_topups})"
        if pending_topups > 0
        else "💳 ငွေဖြည့်အတည်ပြုရန်"
    )
    builder.row(
        InlineKeyboardButton(text=topup_label, callback_data="adm:topups"),
        InlineKeyboardButton(text="➕ အပြင်လူ Key ထုတ်/တိုး", callback_data="adm:offline_new"),
    )
    builder.row(
        InlineKeyboardButton(text="👥 User စာရင်း & ရှာရန်", callback_data="adm:users"),
        InlineKeyboardButton(text="📊 ဝင်ငွေ & Server Stats", callback_data="adm:stats"),
    )
    builder.row(
        InlineKeyboardButton(text="📜 ငွေသွင်း & Renewal မှတ်တမ်း", callback_data="adm:logs"),
        InlineKeyboardButton(text="⚙️ Payment & Settings", callback_data="adm:settings"),
    )
    builder.row(
        InlineKeyboardButton(text="📦 Plans စီမံရန်", callback_data="adm:plans"),
        InlineKeyboardButton(text="📢 Broadcast စာပို့ရန်", callback_data="adm:broadcast"),
    )
    builder.row(
        InlineKeyboardButton(text="☁️ Cloudflare Sync", callback_data="adm:cf_sync"),
        InlineKeyboardButton(text="💾 Backup (DB/CSV)", callback_data="adm:backup"),
    )
    builder.row(
        InlineKeyboardButton(text="🔄 Refresh", callback_data="adm:menu")
    )
    return builder.as_markup()


def back_to_admin_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ Admin Menu သို့ ပြန်သွားရန်", callback_data="adm:menu")]
        ]
    )


def cancel_admin_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="❌ မလုပ်တော့ပါ (Cancel)", callback_data="adm:cancel")]
        ]
    )


def topup_action_kb(topup_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Approve", callback_data=f"adm:topup_ok:{topup_id}"),
                InlineKeyboardButton(text="❌ Reject", callback_data=f"adm:topup_no:{topup_id}"),
            ],
            [
                InlineKeyboardButton(
                    text="✏️ ပမာဏပြင်ပြီး Approve",
                    callback_data=f"adm:topup_edit:{topup_id}",
                )
            ],
            [InlineKeyboardButton(text="⬅️ Admin Menu", callback_data="adm:menu")],
        ]
    )


def plan_select_kb(
    plans: list[dict[str, Any]],
    callback_prefix: str,
    show_vip_free: bool = False,
    vip_free_callback: str = "",
) -> InlineKeyboardMarkup:
    """Plan selection keyboard with an optional VIP / Free (0 MMK) button for admins."""
    builder = InlineKeyboardBuilder()
    for p in plans:
        label = f"{p['name']} | {int(p['data_gb'])}GB | {p['price_mmk']:,} MMK"
        builder.row(
            InlineKeyboardButton(text=label, callback_data=f"{callback_prefix}:{p['id']}")
        )
    if show_vip_free and vip_free_callback:
        builder.row(
            InlineKeyboardButton(
                text="🎁 VIP / Free (0 MMK)",
                callback_data=vip_free_callback,
            )
        )
    builder.row(InlineKeyboardButton(text="❌ Cancel", callback_data="adm:cancel"))
    return builder.as_markup()


def user_filter_kb() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text="🔍 နာမည်/Key/ID ရှာရန်", callback_data="adm:usearch")
    )
    builder.row(
        InlineKeyboardButton(text="🟢 Active Users", callback_data="adm:ulist:active"),
        InlineKeyboardButton(text="⏳ ၃ ရက်အတွင်းကုန်မည်", callback_data="adm:ulist:expiring"),
    )
    builder.row(
        InlineKeyboardButton(text="🔴 Expired Users", callback_data="adm:ulist:expired"),
        InlineKeyboardButton(text="👤 Offline Users", callback_data="adm:ulist:offline"),
    )
    builder.row(
        InlineKeyboardButton(text="✈️ Telegram Users", callback_data="adm:ulist:telegram"),
        InlineKeyboardButton(text="📋 All Users", callback_data="adm:ulist:all"),
    )
    builder.row(InlineKeyboardButton(text="⬅️ Admin Menu", callback_data="adm:menu"))
    return builder.as_markup()


def user_list_kb(users: list[dict[str, Any]]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for u in users:
        tag = "TG" if u["source"] == "telegram" else "OFF"
        label = f"[{tag}] #{u['id']} {u['display_name']} ({u['balance']:,} MMK)"
        builder.row(
            InlineKeyboardButton(text=label[:60], callback_data=f"adm:uview:{u['id']}")
        )
    builder.row(
        InlineKeyboardButton(text="⬅️ User Filter", callback_data="adm:users"),
        InlineKeyboardButton(text="🏠 Admin Menu", callback_data="adm:menu"),
    )
    return builder.as_markup()


def user_detail_kb(
    user_id: int, subs: list[dict[str, Any]], source: str = "telegram"
) -> InlineKeyboardMarkup:
    """Multi-key user detail keyboard showing all owned keys and user actions."""
    builder = InlineKeyboardBuilder()
    for s in subs:
        icon = "🟢" if s["status"] == "active" else ("🔴" if s["status"] == "expired" else "⛔")
        label = s.get("key_label") or f"Key #{s['id']}"
        builder.row(
            InlineKeyboardButton(
                text=f"{icon} Key: {label} (Exp: {s['expires_at'][:10]})",
                callback_data=f"adm:kview:{s['id']}",
            )
        )
    builder.row(
        InlineKeyboardButton(
            text="➕ Key အသစ်ထပ်ထုတ် (Offline Paid)",
            callback_data=f"adm:uaddkey:offline:{user_id}",
        )
    )
    builder.row(
        InlineKeyboardButton(
            text="➕ Key အသစ်ထပ်ထုတ် (Wallet မှဖြတ်)",
            callback_data=f"adm:uaddkey:wallet:{user_id}",
        )
    )
    builder.row(
        InlineKeyboardButton(
            text="🎁 Key အသစ်ထပ်ထုတ် VIP / Free (0 MMK)",
            callback_data=f"adm:uaddkey:vip:{user_id}",
        )
    )
    builder.row(
        InlineKeyboardButton(
            text="💰 Wallet ငွေထည့် / နုတ်",
            callback_data=f"adm:uwallet:{user_id}",
        ),
        InlineKeyboardButton(
            text="✏️ User နာမည်ပြင်ရန်",
            callback_data=f"adm:uedit_name:{user_id}",
        ),
    )
    if source == "offline":
        builder.row(
            InlineKeyboardButton(
                text="🗑️ Offline User ဖျက်မည်",
                callback_data=f"adm:udel:{user_id}",
            )
        )
    builder.row(
        InlineKeyboardButton(text="⬅️ User Menu", callback_data="adm:users"),
        InlineKeyboardButton(text="🏠 Admin Menu", callback_data="adm:menu"),
    )
    return builder.as_markup()


def admin_key_detail_kb(sub_id: int, user_id: int, status: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if status != "suspended":
        builder.row(
            InlineKeyboardButton(
                text="🔄 သက်တမ်းတိုး (Offline Paid)",
                callback_data=f"adm:krenew_off:{sub_id}",
            )
        )
        builder.row(
            InlineKeyboardButton(
                text="💳 သက်တမ်းတိုး (Wallet မှဖြတ်)",
                callback_data=f"adm:krenew_wal:{sub_id}",
            )
        )
        builder.row(
            InlineKeyboardButton(
                text="🎁 သက်တမ်းတိုး VIP / Free (0 MMK)",
                callback_data=f"adm:krenew_vip:{sub_id}",
            )
        )
    builder.row(
        InlineKeyboardButton(text="🔑 Key Link ကြည့်ရန်", callback_data=f"adm:klink:{sub_id}"),
        InlineKeyboardButton(text="✏️ Key Label ပြင်ရန်", callback_data=f"adm:kedit_label:{sub_id}"),
    )
    if status == "active":
        builder.row(
            InlineKeyboardButton(
                text="⏸ Key ခေတ္တပိတ်မည် (Suspend)",
                callback_data=f"adm:ksuspend:{sub_id}",
            )
        )
    elif status == "suspended":
        builder.row(
            InlineKeyboardButton(
                text="▶️ Key ပြန်ဖွင့်မည် (Resume)",
                callback_data=f"adm:kresume:{sub_id}",
            )
        )
    builder.row(
        InlineKeyboardButton(
            text="🗑️ Key ဖျက်သိမ်းမည် (Revoke/Delete)",
            callback_data=f"adm:kdelete:{sub_id}",
        )
    )
    builder.row(
        InlineKeyboardButton(text="⬅️ User Detail", callback_data=f"adm:uview:{user_id}"),
        InlineKeyboardButton(text="🏠 Admin Menu", callback_data="adm:menu"),
    )
    return builder.as_markup()


def broadcast_target_kb() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text="📢 Telegram Users အားလုံး", callback_data="adm:bc_target:all")
    )
    builder.row(
        InlineKeyboardButton(text="🟢 Active Users သာ", callback_data="adm:bc_target:active"),
        InlineKeyboardButton(text="🔴 Expired Users သာ", callback_data="adm:bc_target:expired"),
    )
    builder.row(InlineKeyboardButton(text="⬅️ Admin Menu", callback_data="adm:menu"))
    return builder.as_markup()


def plans_manage_kb(plans: list[dict[str, Any]]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for p in plans:
        status_icon = "✅" if p["is_active"] == 1 else "⛔"
        label = f"{status_icon} {p['name']} ({int(p['data_gb'])}GB / {p['price_mmk']:,} Ks)"
        builder.row(
            InlineKeyboardButton(text=label, callback_data=f"adm:plan_view:{p['id']}")
        )
    builder.row(
        InlineKeyboardButton(text="➕ Plan အသစ်ထည့်ရန်", callback_data="adm:plan_add")
    )
    builder.row(InlineKeyboardButton(text="⬅️ Admin Menu", callback_data="adm:menu"))
    return builder.as_markup()


def plan_detail_kb(plan: dict[str, Any]) -> InlineKeyboardMarkup:
    """Inline keyboard for viewing and modifying a specific plan's details."""
    builder = InlineKeyboardBuilder()
    plan_id = plan["id"]
    status_text = "⛔ Plan ပိတ်မည် (Hide)" if plan["is_active"] == 1 else "✅ Plan ဖွင့်မည် (Active)"
    builder.row(
        InlineKeyboardButton(text="💰 စျေးနှုန်း ပြင်ရန်", callback_data=f"adm:plan_edit:{plan_id}:price"),
        InlineKeyboardButton(text="📊 Data (GB) ပြင်ရန်", callback_data=f"adm:plan_edit:{plan_id}:data_gb"),
    )
    builder.row(
        InlineKeyboardButton(text="📅 သက်တမ်း (ရက်) ပြင်ရန်", callback_data=f"adm:plan_edit:{plan_id}:duration_days"),
        InlineKeyboardButton(text="✏️ အမည် ပြင်ရန်", callback_data=f"adm:plan_edit:{plan_id}:name"),
    )
    builder.row(
        InlineKeyboardButton(text=status_text, callback_data=f"adm:plan_toggle:{plan_id}"),
        InlineKeyboardButton(text="🗑️ Plan ဖျက်ရန်", callback_data=f"adm:plan_del_ask:{plan_id}"),
    )
    builder.row(
        InlineKeyboardButton(text="⬅️ Plans စာရင်းသို့", callback_data="adm:plans"),
    )
    return builder.as_markup()


def plan_delete_confirm_kb(plan_id: int) -> InlineKeyboardMarkup:
    """Confirmation keyboard before deleting a plan."""
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text="🗑️ သေချာပါသည် ဖျက်မည်", callback_data=f"adm:plan_del_yes:{plan_id}"),
        InlineKeyboardButton(text="❌ မဖျက်တော့ပါ", callback_data=f"adm:plan_view:{plan_id}"),
    )
    return builder.as_markup()


def cancel_plan_edit_kb(plan_id: int) -> InlineKeyboardMarkup:
    """Cancel button returning directly to the specific plan's detail view."""
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text="❌ မပြင်တော့ပါ", callback_data=f"adm:plan_view:{plan_id}"),
    )
    return builder.as_markup()


def admin_settings_kb() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text="💙 KPay နံပါတ်ပြင်ရန်", callback_data="adm:set_edit:kpay_number"),
        InlineKeyboardButton(text="💙 KPay နာမည်ပြင်ရန်", callback_data="adm:set_edit:kpay_name"),
    )
    builder.row(
        InlineKeyboardButton(text="💛 WavePay နံပါတ်ပြင်ရန်", callback_data="adm:set_edit:wavepay_number"),
        InlineKeyboardButton(text="💛 WavePay နာမည်ပြင်ရန်", callback_data="adm:set_edit:wavepay_name"),
    )
    builder.row(
        InlineKeyboardButton(text="🌐 FB Admin Link ပြင်ရန်", callback_data="adm:set_edit:contact_fb"),
        InlineKeyboardButton(text="✈️ TG Admin Link ပြင်ရန်", callback_data="adm:set_edit:contact_tg"),
    )
    builder.row(
        InlineKeyboardButton(text="🎁 Trial Days ပြင်ရန်", callback_data="adm:set_edit:trial_days"),
        InlineKeyboardButton(text="🎁 Trial GB ပြင်ရန်", callback_data="adm:set_edit:trial_gb"),
    )
    builder.row(
        InlineKeyboardButton(text="🔄 CF Sync ပြန်တင်ရန်", callback_data="adm:cf_sync")
    )
    builder.row(InlineKeyboardButton(text="⬅️ Admin Menu", callback_data="adm:menu"))
    return builder.as_markup()


def admin_logs_kb() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text="💵 ငွေသွင်း/ငွေထွက် မှတ်တမ်း", callback_data="adm:logs_tx"),
        InlineKeyboardButton(text="🔄 Renewal မှတ်တမ်း", callback_data="adm:logs_renew"),
    )
    builder.row(
        InlineKeyboardButton(text="📥 CSV ဖိုင်အားလုံး ထုတ်ယူရန်", callback_data="adm:backup")
    )
    builder.row(InlineKeyboardButton(text="⬅️ Admin Menu", callback_data="adm:menu"))
    return builder.as_markup()

