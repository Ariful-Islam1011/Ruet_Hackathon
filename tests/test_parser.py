import pytest

from app.rules import outcome, parser
from tests.rule_cases import CASES


@pytest.mark.parametrize("text,when,dec,reason,freeze,stop", CASES, ids=[f"case{i}" for i in range(len(CASES))])
def test_outcome(text, when, dec, reason, freeze, stop):
    o = outcome.parse(text)
    assert (o.decision, o.reason, o.freeze, o.stop) == (dec, reason, freeze, stop)


@pytest.mark.parametrize("text,when,dec,reason,freeze,stop", CASES, ids=[f"case{i}" for i in range(len(CASES))])
def test_condition(text, when, dec, reason, freeze, stop):
    cond, _complete = parser.parse_condition(text, outcome.parse(text))
    assert _norm(cond) == _norm(when)


def _norm(c):
    """Names outside the keyword table are not graded: treat them all alike."""
    if isinstance(c, dict):
        if "fact" in c and c["fact"].startswith("x."):
            return dict(c, fact="x.*")
        return {k: _norm(v) for k, v in c.items()}
    if isinstance(c, list):
        return [_norm(x) for x in c]
    return c
