"""One night: ordering, idempotency, ledger and the decision pipeline (Problem Statement §6, §10)."""
from __future__ import annotations

import asyncio
import logging
import time

import orjson

from .common import MISSING, MONEY_IN, MONEY_OUT, ack, get_path, parse_ts
from .facts import FactContext
from .rules import compiler
from .rules.engine import evaluate

log = logging.getLogger("nightwatch")

RULES_WAIT_S = 4.0     # max wait for a ruleset still compiling; then the parser result is used
ANSWER_BY_S = 6.0      # every reply should leave by this long after its request arrived (grader limit: 8 s)


def canonical(ev: dict) -> bytes:
    """Payload identity for duplicate detection (received_at is network noise)."""
    return orjson.dumps({k: v for k, v in ev.items() if k != "received_at"}, option=orjson.OPT_SORT_KEYS)


class Reply:
    __slots__ = ("status", "body")

    def __init__(self, status: int, body: dict):
        self.status = status
        self.body = body


class Session:
    def __init__(self, session_id: str):
        self.id = session_id
        self.created = time.monotonic()
        self.last_seen = self.created
        # sequencing
        self.next_expected = 1
        self.replies: dict[int, Reply] = {}
        self.payloads: dict[int, bytes] = {}
        self.parked: dict[int, tuple] = {}       # seq -> (canon, ev, future, arrival monotonic time)
        self.given_up: set[int] = set()
        self.draining = False
        self.gap_task: asyncio.Task | None = None
        self.gap_ms = 1500
        # bank state
        self.config: dict = {}
        self.opening: dict[str, int] = {}
        self.balance: dict[str, int] = {}        # available balance
        self.frozen: set[str] = set()
        self.holds: dict[int, tuple] = {}        # seq -> (account, amount, internal receiver or None)
        self.capacity = 0
        self.cap_used: dict[str, int] = {}       # "YYYY-MM-DDTHH" -> final holds that hour
        self.confirmed_fraud: set = set()
        self.history: list[dict] = []
        self.events_by_seq: dict[int, dict] = {}
        self.decisions: dict[int, str] = {}
        self.rules: compiler.RulesetHandle | None = None
        self.ended = False

    # ------------------------------------------------------------------ sequencing
    def init_from_start(self, ev: dict) -> None:
        cfg = ev["config"]
        self.config = cfg
        self.gap_ms = cfg.get("gap_timeout_ms") or 1500
        self.capacity = cfg.get("hold_capacity_per_hour") or 0
        for a in cfg.get("accounts", []):
            self.opening[a["account_id"]] = a["balance"]
            self.balance[a["account_id"]] = a["balance"]

    def submit(self, ev: dict) -> "asyncio.Future | Reply":
        self.last_seen = time.monotonic()
        seq = ev["seq"]
        canon = canonical(ev)
        if seq in self.replies:
            if self.payloads.get(seq) == canon:
                return self.replies[seq]
            return Reply(409, {"error": "PAYLOAD_MISMATCH"})
        if seq in self.parked:
            if self.parked[seq][0] == canon:
                return self.parked[seq][2]
            return Reply(409, {"error": "PAYLOAD_MISMATCH"})
        if seq in self.given_up or seq < self.next_expected:
            return Reply(409, {"error": "STALE_SEQ"})
        fut = asyncio.get_running_loop().create_future()
        self.parked[seq] = (canon, ev, fut, time.monotonic())
        self._kick()
        return fut

    def _kick(self) -> None:
        if self.next_expected in self.parked:
            if not self.draining:
                self.draining = True
                asyncio.ensure_future(self._drain())
        else:
            self._arm_gap_timer()

    def _arm_gap_timer(self) -> None:
        if self.parked and self.next_expected not in self.parked and self.gap_task is None:
            self.gap_task = asyncio.ensure_future(self._gap_wait(self.next_expected))

    async def _gap_wait(self, waiting_for: int) -> None:
        try:
            await asyncio.sleep(self.gap_ms / 1000.0)
        except asyncio.CancelledError:
            return
        self.gap_task = None
        if self.next_expected == waiting_for and waiting_for not in self.parked and self.parked and not self.draining:
            # give up every missing seq before the earliest waiting one at once, so consecutive
            # lost events cost one gap timeout in total, not one each
            first_waiting = min(self.parked)
            lost = list(range(self.next_expected, first_waiting))
            log.info("session %s: giving up seq %s", self.id, lost)
            self.given_up.update(lost)
            self.next_expected = first_waiting
        self._kick()

    async def _drain(self) -> None:
        try:
            if self.gap_task is not None:
                self.gap_task.cancel()
                self.gap_task = None
            while self.next_expected in self.parked:
                seq = self.next_expected
                canon, ev, fut, arrived = self.parked[seq]
                try:
                    reply = await self.process(ev, arrived)
                except Exception:  # never leave a request hanging, and never pretend success on money
                    log.exception("session %s seq %s: processing failed", self.id, seq)
                    if ev.get("type") in MONEY_IN or ev.get("type") in MONEY_OUT:
                        reply = Reply(500, {"error": "INTERNAL_ERROR"})
                    else:
                        reply = Reply(200, ack())   # the correct answer for every non-money event
                self.replies[seq] = reply
                self.payloads[seq] = canon
                del self.parked[seq]
                self.next_expected = seq + 1
                if not fut.done():
                    fut.set_result(reply)
        finally:
            self.draining = False
        self._arm_gap_timer()

    # ------------------------------------------------------------------ processing
    async def process(self, ev: dict, arrived: float | None = None) -> Reply:
        etype = ev["type"]
        t = parse_ts(ev["ts"])
        seq = ev["seq"]
        if etype == "SESSION_START":
            self.rules = compiler.start(ev["config"]["rules"], None)
            reply = Reply(200, ack())
        elif etype == "RULES_UPDATE":
            self.rules = compiler.start(ev["rules"], self.rules)
            reply = Reply(200, ack())
        elif etype in MONEY_IN:
            reply = self._money_in(ev)
        elif etype in MONEY_OUT:
            reply = await self._money_out(ev, t, arrived)
        else:
            if etype == "ANALYST_VERDICT":
                self._verdict(ev)
            elif etype == "SESSION_END":
                self.ended = True
            reply = Reply(200, ack())
        self.history.append({"ev": ev, "t": t, "type": etype})
        self.events_by_seq[seq] = ev
        if reply.status == 200:
            self.decisions[seq] = reply.body.get("decision")
        return reply

    def _money_in(self, ev: dict) -> Reply:
        acct = ev["account_id"]
        self.balance[acct] = self.balance.get(acct, 0) + ev["amount"]
        return Reply(200, {
            "decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "actions": [],
            "balance_after": self.balance[acct],
            "explanation": f"Incoming {ev['type']} of {ev['amount']} Taka credited; incoming money is always approved.",
        })

    async def _money_out(self, ev: dict, t: int, arrived: float | None = None) -> Reply:
        acct = ev["account_id"]
        amount = ev["amount"]
        avail = self.balance.get(acct, 0)
        if acct in self.frozen:
            return Reply(200, {
                "decision": "DECLINE", "reason_codes": ["ACCOUNT_FROZEN"], "matched_rules": [], "actions": [],
                "balance_after": avail, "explanation": f"Account {acct} is frozen; every money-out event is declined.",
            })
        if avail < amount:
            return Reply(200, {
                "decision": "DECLINE", "reason_codes": ["INSUFFICIENT_FUNDS"], "matched_rules": [], "actions": [],
                "balance_after": avail,
                "explanation": f"Available balance {avail} is lower than the amount {amount}.",
            })

        wait = RULES_WAIT_S
        if arrived is not None:   # time already spent waiting for earlier seqs counts against the budget
            wait = max(0.0, min(RULES_WAIT_S, ANSWER_BY_S - (time.monotonic() - arrived)))
        rs = await self.rules.get(wait) if self.rules else compiler.empty()
        ctx = FactContext(ev, t, self.history, avail, self)
        res = evaluate(rs, ctx.get)
        facts = {}
        for name in rs.fact_names():
            v = ctx.get(name)
            facts[name] = None if v is MISSING else v

        decision = res.decision
        reasons = list(res.reason_codes)
        hour = ev["ts"][:13]
        capacity_note = ""
        if decision == "HOLD":
            if self.cap_used.get(hour, 0) >= self.capacity:
                decision = "APPROVE"
                reasons = ["HOLD_CAPACITY_EXCEEDED"]
                capacity_note = " Analyst capacity for this hour is used up, so the hold became an approval."
            else:
                self.cap_used[hour] = self.cap_used.get(hour, 0) + 1
        actions = []
        if decision == "DECLINE" and res.freeze:
            actions = [{"type": "FREEZE", "account_id": acct}]
            self.frozen.add(acct)

        internal_to = None
        if ev["type"] == "TRANSFER" and ev.get("rail") == "INTERNAL":
            internal_to = get_path(ev, "counterparty.account_id")
            internal_to = None if internal_to is MISSING else internal_to
        if decision == "APPROVE":
            self.balance[acct] = avail - amount
            if internal_to is not None:
                self.balance[internal_to] = self.balance.get(internal_to, 0) + amount
        elif decision == "HOLD":
            self.balance[acct] = avail - amount
            self.holds[ev["seq"]] = (acct, amount, internal_to)

        if res.matched:
            why = f"{res.decision} by {', '.join(res.matched)} ({', '.join(res.reason_codes)})"
        else:
            why = f"No rule matched; default {rs.default_decision} ({rs.default_reason})"
        fact_txt = ", ".join(f"{k}={_fmt(v)}" for k, v in facts.items())
        explanation = f"{why}; facts: {fact_txt or 'none'}.{capacity_note}"
        if actions:
            explanation += f" Account {acct} frozen."
        return Reply(200, {
            "decision": decision, "reason_codes": reasons, "matched_rules": list(res.matched),
            "actions": actions, "balance_after": self.balance[acct], "facts": facts,
            "explanation": explanation,
        })

    def _verdict(self, ev: dict) -> None:
        ref = ev["ref_seq"]
        verdict = ev["verdict"]
        hold = self.holds.pop(ref, None) if ref < ev["seq"] else None
        if hold is not None:
            acct, amount, internal_to = hold
            if verdict == "FRAUD":
                self.balance[acct] = self.balance.get(acct, 0) + amount
            else:
                if internal_to is not None:
                    self.balance[internal_to] = self.balance.get(internal_to, 0) + amount
        ref_ev = self.events_by_seq.get(ref)
        if verdict == "FRAUD" and ref_ev is not None and ref_ev.get("type") == "TRANSFER":
            payee = get_path(ref_ev, "counterparty.account_id")
            if payee is not MISSING:
                self.confirmed_fraud.add(payee)


def _fmt(v) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, str):
        return f'"{v}"'
    return str(v)
