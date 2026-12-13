from aiogram.filters.callback_data import CallbackData


class DirCB(CallbackData, prefix="dir"):
    key: str


class SubDirCB(CallbackData, prefix="sdir"):
    idx: int


class PaxCB(CallbackData, prefix="pax"):
    idx: int


class VacCB(CallbackData, prefix="vac"):
    idx: int


class NavCB(CallbackData, prefix="nav"):
    action: str


class LeadCB(CallbackData, prefix="lead"):
    action: str
    lead_id: int


class RecoveryCB(CallbackData, prefix="rec"):
    action: str


class ClientReplyCB(CallbackData, prefix="crep"):
    lead_id: int
