from aiogram.fsm.state import State, StatesGroup


class SurveyStates(StatesGroup):
    """FSM states for the tourist qualification survey."""

    direction = State()
    sub_direction = State()
    custom_direction = State()
    departure_city = State()
    departure_dates = State()
    pax_preset = State()
    children_ages = State()
    pax_custom = State()
    vacation_type = State()
    budget = State()
    wishes = State()
    contact = State()


class AdminStates(StatesGroup):
    """FSM states for the travel agent replying to a client via the bot."""

    replying_to_lead = State()


class ClientBridgeStates(StatesGroup):
    """FSM states for a client replying to the travel agent inside the bot."""

    replying_to_agent = State()
