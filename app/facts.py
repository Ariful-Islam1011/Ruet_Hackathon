"""Fact resolution for the rule engine: event.* fields, built-in facts and features."""
from __future__ import annotations

from .common import MISSING, MONEY_OUT, dhaka_date, dhaka_hour, get_path, is_num, parse_date
from . import features

BUILTINS = {
    "account.balance",
    "txn.hour",
    "txn.geo_is_home",
    "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new",
    "counterparty.first_seen_days",
    "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
}

EVENT_FIELDS = {
    "event.type", "event.amount", "event.account_id", "event.customer.id", "event.customer.segment",
    "event.customer.age_band", "event.customer.account_age_days", "event.customer.last_active_days",
    "event.customer.avg_monthly_out", "event.customer.home_geo", "event.geo", "event.device_id",
    "event.rail", "event.memo", "event.counterparty.account_id", "event.counterparty.bank",
    "event.counterparty.name", "event.counterparty.first_seen", "event.agent_id", "event.card_id",
    "event.merchant.id", "event.merchant.category", "event.merchant.country", "event.entry_mode",
    "event.biller_category", "event.source", "event.source_country", "event.success",
    "event.old_device_id", "event.new_device_id", "event.method", "event.beneficiary.account_id",
    "event.beneficiary.bank", "event.beneficiary.name", "event.ref_seq", "event.verdict",
}


def is_known(name: str) -> bool:
    return name in BUILTINS or name in features.FEATURES or name.startswith("event.")


class FactContext:
    """Lazily computes and caches the facts of one event."""

    def __init__(self, ev: dict, t: int, history: list, avail_before: int | None, session):
        self.ev = ev
        self.t = t
        self.history = history
        self.avail_before = avail_before
        self.session = session
        self.cache: dict = {}

    def get(self, name: str):
        if name in self.cache:
            return self.cache[name]
        v = self._compute(name)
        if v is None:
            v = MISSING
        self.cache[name] = v
        return v

    def _compute(self, name: str):
        ev = self.ev
        etype = ev.get("type")
        if name.startswith("event."):
            return get_path(ev, name[6:])
        if name.startswith("f."):
            return features.compute(name, ev, self.t, self.history)
        money_out = etype in MONEY_OUT
        if name == "account.balance":
            return self.avail_before if money_out and self.avail_before is not None else MISSING
        if name == "txn.hour":
            return dhaka_hour(ev["ts"]) if money_out else MISSING
        if name == "txn.geo_is_home":
            if not money_out:
                return MISSING
            geo = get_path(ev, "geo")
            home = get_path(ev, "customer.home_geo")
            if geo is MISSING:
                return MISSING
            return home is not MISSING and geo == home
        if name == "txn.amount_pct_of_monthly_avg":
            if not money_out:
                return MISSING
            amt = ev.get("amount")
            avg = get_path(ev, "customer.avg_monthly_out")
            if not is_num(amt):
                return MISSING
            avg = avg if is_num(avg) else 0
            return (amt * 100) // max(1, avg)
        if name.startswith("counterparty."):
            if etype != "TRANSFER":
                return MISSING
            cp = ev.get("counterparty") or {}
            if name == "counterparty.is_new":
                return cp.get("first_seen") is None
            if name == "counterparty.first_seen_days":
                d = parse_date(cp.get("first_seen"))
                if d is None:
                    return MISSING
                return (dhaka_date(ev["ts"]) - d).days
            if name == "counterparty.confirmed_fraud":
                acct = cp.get("account_id")
                return acct in self.session.confirmed_fraud
            if name == "counterparty.mins_since_beneficiary_add":
                acct = cp.get("account_id")
                cust = get_path(ev, "customer.id")
                if acct is None or cust is MISSING:
                    return MISSING
                for h in reversed(self.history):
                    if h["type"] != "BENEFICIARY_ADD":
                        continue
                    e = h["ev"]
                    if get_path(e, "customer.id") == cust and get_path(e, "beneficiary.account_id") == acct:
                        return (self.t - h["t"]) // 60
                return MISSING
        return MISSING
