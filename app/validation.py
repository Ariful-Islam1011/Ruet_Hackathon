"""Request validation -> (status, error code) per Problem Statement §8.4."""
from __future__ import annotations

from .common import (
    AGE_BANDS, ENTRY_MODES, EVENT_TYPES, MONEY, RAILS, SEGMENTS, VERDICTS,
    is_int, parse_date, parse_ts,
)


class Invalid(Exception):
    def __init__(self, code: str, status: int = 400):
        super().__init__(code)
        self.code = code
        self.status = status


STR = "str"
INT = "int"          # any integer
NNINT = "nnint"      # integer >= 0
POSINT = "posint"    # integer > 0
BOOL = "bool"
TS = "ts"
OBJ = "obj"
LIST = "list"


def _req(obj: dict, key: str):
    if key not in obj or obj[key] is None:
        raise Invalid("MISSING_FIELD")
    return obj[key]


def _check(v, kind) -> None:
    ok = True
    if kind == STR:
        ok = isinstance(v, str)
    elif kind == INT:
        ok = is_int(v)
    elif kind == NNINT:
        ok = is_int(v) and v >= 0
    elif kind == POSINT:
        ok = is_int(v) and v > 0
    elif kind == BOOL:
        ok = isinstance(v, bool)
    elif kind == TS:
        ok = parse_ts(v) is not None
    elif kind == OBJ:
        ok = isinstance(v, dict)
    elif kind == LIST:
        ok = isinstance(v, list)
    elif isinstance(kind, (set, frozenset)):
        ok = isinstance(v, str) and v in kind
    if not ok:
        raise Invalid("INVALID_FIELD")


def _fields(obj: dict, spec: dict) -> None:
    # presence first (MISSING_FIELD), then types (INVALID_FIELD)
    for k in spec:
        _req(obj, k)
    for k, kind in spec.items():
        _check(obj[k], kind)


CUSTOMER = {
    "id": STR, "segment": SEGMENTS, "age_band": AGE_BANDS, "account_age_days": NNINT,
    "last_active_days": NNINT, "avg_monthly_out": NNINT, "home_geo": STR,
}

TYPE_FIELDS = {
    "ANALYST_VERDICT": {"ref_seq": POSINT, "verdict": VERDICTS},
    "BENEFICIARY_ADD": {"customer": OBJ, "beneficiary": OBJ},
    "BILL_PAY": {"customer": OBJ, "account_id": STR, "amount": POSINT, "biller_category": STR},
    "CARD_TXN": {"customer": OBJ, "account_id": STR, "amount": POSINT, "card_id": STR,
                 "merchant": OBJ, "entry_mode": ENTRY_MODES},
    "DEVICE_CHANGE": {"customer": OBJ, "old_device_id": STR, "new_device_id": STR},
    "LOGIN": {"customer": OBJ, "device_id": STR, "geo": STR, "success": BOOL},
    "MFS_CASHOUT": {"customer": OBJ, "account_id": STR, "amount": POSINT, "agent_id": STR, "geo": STR},
    "PASSWORD_RESET": {"customer": OBJ, "device_id": STR, "method": STR},
    "REMITTANCE_IN": {"customer": OBJ, "account_id": STR, "amount": POSINT, "source_country": STR},
    "RULES_UPDATE": {"rules": OBJ},
    "SALARY_CREDIT": {"customer": OBJ, "account_id": STR, "amount": POSINT, "source": STR},
    "SESSION_END": {},
    "SESSION_START": {"config": OBJ},
    "SIM_SWAP": {"customer": OBJ},
    "TRANSFER": {"customer": OBJ, "account_id": STR, "amount": POSINT, "rail": RAILS,
                 "device_id": STR, "geo": STR, "counterparty": OBJ},
}


def validate(ev, sessions: dict) -> None:
    """Raise Invalid for the first problem found; return None if the event is valid."""
    if not isinstance(ev, dict):
        raise Invalid("MALFORMED_JSON")
    for k in ("session_id", "seq", "type", "ts", "received_at"):
        _req(ev, k)
    if not isinstance(ev["session_id"], str):
        raise Invalid("INVALID_FIELD")
    if not isinstance(ev["type"], str):
        raise Invalid("INVALID_FIELD")
    if ev["type"] not in EVENT_TYPES:
        raise Invalid("UNKNOWN_TYPE")
    if not is_int(ev["seq"]) or ev["seq"] < 1:
        raise Invalid("INVALID_FIELD")
    t = parse_ts(ev["ts"])
    r = parse_ts(ev["received_at"])
    if t is None or r is None or r < t:
        raise Invalid("INVALID_FIELD")

    etype = ev["type"]
    _fields(ev, TYPE_FIELDS[etype])

    if "customer" in TYPE_FIELDS[etype]:
        _fields(ev["customer"], CUSTOMER)
    if etype == "TRANSFER":
        cp = ev["counterparty"]
        for k in ("account_id", "bank", "name"):
            _req(cp, k)
        if "first_seen" not in cp:
            raise Invalid("MISSING_FIELD")
        for k in ("account_id", "bank", "name"):
            _check(cp[k], STR)
        if cp["first_seen"] is not None and parse_date(cp["first_seen"]) is None:
            raise Invalid("INVALID_FIELD")
    if etype in ("TRANSFER", "MFS_CASHOUT"):
        memo = ev.get("memo")
        if memo is not None and not isinstance(memo, str):
            raise Invalid("INVALID_FIELD")
    if etype == "CARD_TXN":
        _fields(ev["merchant"], {"id": STR, "category": STR, "country": STR})
    if etype == "BENEFICIARY_ADD":
        _fields(ev["beneficiary"], {"account_id": STR, "bank": STR, "name": STR})
    if etype == "SESSION_START":
        cfg = ev["config"]
        _fields(cfg, {"night_start": TS, "night_end": TS, "hold_capacity_per_hour": NNINT,
                      "gap_timeout_ms": POSINT, "accounts": LIST, "rules": OBJ})
        for a in cfg["accounts"]:
            if not isinstance(a, dict):
                raise Invalid("INVALID_FIELD")
            _fields(a, {"account_id": STR, "customer_id": STR, "balance": INT})

    sess = sessions.get(ev["session_id"])
    if etype != "SESSION_START" and sess is None:
        raise Invalid("UNKNOWN_SESSION")

    if etype in MONEY and sess is not None:
        if ev["account_id"] not in sess.opening:
            raise Invalid("UNKNOWN_ACCOUNT")
        if etype == "TRANSFER" and ev["rail"] == "INTERNAL":
            if ev["counterparty"]["account_id"] not in sess.opening:
                raise Invalid("UNKNOWN_ACCOUNT")
