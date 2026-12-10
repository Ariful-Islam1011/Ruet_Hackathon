"""Check the LLM rule compiler against tests/rule_cases.py (needs GEMINI_API_KEY or ANTHROPIC_API_KEY).

  python tools/eval_compiler.py            # default model (NW_MODEL)
  NW_MODEL=claude-haiku-5-5 python tools/eval_compiler.py
"""
from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.rules import compiler, llm  # noqa: E402
from tests.rule_cases import CASES  # noqa: E402
from tests.test_parser import _norm  # noqa: E402


async def one(i, case):
    text, when, dec, reason, freeze, stop = case
    t0 = time.perf_counter()
    out = await llm.compile_text(text)
    dt = time.perf_counter() - t0
    if out is None or not compiler.valid_condition(out.get("when")):
        return i, False, dt, f"no valid output: {out}"
    got = compiler._clean(out["when"])
    ok = _norm(got) == _norm(when) and (out.get("decision"), out.get("reason"), bool(out.get("freeze")),
                                        bool(out.get("stop"))) == (dec, reason, freeze, stop)
    return i, ok, dt, "" if ok else f"got {out}\n      want when={when} {dec}/{reason}/{freeze}/{stop}"


async def main():
    if not llm.available():
        sys.exit("No LLM key set (GEMINI_API_KEY or ANTHROPIC_API_KEY)")
    res = await asyncio.gather(*(one(i, c) for i, c in enumerate(CASES)))
    for i, ok, dt, msg in res:
        print(f"case{i:<3} {'ok ' if ok else 'BAD'} {dt:5.1f}s {msg}")
    good = sum(1 for r in res if r[1])
    print(f"{good}/{len(res)} correct with {llm.MODEL}; slowest {max(r[2] for r in res):.1f}s")


if __name__ == "__main__":
    asyncio.run(main())
