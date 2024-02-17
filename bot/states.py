"""Finite-state machine states used by the receipt and split flows."""

from aiogram.fsm.state import State, StatesGroup


class ReceiptFlow(StatesGroup):
    waiting_photo = State()
    waiting_manual_text = State()
    reviewing = State()
    editing_totals = State()


class SplitWizard(StatesGroup):
    assigning = State()
    confirming = State()
    waiting_guest_name = State()
