from aiogram.fsm.state import State, StatesGroup


class OfflineCreateState(StatesGroup):
    waiting_name = State()
    waiting_plan = State()


class AdminAddKeyState(StatesGroup):
    waiting_key_label = State()


class UserSearchState(StatesGroup):
    waiting_keyword = State()


class WalletAdjustState(StatesGroup):
    waiting_amount = State()


class EditUserNameState(StatesGroup):
    waiting_name = State()


class EditKeyLabelState(StatesGroup):
    waiting_label = State()


class EditTopupAmountState(StatesGroup):
    waiting_amount = State()


class BroadcastState(StatesGroup):
    waiting_message = State()


class AddPlanState(StatesGroup):
    waiting_plan_input = State()


class EditPlanState(StatesGroup):
    waiting_value = State()


class EditSettingState(StatesGroup):
    waiting_value = State()


class VipFreeNewKeyState(StatesGroup):
    """FSM for admin-issued 0 MMK VIP key creation flow."""
    waiting_data_gb = State()       # admin types data limit in GB
    waiting_duration_days = State() # admin types duration in days
    waiting_confirm = State()       # admin reviews summary and confirms


class VipFreeRenewKeyState(StatesGroup):
    """FSM for admin-issued 0 MMK VIP key renewal flow."""
    waiting_data_gb = State()       # admin types data limit in GB
    waiting_duration_days = State() # admin types duration in days
    waiting_confirm = State()       # admin reviews summary and confirms

