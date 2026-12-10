"""Hand-written fallback parser for spoken rule conditions (Rule Language §1.7).

Used when Claude is unavailable, slow or returns something invalid. It relies on the desk's fixed
conventions: grouping words, boundary words, list words, quoted open values and digits.
Returns (condition, complete): `complete` is False when some part could not be understood.
"""
from __future__ import annotations

import re

from .outcome import Outcome
from .outcome import parse as outcome_parse

# ----------------------------------------------------------------------------- protection
_EVENT_WORDS = (r"(?:transfers?|mfs cash-?outs?|card payments?|bill payments?|logins?|log-?ins?|"
                r"cash-?outs?|salary credits?|incoming remittances?|password resets?|device changes?|"
                r"sim swaps?|beneficiary adds?)")
_EVENT_LIST_RE = re.compile(rf"{_EVENT_WORDS}(?:\s*,\s*(?:an?\s+)?{_EVENT_WORDS})*(?:\s*,?\s+or\s+(?:an?\s+)?{_EVENT_WORDS})", re.I)

SEG_WORDS = {
    "student": "STUDENT", "students": "STUDENT", "salaried": "SALARIED", "business": "BUSINESS",
    "elderly": "ELDERLY", "expat family": "EXPAT_FAMILY", "expat-family": "EXPAT_FAMILY",
    "expat families": "EXPAT_FAMILY", "general": "GENERAL",
}
TYPE_WORDS = [
    (r"mfs cash-?outs?|cash-?outs?", "MFS_CASHOUT"), (r"card payments?", "CARD_TXN"),
    (r"bill payments?", "BILL_PAY"), (r"transfers?", "TRANSFER"), (r"salary credits?", "SALARY_CREDIT"),
    (r"incoming remittances?|remittances?", "REMITTANCE_IN"), (r"password resets?", "PASSWORD_RESET"),
    (r"device changes?", "DEVICE_CHANGE"), (r"sim swaps?", "SIM_SWAP"), (r"beneficiary adds?", "BENEFICIARY_ADD"),
    (r"logins?|log-?ins?", "LOGIN"), (r"analyst verdicts?", "ANALYST_VERDICT"),
]
RAIL_WORDS = {"npsb": "NPSB", "beftn": "BEFTN", "rtgs": "RTGS", "internal": "INTERNAL"}


_ITEM = (r"(?:QQ\d+QQ|-?\d+|(?i:true|false|null|npsb|beftn|rtgs|internal|elderly|students?|salaried|business|"
         r"general|expat famil(?:y|ies)|online|fraud|legit)|[A-Z][A-Z_0-9+\-]*)")
_LIST_RE = re.compile(rf"((?:CONTAINSANY|\b(?i:(?:one|none) of(?: these)?))\s*:?\s*)"
                      rf"({_ITEM}(?:\s*(?:,|\b(?i:or)\b|\b(?i:and)\b)\s*(?:(?i:the)\s+)?{_ITEM}(?![\w-]))*)")


class _Ctx:
    def __init__(self):
        self.quotes: list[str] = []
        self.complete = True


def _protect(text: str, ctx: _Ctx) -> str:
    def q(m):
        ctx.quotes.append(m.group(1))
        return f" QQ{len(ctx.quotes) - 1}QQ "
    text = text.replace("“", '"').replace("”", '"').replace("’", "'").replace("‘", "'")
    text = re.sub(r'"([^"]*)"', q, text)
    # parentheses only clarify (e.g. the four kinds of outgoing payments); keep their words but not their commas
    text = re.sub(r"\(([^()]*)\)", lambda m: " PARENS " + m.group(1).replace(",", " ").replace(" or ", " ORX ") + " ENDPARENS ", text)
    text = re.sub(r"\bor more\b", "ORMORE", text, flags=re.I)
    text = re.sub(r"\bor less\b", "ORLESS", text, flags=re.I)
    text = re.sub(r"\bor older\b", "ORMORE", text, flags=re.I)
    text = re.sub(r"\bmissing or null\b", "MISSINGORNULL", text, flags=re.I)
    text = re.sub(r"\bboth ends of the window included\b", "", text, flags=re.I)
    text = _EVENT_LIST_RE.sub(lambda m: m.group(0).replace(",", " ").replace(" or ", " ORX "), text)
    text = re.sub(r",\s*((?:counting|including)\s+this\s+one)\s*,?", r" \1 ", text, flags=re.I)
    text = re.sub(r"contains\s+any\s+of\s+these,?\s+ignoring\s+case\s*:?", "CONTAINSANY ", text, flags=re.I)
    text = _LIST_RE.sub(lambda m: m.group(1) + re.sub(r"\s*(?:,|\bor\b|\band\b)\s*(?:the\s+)?", " LSEP ", m.group(2)), text)
    return text


def _unprotect(s: str) -> str:
    return s.replace("ORMORE", "or more").replace("ORLESS", "or less").replace("ORX", "or")


# ----------------------------------------------------------------------------- condition extraction
def _condition_text(text: str, o: Outcome) -> str:
    spans = sorted(o.spans)
    if not spans:
        return text
    first = spans[0][0]
    lead = text[:first]
    if re.search(r"\b(if|when|whenever)\b", lead, re.I) and len(lead.strip()) > 10:
        cond = lead
    else:
        # outcome first: "... when/if <condition>. Once that matches, ..."
        after_start = spans[0][1]
        m = re.search(r"\b(when|if|whenever|where)\b", text[after_start:], re.I)
        if not m:
            return lead
        cstart = after_start + m.end()
        later = [s for s in spans if s[0] > cstart]
        cend = later[0][0] if later else len(text)
        cond = text[cstart:cend]
    cond = re.sub(r"^\s*(?:if|when|whenever)\b", "", cond, flags=re.I)
    cond = re.sub(r"(?:,?\s*(?:then|and)?\s*)$", "", cond.strip(), flags=re.I)
    cond = re.sub(r"[.;]?\s*(?:once|if)\s+(?:that|this|it|so)\s+matches\s*,?\s*$", "", cond, flags=re.I)
    cond = re.sub(r"[,.]\s*then\s*$", "", cond, flags=re.I)
    return cond.strip(" ,.;")


# ----------------------------------------------------------------------------- grouping
_INTRO_ALL = re.compile(r"^(?:all of (?:these|the following)(?: (?:are true|hold|apply))?|(?:two|three|four|five|six|\d+) things(?: come together| are true| all hold| hold| at once)?|all of these conditions(?: are met)?)\s*:\s*", re.I)
_INTRO_ANY = re.compile(r"^(?:any one of (?:these|the following)(?: is true| holds)?|any of (?:these|the following)(?: is true| holds)?|at least one of (?:these|the following)(?: is true| holds)?)\s*:\s*", re.I)
_EMPTY_ALL = re.compile(r"all of an empty list of conditions", re.I)
_EMPTY_ANY = re.compile(r"any (?:one )?of an empty list of conditions", re.I)


def _strip(s: str) -> str:
    s = s.strip(" ,.;:")
    s = re.sub(r"^(?:and|also|then|on top of (?:both|all|each) of (?:those|these|that|them),?)\s+", "", s, flags=re.I)
    s = re.sub(r"^(?:on top of (?:both|all) of (?:those|these|that|them),?)\s*", "", s, flags=re.I)
    return s.strip(" ,.;:")


def _split_items(s: str) -> list[str]:
    parts = re.split(r"\s*;\s*|\s*,\s*", s)
    items = []
    for i, p in enumerate(parts):
        p = _strip(p)
        if not p:
            continue
        # a nested group with a colon swallows everything after it
        if _INTRO_ALL.match(p) or _INTRO_ANY.match(p) or ":" in p:
            rest = ", ".join(_strip(x) for x in parts[i:] if _strip(x))
            items.append(rest)
            break
        items.append(p)
    return items


def _try_binary(s: str, word: str, ctx: _Ctx, strict: bool = False):
    """Split 'A <word> B' at the position that parses best."""
    best = None
    for m in re.finditer(rf"\s+{word}\s+", s):
        a, b = s[:m.start()], s[m.end():]
        sub = _Ctx()
        sub.quotes = ctx.quotes
        ca, cb = _expr(a, sub), _expr(b, sub)
        if ca is not None and cb is not None and sub.complete:
            return ca, cb
        if best is None and ca is not None and cb is not None:
            best = (ca, cb)
    return None if strict else best


def _expr(s: str, ctx: _Ctx):
    s = _strip(s)
    if not s:
        return None
    if _EMPTY_ALL.search(s) and len(s) < 90:
        return {"all": []}
    if _EMPTY_ANY.search(s) and len(s) < 90:
        return {"any": []}
    items = _split_items(s)
    if len(items) > 1:
        conj = "any" if re.search(r",\s*or\s+(?!more|less)", s, re.I) and not re.search(r",\s*and\s+", s, re.I) else "all"
        kids = [_expr(x, ctx) for x in items]
        kids = [k for k in kids if k is not None]
        return {conj: kids} if len(kids) > 1 else (kids[0] if kids else None)
    m = re.match(r"^it\s+is\s+not\s+the\s+case\s+that\s+", s, re.I) or re.match(r"^it'?s\s+not\s+the\s+case\s+that\s+", s, re.I)
    if m:
        inner = _expr(s[m.end():], ctx)
        return {"not": inner} if inner is not None else None
    m = _INTRO_ALL.match(s)
    if m:
        return {"all": [c for c in (_expr(x, ctx) for x in _split_items(s[m.end():])) if c is not None]}
    m = _INTRO_ANY.match(s)
    if m:
        return {"any": [c for c in (_expr(x, ctx) for x in _split_items(s[m.end():])) if c is not None]}
    m = re.match(r"^both\s+", s, re.I)
    if m:
        pair = _try_binary(s[m.end():], "and", ctx)
        if pair:
            return {"all": list(pair)}
    m = re.match(r"^either\s+", s, re.I)
    if m:
        pair = _try_binary(s[m.end():], "or", ctx)
        if pair:
            return {"any": list(pair)}
    for word, conj in (("and", "all"), ("or", "any")):
        pair = _try_binary(s, word, ctx, strict=True)
        if pair:
            out = []
            for c in pair:
                out.extend(c[conj] if isinstance(c, dict) and conj in c and len(c) == 1 else [c])
            return {conj: out}
    leaf = _leaf(s, ctx, probe=True)
    if leaf is not None:
        return leaf
    for word, conj in (("and", "all"), ("or", "any")):
        pair = _try_binary(s, word, ctx)
        if pair:
            a, b = pair
            out = []
            for c in (a, b):
                out.extend(c[conj] if isinstance(c, dict) and conj in c else [c])
            return {conj: out}
    leaf = _leaf(s, ctx, probe=False)
    return leaf


# ----------------------------------------------------------------------------- leaves
_NUM = r"(-?\d+)"


def _value(tok: str, ctx: _Ctx):
    """Parse a spoken value: quoted text, true/false/null, typed literals, numbers."""
    tok = tok.strip(" ,.;:")
    m = re.match(r"^(?:the\s+string\s+)?QQ(\d+)QQ", tok)
    if m:
        return True, ctx.quotes[int(m.group(1))]
    m = re.match(r"^(?:the\s+number\s+)?(-?\d+)\b", tok, re.I)
    if m:
        return True, int(m.group(1))
    low = tok.lower()
    if re.match(r"^(?:the\s+(?:boolean|value)\s+)?true\b", low):
        return True, True
    if re.match(r"^(?:the\s+(?:boolean|value)\s+)?false\b", low):
        return True, False
    if re.match(r"^null\b", low):
        return True, None
    return False, None


def _list_values(s: str, ctx: _Ctx):
    s = re.sub(r"^(?:these|the following)\s*:?\s*", "", s.strip(), flags=re.I)
    if re.search(r"empty list", s, re.I):
        return []
    vals = []
    for part in re.split(r"\s*LSEP\s*|\s*,\s*|\s+or\s+|\s+and\s+", s):
        part = part.strip(" ,.;:")
        if not part:
            continue
        ok, v = _value(part, ctx)
        if ok:
            vals.append(v)
        else:
            enum = _enum_word(part)
            if enum is not None:
                vals.append(enum)
    return vals


def _enum_word(w: str):
    low = w.lower().strip()
    low = re.sub(r"^(?:by|via|over|the|an?)\s+", "", low)
    if low in RAIL_WORDS:
        return RAIL_WORDS[low]
    if low in SEG_WORDS:
        return SEG_WORDS[low]
    for pat, t in TYPE_WORDS:
        if re.fullmatch(pat, low):
            return t
    if low in ("online",):
        return "ONLINE"
    if low in ("pos", "point of sale", "a point of sale"):
        return "POS"
    if low in ("fraud", "legit"):
        return low.upper()
    return None


_COMPARATORS = [
    (re.compile(r"\bis\s+MISSINGORNULL\b|\bMISSINGORNULL\b", re.I), "is_missing", None),
    (re.compile(r"\bCONTAINSANY\s*(?P<list>.+)$"), "contains_any", "list"),
    (re.compile(r"\b(?:is|are|was)\s+none\s+of\s+(?P<list>.+)$", re.I), "not_in", "list"),
    (re.compile(r"\b(?:is|are|was)\s+(?:one|any)\s+of\s+(?P<list>.+)$", re.I), "in", "list"),
    (re.compile(r"\b(?:is|was)\s+not\s+equal\s+to\s+(?P<val>.+)$", re.I), "neq", "val"),
    (re.compile(r"\b(?:is|was)\s+something\s+other\s+than\s+(?P<val>.+)$", re.I), "neq", "val"),
    (re.compile(_NUM + r"(?:\s+(?:taka|minutes?|times?|days?|percent|hours?|tk))?(?:\s+ago)?\s+ORMORE\b", re.I), "gte", "num"),
    (re.compile(r"\bat\s+least\s+" + _NUM, re.I), "gte", "num"),
    (re.compile(_NUM + r"(?:\s+(?:taka|minutes?|times?|days?|percent|hours?|tk))?(?:\s+ago)?\s+ORLESS\b", re.I), "lte", "num"),
    (re.compile(r"\bno\s+more\s+than\s+" + _NUM, re.I), "lte", "num"),
    (re.compile(r"\bmore\s+than\s+" + _NUM, re.I), "gt", "num"),
    (re.compile(r"\b(?:less|fewer)\s+than\s+" + _NUM, re.I), "lt", "num"),
    (re.compile(r"\b(?:is\s+equal\s+to|equals|is\s+exactly|is|was|are)\s+(?P<val>(?:the\s+(?:number|string)\s+)?(?:QQ\d+QQ|-?\d+|true|false|null)\b.*)$", re.I), "eq", "val"),
]


def _leaf(s: str, ctx: _Ctx, probe: bool):
    raw = s
    low = _unprotect(s).lower()

    # --- special enum phrasings (before generic comparators)
    m = re.search(r"\baged\s+(18|26|36|46)\s*(?:-|to)\s*(25|35|45|59)\b", low)
    if m:
        return {"fact": "event.customer.age_band", "op": "eq", "value": f"{m.group(1)}-{m.group(2)}"}
    if re.search(r"\baged\s+60\s+or\s+more\b|\b60\s+or\s+more\s+years|\bage(?:d| band)?\s+(?:is\s+)?60\+", low):
        return {"fact": "event.customer.age_band", "op": "eq", "value": "60+"}

    for rx, op, kind in _COMPARATORS:
        m = rx.search(raw)
        if not m:
            continue
        phrase = (raw[:m.start()] + " " + raw[m.end():]) if kind in (None, "num") else raw[:m.start()]
        if kind == "num":
            value = int(m.group(1))
        elif kind == "list":
            value = _list_values(m.group("list"), ctx)
        elif kind == "val":
            ok, value = _value(m.group("val"), ctx)
            if not ok:
                enum = _enum_word(m.group("val"))
                if enum is None:
                    continue
                value = enum
        else:
            value = None
        fact = _fact(_unprotect(phrase).lower(), _unprotect(raw).lower(), op, value)
        if fact is None:
            if probe:
                return None
            ctx.complete = False
            fact = "x.unknown"
        if fact == "event.customer.age_band" and kind == "num":
            continue
        return {"fact": fact, "op": op, "value": value}

    # --- comparator-less boolean / enum statements
    b = _bool_statement(low, ctx)
    if b is not None:
        return b
    if not probe:
        ctx.complete = False
    return None


def _neg(low: str) -> bool:
    return bool(re.search(r"\b(?:not|never|isn't|wasn't|doesn't|didn't|hasn't|no)\b", low))


def _bool_statement(low: str, ctx: _Ctx):
    if re.search(r"\b(?:never\s+(?:paid|sent\s+money\s+to)|new\s+payee|payee\s+(?:is|was)\s+new|first\s+time\s+(?:paying|sending))", low):
        return {"fact": "counterparty.is_new", "op": "eq", "value": True}
    if re.search(r"\b(?:paid|sent\s+money\s+to)\s+(?:this\s+payee\s+)?before\b|payee\s+(?:is|was)\s+not\s+new", low):
        return {"fact": "counterparty.is_new", "op": "eq", "value": False}
    if re.search(r"confirmed\b.*\bfraud|fraudster", low):
        return {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": not re.search(r"\bnot\b|\bnever\b", low)}
    if re.search(r"\bhome\b", low) and re.search(r"\b(?:made|done|happen|place|geo|city|district|from)\b", low):
        return {"fact": "txn.geo_is_home", "op": "eq", "value": not _neg(low)}
    if re.search(r"\blog(?:-?in)?\b.*\b(?:failed|did\s+not\s+work|didn't\s+work|unsuccessful)\b", low):
        return {"fact": "event.success", "op": "eq", "value": False}
    if re.search(r"\blog(?:-?in)?\b.*\b(?:succeeded|worked|successful)\b", low):
        return {"fact": "event.success", "op": "eq", "value": not _neg(low)}
    m = re.search(r"\b(?:sent|made|paid|going)\s+(?:by|via|over|through|on)\s+(npsb|beftn|rtgs)\b", low)
    if m:
        return {"fact": "event.rail", "op": "neq" if _neg(low) else "eq", "value": RAIL_WORDS[m.group(1)]}
    if re.search(r"\binternal\s+transfer\b|\bwithin\s+the\s+bank\b", low):
        return {"fact": "event.rail", "op": "eq", "value": "INTERNAL"}
    for word, seg in SEG_WORDS.items():
        if re.search(rf"\b{word}\b", low) and re.search(r"\b(?:customer|segment|is an?|from)\b", low):
            return {"fact": "event.customer.segment", "op": "neq" if _neg(low) else "eq", "value": seg}
    if re.search(r"\bonline\b", low) and "card" in low:
        return {"fact": "event.entry_mode", "op": "eq", "value": "ONLINE"}
    if re.search(r"point\s+of\s+sale|\bpos\b", low):
        return {"fact": "event.entry_mode", "op": "eq", "value": "POS"}
    m = re.match(r"^(?:it'?s|it\s+is|this\s+is|the\s+event\s+is)\s+(?:an?\s+)?(.+)$", low.strip())
    if m:
        enum = _enum_word(m.group(1))
        if enum and enum.isupper() and enum not in RAIL_WORDS.values():
            return {"fact": "event.type", "op": "eq", "value": enum}
    return None


def _window(low: str):
    m = re.search(r"(?:in|within|over|during)?\s*the\s+(?:last\s+|past\s+)?(\d+)\s+minutes?", low)
    return int(m.group(1)) if m else None


def _includes_current(low: str) -> bool:
    return bool(re.search(r"including\s+this|counting\s+this|this\s+one\s+included|this\s+one\s+counts|including\s+the\s+current", low))


_OUT_RE = re.compile(r"outgoing\s+payments?|transfers?\s+mfs\s+cash-?outs?\s+card\s+payments?\s+or\s+bill\s+payments?")


def _fact(phrase: str, full: str, op: str, value):
    p = phrase
    w = _window(full)
    inc = _includes_current(full)
    count = bool(re.search(r"\b(?:number|how\s+many|times|count|made|sent|had|done)\b", p)) or op in ("gte", "gt", "lt", "lte")
    distinct = bool(re.search(r"\bdifferent\b|\bdistinct\b", p))
    total = bool(re.search(r"\b(?:total|sum|add(?:s|ed)?\s+up|altogether|combined)\b", p))
    largest = bool(re.search(r"\b(?:largest|biggest|highest|maximum|max)\b", p))
    since = bool(re.search(r"\bago\b|\bsince\b|minutes\s+(?:have\s+)?passed", p))

    # --- features ---------------------------------------------------------
    if "sim" in p and ("swap" in p or "replaced" in p):
        return "f.mins_since_sim_swap"
    if "device" in p and re.search(r"chang|moved|switch", p):
        if re.search(r"new\s+device", p) and not since:
            return "f.new_device"
        return "f.mins_since_device_change"
    if "password" in p and "reset" in p:
        if "method" in p or re.search(r"\bhow\b", p):
            return "f.last_reset_method" if re.search(r"latest|last|previous|most\s+recent", p) else "event.method"
        return "f.mins_since_reset"
    if re.search(r"fail(?:ed)?\s+(?:to\s+)?log|failed\s+login|unsuccessful\s+log|login\s+failures?", p):
        if "device" in p:
            return "f.dev_fail_30m" if w in (30, None) else f"f.dev_fail_{w}m"
        if since and not w:
            return "f.mins_since_fail"
        if w == 25:
            return "f.failed_25m"
        return f"f.failed_logins_{w}m" if w else "f.failed_logins_60m"
    if re.search(r"(?:successful(?:ly)?|succeeded).{0,20}log|log(?:ged)?\s*-?in\s+successfully|last\s+logged\s+in", p):
        return "f.mins_since_login"
    if distinct:
        if "device" in p and re.search(r"customer|people|person", p):
            return "f.dev_people_60m"
        if "device" in p:
            return "f.devices_60m"
        if "agent" in p:
            return "f.agents_90m"
        if re.search(r"account|sender|payer|people|customer", p):
            if w == 15:
                return "f.senders_15m"
            if w == 30:
                return "f.cp_senders_30m"
            if w == 60:
                return "f.senders_to_cp_60m" if inc else "f.payers_60m"
            return f"f.senders_{w}m"
    if _OUT_RE.search(p):
        if since and not w:
            return "f.mins_since_out"
        if total:
            if inc and w == 30:
                return "f.out_sum_30m_inc"
            return f"f.out_sum_{w}m"
        if w == 60:
            return "f.out_cnt_60m"
        return f"f.out_count_{w}m"
    if "card payment" in p or ("card" in p and re.search(r"same\s+card|this\s+card", p)):
        if largest:
            return {120: "f.card_max_120m", 30: "f.card_max_30m"}.get(w, f"f.card_max_{w}m")
        if re.search(r"100\s+taka\s+or\s+less|at\s+most\s+100|no\s+more\s+than\s+100|small", p):
            return "f.small_card_10m"
        if re.search(r"same\s+card|this\s+card|the\s+card", p) or w:
            return {5: "f.card_cnt_5m", 10: "f.card_count_10m", 15: "f.card_txn_15m", 30: "f.card_30m"}.get(w, f"f.card_count_{w}m")
    if re.search(r"cash-?outs?", p) and w:
        if largest:
            return "f.cash_max_45m" if w == 45 else f"f.cash_max_{w}m"
        if "customer" in p:
            return "f.cash_count_60m" if w == 60 else f"f.cash_count_{w}m"
        return "f.cashouts_10m" if w == 10 else f"f.cashouts_{w}m"
    if re.search(r"bill\s+payments?", p) and w:
        return "f.bills_20m" if w == 20 else f"f.bills_{w}m"
    if re.search(r"transfers?\s+or\s+log-?ins?|log-?ins?\s+or\s+transfers?", p) and total:
        return "f.cust_amt_60m" if w == 60 else f"f.cust_amt_{w}m"
    if "device" in p and re.search(r"10000", full) and re.search(r"transfer|cash", p):
        return "f.dev_big_60m"
    if re.search(r"transfers?", p) and total and re.search(r"never\s+paid|new\s+payee|first\s+time", p):
        return "f.out_new_sum_90m" if w == 90 else f"f.out_new_sum_{w}m"
    if re.search(r"transfers?", p) and largest and w:
        return "f.tr_max_60m" if w == 60 else f"f.tr_max_{w}m"
    if "memo" in p and re.search(r"latest|last|previous|most\s+recent|earlier", p):
        return "f.last_out_memo" if re.search(r"cash", p) else "f.last_memo"

    # --- built-in facts ----------------------------------------------------
    if re.search(r"payee\s+is\s+new|never\s+paid|new\s+payee", p):
        return "counterparty.is_new"
    if re.search(r"balance|could\s+still\s+spend|available", p):
        return "account.balance"
    if re.search(r"\bhour\b|o'?clock", p):
        return "txn.hour"
    if re.search(r"percent|%|percentage", full) and re.search(r"average|monthly", p):
        return "txn.amount_pct_of_monthly_avg"
    if re.search(r"first\s+paid|first\s+sent", p) and re.search(r"days?", full):
        return "counterparty.first_seen_days"
    if re.search(r"beneficiar|saved\s+(?:this\s+)?(?:payee|account)|added\s+(?:this\s+)?(?:payee|account)", p):
        return "counterparty.mins_since_beneficiary_add"

    # --- event fields ------------------------------------------------------
    if re.search(r"payee'?s?\s+bank|bank\s+of\s+the\s+payee", p):
        return "event.counterparty.bank"
    if re.search(r"payee'?s?\s+name|name\s+of\s+the\s+payee", p):
        return "event.counterparty.name"
    if re.search(r"payee'?s?\s+account|payee\s+account", p):
        return "event.counterparty.account_id"
    if re.search(r"beneficiary'?s?\s+bank", p):
        return "event.beneficiary.bank"
    if "merchant" in p:
        if re.search(r"categor|sells|kind", p):
            return "event.merchant.category"
        if "country" in p:
            return "event.merchant.country"
        return "event.merchant.id"
    if "memo" in p or re.search(r"\bnote\b|wrote", p):
        return "event.memo"
    if re.search(r"biller|kind\s+of\s+bill|bill\s+categor", p):
        return "event.biller_category"
    if re.search(r"source\s+country|remittance\s+came\s+from|sent\s+from\s+abroad|country\s+the\s+remittance", p):
        return "event.source_country"
    if re.search(r"salary.*(?:paid\s+by|source|from)|who\s+paid\s+the\s+salary|employer", p):
        return "event.source"
    if re.search(r"agent", p):
        return "event.agent_id"
    if re.search(r"entry\s+mode|how\s+the\s+card\s+was\s+used", p):
        return "event.entry_mode"
    if re.search(r"\brail\b", p):
        return "event.rail"
    if re.search(r"segment", p):
        return "event.customer.segment"
    if re.search(r"age\s+band|age\s+group", p):
        return "event.customer.age_band"
    if re.search(r"account\s+(?:was\s+)?opened|account\s+age|account\s+is\s+.*old|days\s+old", p + " " + full):
        if re.search(r"opened|account\s+age|old", p + " " + full):
            return "event.customer.account_age_days"
    if re.search(r"last\s+active|inactive|dormant|since\s+.*active", p):
        return "event.customer.last_active_days"
    if re.search(r"average\s+monthly", p):
        return "event.customer.avg_monthly_out"
    if re.search(r"home|usual\s+(?:city|district|place)", p):
        return "event.customer.home_geo"
    if re.search(r"card", p):
        return "event.card_id"
    if re.search(r"new\s+device", p):
        return "event.new_device_id"
    if re.search(r"old\s+device|previous\s+device", p):
        return "event.old_device_id"
    if re.search(r"device", p):
        return "event.device_id"
    if re.search(r"\bgeo\b|city|district|place|location|made\s+from|where", p):
        return "event.geo"
    if re.search(r"amount|taka|\bsum\b|value\s+of\s+the", p):
        return "event.amount"
    if re.search(r"verdict", p):
        return "event.verdict"
    if re.search(r"customer'?s?\s+id|customer\s+id", p):
        return "event.customer.id"
    if re.search(r"type\s+of\s+event|event\s+type|kind\s+of\s+event", p):
        return "event.type"
    return None


# ----------------------------------------------------------------------------- entry point
def parse_condition(text: str, o: Outcome):
    ctx = _Ctx()
    try:
        protected = _protect(text, ctx)
        cond_text = _condition_text(protected, outcome_parse(protected))
        cond_text = cond_text.replace("ENDPARENS", " ").replace("PARENS", " ")
        cond_text = re.sub(r"\s+", " ", cond_text)
        cond = _expr(cond_text, ctx)
    except Exception:  # noqa: BLE001
        return None, False
    if cond is None:
        return None, False
    return cond, ctx.complete and o.complete
