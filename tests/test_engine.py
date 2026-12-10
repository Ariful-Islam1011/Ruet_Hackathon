from app.common import MISSING, parse_ts
from app.features import compute
from app.rules.engine import CompiledRule, Ruleset, eval_leaf, evaluate


def test_strict_types_and_missing():
    assert eval_leaf(True, "eq", 1) is False          # booleans are not numbers
    assert eval_leaf(1, "eq", True) is False
    assert eval_leaf(MISSING, "neq", 5) is False       # missing -> false, even for neq
    assert eval_leaf(MISSING, "not_in", [1]) is False
    assert eval_leaf(MISSING, "is_missing", None) is True
    assert eval_leaf("7000", "gte", 10) is False
    assert eval_leaf(5, "neq", "5") is False           # type mismatch -> false
    assert eval_leaf(5, "in", []) is False
    assert eval_leaf(5, "not_in", []) is True
    assert eval_leaf(5, "in", ["5", 5]) is True
    assert eval_leaf(10**13, "gt", 2**40) is True


def test_contains_any_nfc_lower():
    assert eval_leaf("Please send GIFT Card", "contains_any", ["gift card"]) is True
    assert eval_leaf("abc", "contains_any", []) is False
    assert eval_leaf("abc", "contains_any", [""]) is True
    assert eval_leaf(12, "contains_any", ["1"]) is False
    assert eval_leaf("café", "contains_any", ["café"]) is True


def test_stop_priority_and_default():
    r1 = CompiledRule("B", 10, {"fact": "event.amount", "op": "gte", "value": 10}, "HOLD", "MULE_ACTIVITY", stop=False)
    r2 = CompiledRule("A", 10, {"fact": "event.amount", "op": "gte", "value": 10}, "DECLINE", "ACCOUNT_TAKEOVER",
                      freeze=True, stop=True)
    r3 = CompiledRule("C", 5, {"fact": "event.amount", "op": "gte", "value": 999}, "DECLINE", "CARD_TESTING", stop=True)
    rs = Ruleset("v", "APPROVE", "NONE", [r3, r2, r1])   # already ordered: (5,C), (10,A), (10,B)
    get = {"event.amount": 50}.get
    res = evaluate(rs, lambda n: get(n, MISSING))
    assert res.matched == ["A"] and res.decision == "DECLINE" and res.freeze
    res = evaluate(rs, lambda n: {"event.amount": 1}.get(n, MISSING))
    assert res.matched == [] and res.decision == "APPROVE" and res.reason_codes == ["NONE"]


def _h(typ, minute, **kw):
    ts = f"2026-12-10T23:{minute:02d}:00+06:00"
    ev = {"type": typ, "ts": ts, **kw}
    return {"ev": ev, "t": parse_ts(ts), "type": typ}


def test_feature_windows_and_keys():
    cust = {"id": "C-1"}
    hist = [
        _h("LOGIN", 0, customer=cust, device_id="D-1", success=False),
        _h("LOGIN", 10, customer=cust, device_id="D-2", success=False),
        _h("TRANSFER", 20, customer=cust, account_id="A-1", amount=500, device_id="D-1",
           counterparty={"account_id": "X-1", "first_seen": None}),
        _h("CARD_TXN", 25, customer=cust, account_id="A-1", amount=50, card_id="K-1"),
    ]
    cur = _h("TRANSFER", 30, customer=cust, account_id="A-1", amount=900, device_id="D-1",
             counterparty={"account_id": "X-1", "first_seen": None})
    ev, t = cur["ev"], cur["t"]
    assert compute("f.failed_logins_30m", ev, t, hist) == 2          # [23:00, 23:30] inclusive
    assert compute("f.failed_logins_20m", ev, t, hist) == 1
    assert compute("f.out_count_10m", ev, t, hist) == 2
    assert compute("f.out_sum_30m_inc", ev, t, hist) == 500 + 50 + 900
    assert compute("f.out_sum_30m", ev, t, hist) == 550
    assert compute("f.tr_max_60m", ev, t, hist) == 500
    assert compute("f.card_30m", ev, t, hist) is MISSING              # transfer has no card_id
    assert compute("f.mins_since_fail", ev, t, hist) == 20
    assert compute("f.mins_since_sim_swap", ev, t, hist) is MISSING
    assert compute("f.senders_15m", ev, t, hist) == 1                 # only the current one in window
    assert compute("f.cp_senders_30m", ev, t, hist) == 1
    assert compute("f.payers_60m", ev, t, hist) == 1
    assert compute("f.devices_60m", ev, t, hist) == 2
    assert compute("f.dev_people_60m", ev, t, hist) == 1
    assert compute("f.out_new_sum_90m", ev, t, hist) == 500
    assert compute("f.cust_amt_60m", ev, t, hist) == 500
    assert compute("f.last_memo", ev, t, hist) is MISSING
    assert compute("f.unknown_10m", ev, t, hist) is MISSING


def test_reasons_only_from_winning_decision():
    always = {"fact": "event.amount", "op": "gte", "value": 1}
    rs = Ruleset("v", "APPROVE", "NONE", [
        CompiledRule("R1", 1, always, "HOLD", "MULE_ACTIVITY"),
        CompiledRule("R2", 2, always, "DECLINE", "CARD_TESTING"),
        CompiledRule("R3", 3, always, "APPROVE", "NONE"),
        CompiledRule("R4", 4, always, "DECLINE", "ACCOUNT_TAKEOVER"),
    ])
    res = evaluate(rs, lambda n: {"event.amount": 5}.get(n, MISSING))
    assert res.decision == "DECLINE"
    assert res.reason_codes == ["CARD_TESTING", "ACCOUNT_TAKEOVER"]
    assert res.matched == ["R1", "R2", "R3", "R4"]
