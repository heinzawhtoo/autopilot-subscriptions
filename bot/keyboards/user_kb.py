from __future__ import annotations

from typing import Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.keyboards.common import make_copy_link_button, with_copy_button


def user_main_kb(contact_fb: str, contact_tg: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text="🎁 အကောင့်ဖွင့်ရန်/အစမ်းသုံး", callback_data="usr:trial"),
        InlineKeyboardButton(text="📊 လက်ကျန်စစ်ရန်", callback_data="usr:stats"),
    )
    builder.row(
        InlineKeyboardButton(text="🛒 VPN ဝယ်ရန် (Plans)", callback_data="usr:plans"),
        InlineKeyboardButton(text="🔑 VPN Link ယူရန်", callback_data="usr:link"),
    )
    builder.row(
        InlineKeyboardButton(text="📖 အသုံးပြုပုံ (User Guide)", callback_data="usr:guide"),
        InlineKeyboardButton(text="💳 Wallet စစ်ရန်/ဖြည့်ရန်", callback_data="usr:wallet"),
    )

    fb_url = contact_fb if contact_fb.startswith(("http://", "https://")) else "https://facebook.com"
    tg_url = contact_tg if contact_tg.startswith(("http://", "https://")) else "https://t.me"
    builder.row(
        InlineKeyboardButton(text="🌐 Contact Admin (FB)", url=fb_url),
        InlineKeyboardButton(text="✈️ Contact Admin (TG)", url=tg_url),
    )
    return builder.as_markup()


def back_to_user_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ ပင်မမီနူးသို့ ပြန်သွားရန်", callback_data="usr:menu")]
        ]
    )


def user_wallet_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="💵 အခုပဲ ငွေဖြည့်မည်", callback_data="usr:topup_start"),
                InlineKeyboardButton(text="❌ မလုပ်တော့ပါ (Cancel)", callback_data="usr:menu"),
            ]
        ]
    )


def payment_method_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="💙 KBZPay (KPay)", callback_data="usr:pay_method:kpay"),
                InlineKeyboardButton(text="💛 WavePay", callback_data="usr:pay_method:wavepay"),
            ],
            [InlineKeyboardButton(text="❌ မလုပ်တော့ပါ (Cancel)", callback_data="usr:menu")],
        ]
    )


def topup_amount_kb() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text="3,000 MMK", callback_data="usr:topup_amt:3000"),
        InlineKeyboardButton(text="5,000 MMK", callback_data="usr:topup_amt:5000"),
    )
    builder.row(
        InlineKeyboardButton(text="8,000 MMK", callback_data="usr:topup_amt:8000"),
        InlineKeyboardButton(text="10,000 MMK", callback_data="usr:topup_amt:10000"),
    )
    builder.row(
        InlineKeyboardButton(text="20,000 MMK", callback_data="usr:topup_amt:20000"),
        InlineKeyboardButton(text="✏️ အခြားပမာဏ", callback_data="usr:topup_amt:custom"),
    )
    builder.row(
        InlineKeyboardButton(text="❌ မလုပ်တော့ပါ (Cancel)", callback_data="usr:menu")
    )
    return builder.as_markup()


def buy_mode_kb() -> InlineKeyboardMarkup:
    """Let existing users choose between renewing a key or buying an additional key."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔄 လက်ရှိ Key သက်တမ်းတိုးမည် (Renew)",
                    callback_data="usr:mode_renew",
                )
            ],
            [
                InlineKeyboardButton(
                    text="➕ Key အသစ် ထပ်ဝယ်မည် (သူငယ်ချင်း/အခြားစက်)",
                    callback_data="usr:mode_new",
                )
            ],
            [InlineKeyboardButton(text="⬅️ ပင်မမီနူးသို့ ပြန်သွားရန်", callback_data="usr:menu")],
        ]
    )


def user_key_select_kb(
    subs: list[dict[str, Any]], callback_prefix: str
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for s in subs:
        icon = "🟢" if s["status"] == "active" else "🔴"
        label = s.get("key_label") or f"Key #{s['id']}"
        exp_short = s["expires_at"][:10]
        builder.row(
            InlineKeyboardButton(
                text=f"{icon} {label} (Exp: {exp_short})",
                callback_data=f"{callback_prefix}:{s['id']}",
            )
        )
    builder.row(
        InlineKeyboardButton(text="⬅️ ပင်မမီနူးသို့ ပြန်သွားရန်", callback_data="usr:menu")
    )
    return builder.as_markup()


def user_plans_kb(
    plans: list[dict[str, Any]], callback_prefix: str
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for p in plans:
        builder.row(
            InlineKeyboardButton(
                text=f"📦 {p['name']} — {p['price_mmk']:,} MMK",
                callback_data=f"{callback_prefix}:{p['id']}",
            )
        )

    builder.row(
        InlineKeyboardButton(text="⬅️ ပင်မမီနူးသို့ ပြန်သွားရန်", callback_data="usr:menu")
    )
    return builder.as_markup()


def confirm_buy_kb(confirm_callback: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ အတည်ပြု ဝယ်ယူမည်", callback_data=confirm_callback),
                InlineKeyboardButton(text="❌ မလုပ်တော့ပါ", callback_data="usr:plans"),
            ]
        ]
    )


def insufficient_balance_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💵 Wallet ငွေဖြည့်မည်", callback_data="usr:topup_start")],
            [InlineKeyboardButton(text="⬅️ ပင်မမီနူးသို့ ပြန်သွားရန်", callback_data="usr:menu")],
        ]
    )

