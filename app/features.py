"""Every f.* feature of the keyword table, defined declaratively and computed by one evaluator.

History entries are dicts {"ev": event, "t": epoch seconds, "type": event type}, in seq order.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from .common import MISSING, get_path, is_num

OUT = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")

KEYS: dict[str, str] = {
    "account": "account_id",
    "customer": "customer.id",
    "card": "card_id",
    "device": "device_id",
    "payee": "counterparty.account_id",
}


def _success_false(ev) -> bool:
    return ev.get("success") is False


def _success_true(ev) -> bool:
    return ev.get("success") is True


def _amount_gte(n):
    def f(ev):
        a = ev.get("amount")
        return is_num(a) and a >= n
    return f


def _amount_lte(n):
    def f(ev):
        a = ev.get("amount")
        return is_num(a) and a <= n
    return f


def _first_seen_missing(ev) -> bool:
    return get_path(ev, "counterparty.first_seen") is MISSING


@dataclass(frozen=True)
class Feature:
    name: str
    types: tuple
    key: str                      # one of KEYS
    agg: str                      # count | distinct | sum | max | last | mins_since
    window: int | None = None     # minutes; None = whole history (last / mins_since)
    field: str | None = None      # field for distinct / sum / max / last
    include_current: bool = False
    filt: Callable | None = None
    empty_missing: bool = False   # value when nothing counts: MISSING instead of 0


FEATURES: dict[str, Feature] = {}


def _add(f: Feature):
    FEATURES[f.name] = f


_add(Feature("f.agents_90m", ("MFS_CASHOUT",), "account", "distinct", 90, "agent_id", include_current=True))
_add(Feature("f.bills_20m", ("BILL_PAY",), "account", "count", 20))
_add(Feature("f.card_30m", ("CARD_TXN",), "card", "count", 30))
_add(Feature("f.card_cnt_5m", ("CARD_TXN",), "card", "count", 5))
_add(Feature("f.card_count_10m", ("CARD_TXN",), "card", "count", 10))
_add(Feature("f.card_max_120m", ("CARD_TXN",), "card", "max", 120, "amount", include_current=True, empty_missing=True))
_add(Feature("f.card_max_30m", ("CARD_TXN",), "card", "max", 30, "amount", empty_missing=True))
_add(Feature("f.card_txn_15m", ("CARD_TXN",), "card", "count", 15))
_add(Feature("f.cash_count_60m", ("MFS_CASHOUT",), "customer", "count", 60))
_add(Feature("f.cash_max_45m", ("MFS_CASHOUT",), "account", "max", 45, "amount", empty_missing=True))
_add(Feature("f.cashouts_10m", ("MFS_CASHOUT",), "account", "count", 10))
_add(Feature("f.cp_senders_30m", ("TRANSFER",), "payee", "distinct", 30, "account_id", include_current=True))
_add(Feature("f.cust_amt_60m", ("TRANSFER", "LOGIN"), "customer", "sum", 60, "amount"))
_add(Feature("f.dev_big_60m", ("TRANSFER", "MFS_CASHOUT"), "device", "count", 60, filt=_amount_gte(10000)))
_add(Feature("f.dev_fail_30m", ("LOGIN",), "device", "count", 30, filt=_success_false))
_add(Feature("f.dev_people_60m", ("LOGIN", "TRANSFER"), "device", "distinct", 60, "customer.id"))
_add(Feature("f.devices_60m", ("LOGIN",), "customer", "distinct", 60, "device_id"))
_add(Feature("f.failed_25m", ("LOGIN",), "customer", "count", 25, filt=_success_false))
for _n in (20, 30, 45, 60):
    _add(Feature(f"f.failed_logins_{_n}m", ("LOGIN",), "customer", "count", _n, filt=_success_false))
_add(Feature("f.last_memo", ("TRANSFER",), "account", "last", None, "memo"))
_add(Feature("f.last_out_memo", ("TRANSFER", "MFS_CASHOUT"), "account", "last", None, "memo"))
_add(Feature("f.last_reset_method", ("PASSWORD_RESET",), "customer", "last", None, "method"))
_add(Feature("f.mins_since_device_change", ("DEVICE_CHANGE",), "customer", "mins_since"))
_add(Feature("f.mins_since_fail", ("LOGIN",), "customer", "mins_since", filt=_success_false))
_add(Feature("f.mins_since_login", ("LOGIN",), "customer", "mins_since", filt=_success_true))
_add(Feature("f.mins_since_out", OUT, "account", "mins_since"))
_add(Feature("f.mins_since_reset", ("PASSWORD_RESET",), "customer", "mins_since"))
_add(Feature("f.mins_since_sim_swap", ("SIM_SWAP",), "customer", "mins_since"))
_add(Feature("f.new_device", ("DEVICE_CHANGE",), "customer", "last", None, "new_device_id"))
_add(Feature("f.out_cnt_60m", OUT, "account", "count", 60))
for _n in (10, 15, 20, 25, 30):
    _add(Feature(f"f.out_count_{_n}m", OUT, "account", "count", _n))
_add(Feature("f.out_new_sum_90m", ("TRANSFER",), "account", "sum", 90, "amount", filt=_first_seen_missing))
_add(Feature("f.out_sum_30m_inc", OUT, "account", "sum", 30, "amount", include_current=True))
for _n in (15, 30, 60, 90):
    _add(Feature(f"f.out_sum_{_n}m", OUT, "account", "sum", _n, "amount"))
_add(Feature("f.payers_60m", ("TRANSFER",), "payee", "distinct", 60, "account_id"))
_add(Feature("f.senders_15m", ("TRANSFER",), "payee", "distinct", 15, "account_id", include_current=True))
_add(Feature("f.senders_to_cp_60m", ("TRANSFER",), "payee", "distinct", 60, "account_id", include_current=True))
_add(Feature("f.small_card_10m", ("CARD_TXN",), "card", "count", 10, filt=_amount_lte(100)))
_add(Feature("f.tr_max_60m", ("TRANSFER",), "account", "max", 60, "amount", empty_missing=True))


def _typed(v):
    # "values of different types differ": 1 and "1" and True are three different values
    return (type(v).__name__, v if not isinstance(v, (dict, list)) else repr(v))


def compute(name: str, ev: dict, t: int, history: list):
    """Value of feature `name` for current event `ev` (epoch `t`) given earlier `history`."""
    f = FEATURES.get(name)
    if f is None:
        return MISSING
    keypath = KEYS[f.key]
    cur_key = get_path(ev, keypath)
    if cur_key is MISSING:
        return MISSING

    def qualifies(e: dict, etype: str) -> bool:
        if etype not in f.types:
            return False
        k = get_path(e, keypath)
        if k is MISSING or type(k) is not type(cur_key) or k != cur_key:
            return False
        return f.filt is None or f.filt(e)

    lo = t - f.window * 60 if f.window is not None else None

    if f.agg in ("last", "mins_since"):
        for h in reversed(history):
            if qualifies(h["ev"], h["type"]):
                if f.agg == "mins_since":
                    return (t - h["t"]) // 60
                v = get_path(h["ev"], f.field)
                return v
        return MISSING

    items = []
    for h in history:
        if lo is not None and not (lo <= h["t"] <= t):
            continue
        if qualifies(h["ev"], h["type"]):
            items.append(h["ev"])
    if f.include_current and qualifies(ev, ev.get("type")):
        items.append(ev)

    if f.agg == "count":
        return len(items)
    if f.agg == "distinct":
        vals = set()
        for e in items:
            v = get_path(e, f.field)
            if v is not MISSING:
                vals.add(_typed(v))
        return len(vals)
    if f.agg == "sum":
        total = 0
        for e in items:
            v = get_path(e, f.field)
            if is_num(v):
                total += v
        return total
    if f.agg == "max":
        vals = [get_path(e, f.field) for e in items]
        vals = [v for v in vals if is_num(v)]
        if not vals:
            return MISSING if f.empty_missing else 0
        return max(vals)
    return MISSING
