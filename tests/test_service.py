"""End-to-end tests through the HTTP app (in-process), using rules the fallback parser understands."""
import asyncio
import itertools
import json
import os

import httpx
import pytest

os.environ.pop("ANTHROPIC_API_KEY", None)

from app.main import app  # noqa: E402

_ids = itertools.count(1)
CUST = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "avg_monthly_out": 30000,
        "home_geo": "Rajshahi", "account_age_days": 1460, "last_active_days": 1}
CUST2 = dict(CUST, id="C-2")

HOLD_RULE = ("If the amount is 1000 Taka or more, hold it for the analysts as an account takeover, "
             "and keep checking the rest.")
DECLINE_FREEZE = ("If the amount is 70000 Taka or more, decline it as an account takeover, freeze the account, "
                  "and don't check any further rules.")


def ts(minute: int, sec: int = 0) -> str:
    h, m = divmod(22 * 60 + 30 + minute, 60)
    day = 10 + h // 24
    return f"2026-12-{day:02d}T{h % 24:02d}:{m:02d}:{sec:02d}+06:00"


class Night:
    def __init__(self, rules=None, capacity=5, accounts=None, gap_ms=1500):
        self.sid = f"T-{next(_ids)}"
        self.rules = rules or []
        self.capacity = capacity
        self.accounts = accounts or [{"account_id": "A-1", "customer_id": "C-1", "balance": 80000},
                                     {"account_id": "A-2", "customer_id": "C-2", "balance": 1000}]
        self.gap_ms = gap_ms

    def ruleset(self, version="R-1", rules=None):
        rules = self.rules if rules is None else rules
        return {"version": version, "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [{"id": f"R-{i}", "priority": 10 * (i + 1), "enabled": True, "text": t}
                          for i, t in enumerate(rules)]}

    def start(self):
        return {"session_id": self.sid, "seq": 1, "type": "SESSION_START", "ts": ts(0), "received_at": ts(0),
                "config": {"night_start": ts(0), "night_end": ts(330), "hold_capacity_per_hour": self.capacity,
                           "gap_timeout_ms": self.gap_ms, "accounts": self.accounts, "rules": self.ruleset()}}

    def ev(self, seq, typ, minute, **kw):
        e = {"session_id": self.sid, "seq": seq, "type": typ, "ts": ts(minute, seq % 60), "received_at": ts(minute, seq % 60)}
        e.update(kw)
        return e

    def transfer(self, seq, minute, amount, acct="A-1", cust=CUST, rail="NPSB", cp="X-9", first_seen=None):
        return self.ev(seq, "TRANSFER", minute, customer=cust, account_id=acct, amount=amount, rail=rail,
                       device_id="D-1", geo="Dhaka",
                       counterparty={"account_id": cp, "bank": "B", "name": "N", "first_seen": first_seen})


def run(coro):
    return asyncio.run(coro)


async def post(client, ev):
    r = await client.post("/decide", content=json.dumps(ev) if not isinstance(ev, str) else ev)
    return r.status_code, r.json()


def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=20)


def test_health():
    async def go():
        async with client() as c:
            r = await c.get("/health")
            assert r.status_code == 200 and r.json() == {"status": "ok"}
    run(go())


def test_duplicate_and_mismatch():
    async def go():
        n = Night([HOLD_RULE])
        async with client() as c:
            assert (await post(c, n.start()))[0] == 200
            t = n.transfer(2, 5, 5000)
            s1, b1 = await post(c, t)
            assert b1["decision"] == "HOLD" and b1["balance_after"] == 75000
            dup = dict(t, received_at=ts(9))
            s2, b2 = await post(c, dup)
            assert (s2, b2) == (s1, b1)
            s3, b3 = await post(c, dict(t, amount=6000))
            assert s3 == 409 and b3 == {"error": "PAYLOAD_MISMATCH"}
    run(go())


def test_out_of_order_wave():
    async def go():
        n = Night([])
        async with client() as c:
            await post(c, n.start())
            a = n.transfer(2, 5, 30000)
            b = n.transfer(3, 6, 30000)
            r = await asyncio.gather(post(c, b), post(c, a))
            (sb, bb), (sa, ba) = r
            assert ba["balance_after"] == 50000 and bb["balance_after"] == 20000
    run(go())


def test_lost_event_gives_up_then_stale():
    async def go():
        n = Night([], gap_ms=300)
        async with client() as c:
            await post(c, n.start())
            s, b = await post(c, n.transfer(3, 6, 1000))   # seq 2 never arrives
            assert s == 200 and b["balance_after"] == 79000
            s, b = await post(c, n.transfer(2, 5, 1000))
            assert s == 409 and b == {"error": "STALE_SEQ"}
    run(go())


def test_rush_never_overdraws():
    async def go():
        n = Night([], accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}])
        async with client() as c:
            await post(c, n.start())
            evs = [n.transfer(i, 5 + i, 1000) for i in range(2, 32)]
            res = await asyncio.gather(*(post(c, e) for e in reversed(evs)))
            approved = [b for s, b in res if b["decision"] == "APPROVE"]
            declined = [b for s, b in res if b["reason_codes"] == ["INSUFFICIENT_FUNDS"]]
            assert len(approved) == 10 and len(declined) == 20
            assert min(b["balance_after"] for s, b in res) == 0
    run(go())


def test_hold_capacity():
    async def go():
        n = Night([HOLD_RULE], capacity=1)
        async with client() as c:
            await post(c, n.start())
            s, b = await post(c, n.transfer(2, 31, 2000))
            assert b["decision"] == "HOLD"
            s, b = await post(c, n.transfer(3, 32, 2000))
            assert b["decision"] == "APPROVE" and b["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
            assert b["matched_rules"] == ["R-0"]
            s, b = await post(c, n.transfer(4, 95, 2000))  # next clock hour
            assert b["decision"] == "HOLD"
    run(go())


def test_verdicts_and_confirmed_fraud():
    async def go():
        rules = [HOLD_RULE, "If the analysts have confirmed this payee as a fraudster, decline it as mule activity, "
                            "and don't check any further rules."]
        n = Night(rules)
        async with client() as c:
            await post(c, n.start())
            s, b = await post(c, n.transfer(2, 5, 5000, cp="X-7"))
            assert b["decision"] == "HOLD" and b["balance_after"] == 75000
            await post(c, n.ev(3, "ANALYST_VERDICT", 6, ref_seq=2, verdict="FRAUD"))
            s, b = await post(c, n.transfer(4, 7, 500, cp="X-7"))
            assert b["decision"] == "DECLINE" and b["reason_codes"] == ["MULE_ACTIVITY"]
            assert b["balance_after"] == 80000          # hold released
            assert b["facts"]["counterparty.confirmed_fraud"] is True
            # LEGIT on an internal hold credits the receiver
            s, b = await post(c, n.transfer(5, 8, 2000, rail="INTERNAL", cp="A-2"))
            assert b["decision"] == "HOLD"
            await post(c, n.ev(6, "ANALYST_VERDICT", 9, ref_seq=5, verdict="LEGIT"))
            await post(c, n.ev(7, "ANALYST_VERDICT", 10, ref_seq=5, verdict="FRAUD"))   # already resolved
            s, b = await post(c, n.ev(8, "SALARY_CREDIT", 11, customer=CUST2, account_id="A-2", amount=1, source="X"))
            assert b["balance_after"] == 1000 + 2000 + 1
    run(go())


def test_freeze_then_frozen():
    async def go():
        n = Night([DECLINE_FREEZE])
        async with client() as c:
            await post(c, n.start())
            s, b = await post(c, n.transfer(2, 5, 75000))
            assert b["decision"] == "DECLINE" and b["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
            s, b = await post(c, n.transfer(3, 6, 10))
            assert b["reason_codes"] == ["ACCOUNT_FROZEN"] and b["matched_rules"] == []
            s, b = await post(c, n.ev(4, "REMITTANCE_IN", 7, customer=CUST, account_id="A-1", amount=5,
                                      source_country="AE"))
            assert b["decision"] == "APPROVE" and b["balance_after"] == 80005
    run(go())


def test_errors():
    async def go():
        n = Night([])
        async with client() as c:
            assert await post(c, "{not json") == (400, {"error": "MALFORMED_JSON"})
            assert await post(c, "[1,2]") == (400, {"error": "MALFORMED_JSON"})
            assert (await post(c, n.transfer(2, 5, 10)))[1] == {"error": "UNKNOWN_SESSION"}
            await post(c, n.start())
            t = n.transfer(2, 5, 10)
            assert (await post(c, dict(t, type="WIRE")))[1] == {"error": "UNKNOWN_TYPE"}
            assert (await post(c, {k: v for k, v in t.items() if k != "amount"}))[1] == {"error": "MISSING_FIELD"}
            assert (await post(c, dict(t, amount=None)))[1] == {"error": "MISSING_FIELD"}
            assert (await post(c, dict(t, amount=0)))[1] == {"error": "INVALID_FIELD"}
            assert (await post(c, dict(t, amount=10.5)))[1] == {"error": "INVALID_FIELD"}
            assert (await post(c, dict(t, amount=True)))[1] == {"error": "INVALID_FIELD"}
            assert (await post(c, dict(t, rail="SWIFT")))[1] == {"error": "INVALID_FIELD"}
            assert (await post(c, dict(t, ts="2026-12-10 22:35:00")))[1] == {"error": "INVALID_FIELD"}
            assert (await post(c, dict(t, account_id="A-404")))[1] == {"error": "UNKNOWN_ACCOUNT"}
            assert (await post(c, n.transfer(2, 5, 10, rail="INTERNAL", cp="A-404")))[1] == {"error": "UNKNOWN_ACCOUNT"}
            cp = dict(t["counterparty"])
            del cp["first_seen"]
            assert (await post(c, dict(t, counterparty=cp)))[1] == {"error": "MISSING_FIELD"}
            # invalid events did not take seq 2's turn
            s, b = await post(c, t)
            assert s == 200 and b["decision"] == "APPROVE"
    run(go())


def test_features_see_history_before_rules_update():
    async def go():
        n = Night([])
        async with client() as c:
            await post(c, n.start())
            login = dict(customer=CUST, device_id="D-1", geo="Dhaka", success=False)
            await post(c, n.ev(2, "LOGIN", 1, **login))
            await post(c, n.ev(3, "LOGIN", 2, **login))
            await post(c, n.ev(4, "RULES_UPDATE", 3, rules=n.ruleset("R-2", [
                "If the customer has failed to log in 2 or more times in the 20 minutes before this event, "
                "decline it as an account takeover, and don't check any further rules."])))
            s, b = await post(c, n.transfer(5, 4, 100))
            assert b["decision"] == "DECLINE" and b["facts"] == {"f.failed_logins_20m": 2}
            assert b["actions"] == []
    run(go())


def test_consecutive_lost_events_cost_one_gap():
    async def go():
        import time
        n = Night([], gap_ms=600)
        async with client() as c:
            await post(c, n.start())
            t0 = time.perf_counter()
            s, b = await post(c, n.transfer(5, 8, 1000))      # seqs 2, 3 and 4 never arrive
            dt = time.perf_counter() - t0
            assert s == 200 and b["balance_after"] == 79000
            assert dt < 1.1, f"waited {dt:.2f}s: one gap timeout expected, not three"
            for late in (2, 3, 4):
                s, b = await post(c, n.transfer(late, late, 10))
                assert s == 409 and b == {"error": "STALE_SEQ"}
    run(go())
