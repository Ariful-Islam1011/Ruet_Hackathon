"""Deterministic parser for the outcome words of a rule (Rule Language §1.7, outcome table).

The desk always says the outcome with fixed words, so these regexes are reliable.
They also mark the character spans of the outcome so the condition parser can cut them out.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

DECISION_RE = re.compile(r"\b(approve|hold|decline)\b(?:\s+(?:it|this|the\s+(?:payment|event|transaction)))?", re.I)
REASON_PATTERNS = [
    (re.compile(r"\bas\s+(?:an?\s+)?account\s+takeovers?\b", re.I), "ACCOUNT_TAKEOVER"),
    (re.compile(r"\bas\s+(?:an?\s+)?mule\s+activity\b", re.I), "MULE_ACTIVITY"),
    (re.compile(r"\bas\s+(?:an?\s+)?social\s+engineering\s+scams?\b", re.I), "SOCIAL_ENGINEERING_SCAM"),
    (re.compile(r"\bas\s+(?:an?\s+)?card\s+testing\b", re.I), "CARD_TESTING"),
    (re.compile(r"\bas\s+(?:an?\s+)?dormant\s+reactivations?\b", re.I), "DORMANT_REACTIVATION"),
    (re.compile(r"\bwith\s+no\s+fraud\s+reason\b", re.I), "NONE"),
]
FREEZE_RE = re.compile(r"\bfreez(?:e|ing)\s+the\s+account\b", re.I)
STOP_RE = re.compile(r"\b(?:don['’]t|do\s+not)\s+check\s+any\s+further\s+rules\b", re.I)
CONTINUE_RE = re.compile(r"\bkeep\s+checking\s+the\s+rest\b", re.I)
ANALYSTS_RE = re.compile(r"\b(?:for|to)\s+the\s+analysts\b", re.I)


@dataclass
class Outcome:
    decision: str | None = None
    reason: str | None = None
    freeze: bool = False
    stop: bool | None = None
    spans: list = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return self.decision is not None and self.reason is not None and self.stop is not None


def _decision_matches(text: str):
    """Decision words used as an outcome (not e.g. 'a hold' inside a condition)."""
    out = []
    for m in DECISION_RE.finditer(text):
        word = m.group(1).lower()
        tail = text[m.end():m.end() + 60]
        has_it = bool(re.match(r"\s+(?:it|this|the\s+(?:payment|event|transaction))", text[m.start() + len(m.group(1)):], re.I))
        near_reason = any(p.match(tail.lstrip(" ,")) for p, _ in REASON_PATTERNS) or bool(
            re.match(r"\s*(?:it\s+)?(?:for|to)\s+the\s+analysts", tail, re.I))
        if has_it or near_reason:
            out.append((m, word.upper()))
    return out


def parse(text: str) -> Outcome:
    o = Outcome()
    decs = _decision_matches(text)
    if decs:
        m, word = decs[0]
        o.decision = word
        o.spans.append(m.span())
    for pat, code in REASON_PATTERNS:
        m = pat.search(text)
        if m:
            o.reason = code
            o.spans.append(m.span())
            break
    m = FREEZE_RE.search(text)
    if m:
        o.freeze = True
        o.spans.append(m.span())
    m = STOP_RE.search(text)
    if m:
        o.stop = True
        o.spans.append(m.span())
    else:
        m = CONTINUE_RE.search(text)
        if m:
            o.stop = False
            o.spans.append(m.span())
    m = ANALYSTS_RE.search(text)
    if m:
        o.spans.append(m.span())
    if o.decision != "DECLINE":
        o.freeze = False
    return o
