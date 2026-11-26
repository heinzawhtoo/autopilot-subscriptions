from __future__ import annotations

import html

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.handlers.user_menu import ensure_user, safe_edit_user
from bot.keyboards.admin_kb import topup_action_kb
from bot.keyboards.user_kb import (
    back_to_user_kb,
    payment_method_kb,
    topup_amount_kb,
    user_wallet_kb,
)
from bot.states.user_states import WalletTopupState
from config import ADMIN_IDS
from database.db import Database

router = Router(name="user_wallet")


@router.callback_query(F.data == "usr:wallet")
async def cb_user_wallet(callback: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.clear()
    user = await ensure_user(callback.from_user, db)
    text = (
        "💳 <b>Wallet ပိုက်ဆံ စစ်ရန် / ဖြည့်ရန်</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 အကောင့်: <b>{html.escape(user['display_name'])}</b>\n"
        f"💰 လက်ရှိ Wallet လက်ကျန်ငွေ: <b>{user['balance']:,} MMK</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "💡 <i>သိကောင်းစရာ: သင့်ရဲ့ Bot Wallet ထဲသို့ ကြိုတင်ငွေဖြည့်သွင်းထားပါက "
        "အချိန်မရွေး စောင့်ဆိုင်းနေစရာမလိုဘဲ VPN Plan များကို ချက်ချင်း ဝယ်ယူအသုံးပြုနိုင်မှာ ဖြစ်ပါသည်။</i>\n\n"
        "ရွေးချယ်ရန် ခလုတ်များ -"
    )
    await safe_edit_user(callback, text, reply_markup=user_wallet_kb())
    await callback.answer()


@router.callback_query(F.data == "usr:topup_start")
async def cb_topup_start(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(WalletTopupState.waiting_method)
    await safe_edit_user(
        callback,
        "💵 <b>Wallet ငွေဖြည့်သွင်းရန်</b>\n\nငွေလွှဲလိုသည့် Payment နည်းလမ်းကို ရွေးချယ်ပါ -",
        reply_markup=payment_method_kb(),
    )
    await callback.answer()


@router.callback_query(
    WalletTopupState.waiting_method, F.data.startswith("usr:pay_method:")
)
async def cb_topup_method(callback: CallbackQuery, state: FSMContext) -> None:
    method = callback.data.split(":")[2]  # 'kpay' or 'wavepay'
    await state.update_data(payment_method=method)
    method_label = "KBZPay (KPay)" if method == "kpay" else "WavePay"
    await safe_edit_user(
        callback,
        f"🏦 ရွေးချယ်ထားသောနည်းလမ်း: <b>{method_label}</b>\n\n"
        "ဖြည့်သွင်းလိုသော ငွေပမာဏ (MMK) ကို ရွေးချယ်ပါ -",
        reply_markup=topup_amount_kb(),
    )
    await callback.answer()


async def send_payment_instructions(
    target: CallbackQuery | Message,
    state: FSMContext,
    db: Database,
    amount: int,
) -> None:
    data = await state.get_data()
    method = data.get("payment_method", "kpay")
    await state.update_data(amount_mmk=amount)
    await state.set_state(WalletTopupState.waiting_receipt)

    settings = await db.get_all_settings()
    if method == "kpay":
        method_title = "💙 KBZPay (KPay)"
        phone = settings["kpay_number"]
        acc_name = settings["kpay_name"]
    else:
        method_title = "💛 WavePay"
        phone = settings["wavepay_number"]
        acc_name = settings["wavepay_name"]

    text = (
        f"🏦 <b>{method_title} ငွေလွှဲရန် အချက်အလက်</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"📱 ဖုန်းနံပါတ်: <code>{html.escape(phone)}</code>\n"
        f"👤 အကောင့်အမည်: <b>{html.escape(acc_name)}</b>\n"
        f"💰 လွှဲရမည့်ပမာဏ: <b>{amount:,} MMK</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "⚠️ <b>အရေးကြီးမှတ်ချက်:</b>\n"
        "ငွေလွှဲသည့်အခါ Note နေရာတွင် <b>Payment</b> (သို့မဟုတ်) <b>Order Reference</b> ဟု ရေးပေးပါ။\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "📸 ငွေလွှဲပြီးပါက <b>ပြေစာပုံ (Screenshot)</b> ကို ဤနေရာတွင် ပို့ပေးပါ။"
    )
    if isinstance(target, CallbackQuery):
        await safe_edit_user(target, text, reply_markup=back_to_user_kb())
    else:
        await target.answer(text, reply_markup=back_to_user_kb())


@router.callback_query(F.data.startswith("usr:topup_amt:"))
async def cb_topup_amount(
    callback: CallbackQuery, state: FSMContext, db: Database
) -> None:
    val = callback.data.split(":")[2]
    if val == "custom":
        await state.set_state(WalletTopupState.waiting_custom_amount)
        await safe_edit_user(
            callback,
            "✏️ ဖြည့်သွင်းလိုသော ငွေပမာဏ (MMK) ကို ဂဏန်းဖြင့် ရိုက်ပို့ပါ -\n"
            "<i>(အနည်းဆုံး 1000 MMK • ဥပမာ: 15000)</i>",
            reply_markup=back_to_user_kb(),
        )
        await callback.answer()
        return

    amount = int(val)
    await send_payment_instructions(callback, state, db, amount)
    await callback.answer()


@router.message(WalletTopupState.waiting_custom_amount)
async def msg_topup_custom_amount(
    message: Message, state: FSMContext, db: Database
) -> None:
    raw = (message.text or "").replace(",", "").strip()
    if not raw.isdigit() or int(raw) < 1000:
        await message.answer(
            "⚠️ အနည်းဆုံး 1,000 MMK နှင့်အထက် ဂဏန်းအမှန် ရိုက်ထည့်ပေးပါ။",
            reply_markup=back_to_user_kb(),
        )
        return
    await send_payment_instructions(message, state, db, int(raw))


@router.message(WalletTopupState.waiting_receipt, F.photo)
async def msg_topup_receipt_photo(
    message: Message, state: FSMContext, db: Database, bot: Bot
) -> None:
    data = await state.get_data()
    amount = int(data["amount_mmk"])
    method = data.get("payment_method", "kpay")
    await state.clear()

    user = await ensure_user(message.from_user, db)
    file_id = message.photo[-1].file_id

    topup_id = await db.create_topup_request(
        user_id=user["id"],
        amount_mmk=amount,
        payment_method=method,
        receipt_file_id=file_id,
    )

    await message.answer(
        f"✅ <b>ငွေလွှဲပြေစာ (#{topup_id}) လက်ခံရရှိပါပြီ!</b>\n"
        f"💰 ပမာဏ: <b>{amount:,} MMK</b> ({method.upper()})\n\n"
        "Admin မှ စစ်ဆေးအတည်ပြုပြီးသည်နှင့် သင့် Wallet ထဲသို့ ငွေထည့်သွင်းပေးကာ အကြောင်းကြားပေးပါမည်။",
        reply_markup=back_to_user_kb(),
    )

    # Immediately notify all admins with Approve / Reject / Edit Amount buttons
    uname = f"@{user['username']}" if user["username"] else "No username"
    admin_caption = (
        f"🔔 <b>ငွေဖြည့်ပြေစာအသစ် #{topup_id}</b>\n"
        f"👤 User: {html.escape(user['display_name'])} ({html.escape(uname)})\n"
        f"🆔 User ID: #{user['id']} | TG: <code>{user['telegram_id']}</code>\n"
        f"💰 ပမာဏ: <b>{amount:,} MMK</b>\n"
        f"🏦 Method: <b>{method.upper()}</b>"
    )
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_photo(
                chat_id=admin_id,
                photo=file_id,
                caption=admin_caption,
                reply_markup=topup_action_kb(topup_id),
            )
        except Exception:
            pass


@router.message(WalletTopupState.waiting_receipt)
async def msg_topup_receipt_invalid(message: Message) -> None:
    await message.answer(
        "⚠️ ကျေးဇူးပြု၍ ငွေလွှဲပြေစာ <b>ပုံ (Screenshot)</b> ကိုသာ ပို့ပေးပါ။",
        reply_markup=back_to_user_kb(),
    )

