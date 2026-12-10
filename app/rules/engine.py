"""Compiled rule representation and exact evaluation (Rule Language §1.3-1.5)."""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field

from ..common import MISSING, is_num

SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


@dataclass
class CompiledRule:
    id: str
    priority: int
    when: dict
    decision: str
    reason: str
    freeze: bool = False
    stop: bool = False
    source: str = ""          # "llm" | "parser" | "cache" (for logs)


@dataclass
class Ruleset:
    version: str
    default_decision: str
    default_reason: str
    rules: list = field(default_factory=list)   # enabled CompiledRule, evaluation order
    failed: bool = False

    def fact_names(self) -> list:
        names: dict = {}
        for r in self.rules:
            _collect(r.when, names)
        return [n for n in names if not n.startswith("event.")]


def empty_ruleset() -> Ruleset:
    return Ruleset("none", "APPROVE", "NONE", [])


def _collect(cond, out: dict):
    if not isinstance(cond, dict):
        return
    if "all" in cond or "any" in cond:
        for c in cond.get("all", cond.get("any")) or []:
            _collect(c, out)
    elif "not" in cond:
        _collect(cond["not"], out)
    elif "fact" in cond:
        out.setdefault(cond["fact"], None)


def _jtype(v) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if is_num(v):
        return "num"
    if isinstance(v, str):
        return "str"
    if isinstance(v, list):
        return "arr"
    if isinstance(v, dict):
        return "obj"
    return "other"


def _same(a, b) -> bool:
    return _jtype(a) == _jtype(b) and a == b


def _norm(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def eval_leaf(fv, op: str, value) -> bool:
    if op == "is_missing":
        return fv is MISSING
    if fv is MISSING:
        return False
    if op == "eq":
        return _same(fv, value)
    if op == "neq":
        return _jtype(fv) == _jtype(value) and fv != value
    if op in ("gt", "gte", "lt", "lte"):
        if not (is_num(fv) and is_num(value)):
            return False
        if op == "gt":
            return fv > value
        if op == "gte":
            return fv >= value
        if op == "lt":
            return fv < value
        return fv <= value
    if op in ("in", "not_in"):
        if not isinstance(value, list) or isinstance(fv, (list, dict)):
            return False
        hit = any(_same(fv, e) for e in value)
        return hit if op == "in" else not hit
    if op == "contains_any":
        if not isinstance(fv, str) or not isinstance(value, list):
            return False
        nf = _norm(fv)
        return any(isinstance(e, str) and _norm(e) in nf for e in value)
    return False


def eval_cond(cond, get) -> bool:
    if not isinstance(cond, dict):
        return False
    if "all" in cond:
        return all(eval_cond(c, get) for c in (cond["all"] or []))
    if "any" in cond:
        return any(eval_cond(c, get) for c in (cond["any"] or []))
    if "not" in cond:
        return not eval_cond(cond["not"], get)
    if "fact" in cond:
        return eval_leaf(get(cond["fact"]), cond.get("op"), cond.get("value"))
    return False


@dataclass
class Evaluation:
    decision: str
    reason_codes: list
    matched: list
    freeze: bool


def combine(matched: list, rs: Ruleset) -> Evaluation:
    """How several matched rules give one outcome. Kept in one place on purpose:
    the strictest decision wins (DECLINE > HOLD > APPROVE); reason_codes come only from the
    matched rules whose decision is that winning decision, in evaluation order (organizer clarification)."""
    if not matched:
        return Evaluation(rs.default_decision, [rs.default_reason or "NONE"], [], False)
    decision = max((r.decision for r in matched), key=lambda d: SEVERITY.get(d, 0))
    reasons = []
    for r in matched:
        if r.decision != decision:
            continue
        if r.reason and r.reason != "NONE" and r.reason not in reasons:
            reasons.append(r.reason)
    if not reasons:
        reasons = ["NONE"]
    freeze = decision == "DECLINE" and any(r.decision == "DECLINE" and r.freeze for r in matched)
    return Evaluation(decision, reasons, [r.id for r in matched], freeze)


def evaluate(rs: Ruleset, get) -> Evaluation:
    matched = []
    for r in rs.rules:
        if eval_cond(r.when, get):
            matched.append(r)
            if r.stop:
                break
    return combine(matched, rs)
