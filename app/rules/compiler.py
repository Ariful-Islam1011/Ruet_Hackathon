"""Turn a spoken ruleset into compiled rules: Claude first, hand-written parser as fallback.

`start()` returns immediately with a handle; compilation runs in the background so the
SESSION_START / RULES_UPDATE request can be ACKed at once (ACK is always the expected answer).
"""
from __future__ import annotations

import asyncio
import logging

from ..common import DECISIONS, REASONS, is_int
from . import llm, outcome, parser
from .engine import CompiledRule, Ruleset, empty_ruleset

log = logging.getLogger("nightwatch.compiler")

OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}

# rule text -> (when, decision, reason, freeze, stop); spoken texts repeat across nights
_CACHE: dict[str, tuple] = {}


def empty() -> Ruleset:
    return empty_ruleset()


def valid_condition(c, depth: int = 0) -> bool:
    if depth > 12 or not isinstance(c, dict):
        return False
    if "all" in c or "any" in c:
        key = "all" if "all" in c else "any"
        return len(c) == 1 and isinstance(c[key], list) and all(valid_condition(x, depth + 1) for x in c[key])
    if "not" in c:
        return len(c) == 1 and valid_condition(c["not"], depth + 1)
    if not isinstance(c.get("fact"), str) or c.get("op") not in OPS:
        return False
    op, v = c["op"], c.get("value")
    if op in ("gt", "gte", "lt", "lte"):
        return is_int(v)
    if op in ("in", "not_in"):
        return isinstance(v, list)
    if op == "contains_any":
        return isinstance(v, list) and all(isinstance(x, str) for x in v)
    if op == "is_missing":
        return True
    return "value" in c


def _clean(c):
    if "all" in c:
        return {"all": [_clean(x) for x in c["all"]]}
    if "any" in c:
        return {"any": [_clean(x) for x in c["any"]]}
    if "not" in c:
        return {"not": _clean(c["not"])}
    return {"fact": c["fact"], "op": c["op"], "value": c.get("value")}


async def _llm_compile(text: str):
    for model in (llm.MODEL, llm.FALLBACK_MODEL):
        out = await llm.compile_text(text, model)
        if isinstance(out, dict) and valid_condition(out.get("when")):
            return out
        if out is not None:
            log.warning("invalid LLM output for rule (%s): %s", model, str(out)[:300])
    return None


def _from_parser(text: str):
    o = outcome.parse(text)
    cond, complete = parser.parse_condition(text, o)
    return cond, complete, o


async def compile_rule(rule: dict) -> CompiledRule:
    text = rule.get("text") or ""
    rid = rule.get("id")
    prio = rule.get("priority", 0)
    if text in _CACHE:
        when, dec, reason, freeze, stop = _CACHE[text]
        return CompiledRule(rid, prio, when, dec, reason, freeze, stop, "cache")

    pcond, pcomplete, o = _from_parser(text)
    out = await _llm_compile(text)

    if out is not None:
        when = _clean(out["when"])
        source = "llm"
        if pcomplete and pcond != when:
            log.info("rule %s: parser and LLM differ; using LLM.\n parser=%s\n llm=%s", rid, pcond, when)
    else:
        when = pcond if pcond is not None else {"any": []}
        source = "parser" if pcomplete else "parser-partial"
        log.warning("rule %s compiled by %s", rid, source)

    # outcome words are fixed vocabulary: the regex parser decides them, LLM fills gaps
    dec = o.decision or (out or {}).get("decision") or "APPROVE"
    reason = o.reason or (out or {}).get("reason") or "NONE"
    stop = o.stop if o.stop is not None else bool((out or {}).get("stop", False))
    freeze = o.freeze if o.decision else bool((out or {}).get("freeze", False))
    if dec not in DECISIONS:
        dec = "APPROVE"
    if reason not in REASONS:
        reason = "NONE"
    if dec != "DECLINE":
        freeze = False
    if source == "llm" or (source == "parser" and not llm.available()):
        _CACHE[text] = (when, dec, reason, freeze, stop)
    return CompiledRule(rid, prio, when, dec, reason, freeze, stop, source)


def _order(rules: list) -> list:
    return sorted(rules, key=lambda r: (r.priority if is_int(r.priority) else 0, r.id or ""))


def _base(raw: dict) -> Ruleset:
    d = raw.get("default") or {}
    return Ruleset(str(raw.get("version", "")), d.get("decision") or "APPROVE", d.get("reason") or "NONE", [])


def parse_only(raw: dict) -> Ruleset:
    """Synchronous parser-only compile, available instantly."""
    rs = _base(raw)
    rules = []
    for r in raw.get("rules") or []:
        if not isinstance(r, dict) or r.get("enabled") is not True:
            continue
        text = r.get("text") or ""
        if text in _CACHE:
            when, dec, reason, freeze, stop = _CACHE[text]
        else:
            when, _complete, o = _from_parser(text)
            when = when if when is not None else {"any": []}
            dec, reason = o.decision or "APPROVE", o.reason or "NONE"
            freeze, stop = (o.freeze and dec == "DECLINE"), bool(o.stop)
        rules.append(CompiledRule(r.get("id"), r.get("priority", 0), when, dec, reason, freeze, stop, "parser"))
    rs.rules = _order(rules)
    return rs


async def compile_ruleset(raw: dict) -> Ruleset:
    rs = _base(raw)
    enabled = [r for r in (raw.get("rules") or []) if isinstance(r, dict) and r.get("enabled") is True]
    compiled = await asyncio.gather(*(compile_rule(r) for r in enabled))
    rs.rules = _order(list(compiled))
    for r in rs.rules:
        log.info("compiled %s [%s]: when=%s then=%s/%s freeze=%s stop=%s",
                 r.id, r.source, r.when, r.decision, r.reason, r.freeze, r.stop)
    return rs


class RulesetHandle:
    def __init__(self, raw: dict, previous: "RulesetHandle | None"):
        self.raw = raw
        self.previous = previous
        try:
            self.quick = parse_only(raw)
        except Exception:  # noqa: BLE001
            log.exception("parser failed on ruleset")
            self.quick = previous.quick if previous else _base(raw)
        self.final: Ruleset | None = None
        self.task = asyncio.ensure_future(self._run())

    async def _run(self) -> Ruleset:
        try:
            self.final = await compile_ruleset(self.raw)
        except Exception:  # noqa: BLE001
            log.exception("ruleset compile failed; using parser result")
            self.final = self.quick
        return self.final

    async def get(self, timeout: float) -> Ruleset:
        if self.final is not None:
            return self.final
        try:
            return await asyncio.wait_for(asyncio.shield(self.task), timeout)
        except asyncio.TimeoutError:
            log.warning("ruleset %s still compiling; using parser result for this event", self.raw.get("version"))
            return self.quick


def start(raw: dict, previous: RulesetHandle | None) -> RulesetHandle:
    return RulesetHandle(raw if isinstance(raw, dict) else {}, previous)
