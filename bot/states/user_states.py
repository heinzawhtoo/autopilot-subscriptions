from aiogram.fsm.state import State, StatesGroup


class TrialRegisterState(StatesGroup):
    waiting_username = State()


class WalletTopupState(StatesGroup):
    waiting_method = State()
    waiting_custom_amount = State()
    waiting_receipt = State()


class BuyNewKeyState(StatesGroup):
    waiting_key_label = State()

