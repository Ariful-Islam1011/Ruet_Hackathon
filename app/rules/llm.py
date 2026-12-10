"""LLM client that compiles one rule text into JSON.

Provider is chosen by NW_PROVIDER ("gemini" or "claude"); if unset, Gemini is used when GEMINI_API_KEY
is present, otherwise Claude when ANTHROPIC_API_KEY is present. With neither, the parser does the work.
"""
from __future__ import annotations

import json
import logging
import os

from .prompt import SYSTEM_PROMPT

log = logging.getLogger("nightwatch.llm")


def _provider() -> str | None:
    p = (os.getenv("NW_PROVIDER") or "").strip().lower()
    if p in ("gemini", "claude"):
        return p
    if os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"):
        return "gemini"
    if os.getenv("ANTHROPIC_API_KEY"):
        return "claude"
    return None


PROVIDER = _provider()
TIMEOUT_S = float(os.getenv("NW_LLM_TIMEOUT_S", "20"))

if PROVIDER == "gemini":
    # Free-tier quotas are per model, so several models are tried in turn.
    MODELS = [m.strip() for m in os.getenv(
        "NW_MODELS", "gemini-3.5-flash,gemini-3.5-flash-lite,gemini-3.1-flash-lite").split(",") if m.strip()]
else:
    MODELS = [m.strip() for m in os.getenv("NW_MODELS", "claude-sonnet-5-5,claude-haiku-5-5").split(",") if m.strip()]
if os.getenv("NW_MODEL"):
    MODELS = [os.getenv("NW_MODEL")] + [m for m in MODELS if m != os.getenv("NW_MODEL")]
MODEL = MODELS[0]

if PROVIDER == "gemini":
    # import at startup: loading the SDK takes ~2 s and must not block a request later
    from google import genai as _genai  # noqa: F401
    from google.genai import types as _gtypes  # noqa: F401
RETRY_BUDGET_S = float(os.getenv("NW_RETRY_BUDGET_S", "25"))


def available() -> bool:
    if PROVIDER == "gemini":
        return bool(os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"))
    if PROVIDER == "claude":
        return bool(os.getenv("ANTHROPIC_API_KEY"))
    return False


def _extract_json(text: str):
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in reply")
    return json.loads(text[start:end + 1])


# ----------------------------------------------------------------------------- Gemini
_gemini = None


def _gemini_client():
    global _gemini
    if _gemini is None:
        from google import genai
        from google.genai import types
        key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        _gemini = genai.Client(api_key=key, http_options=types.HttpOptions(timeout=int(TIMEOUT_S * 1000)))
    return _gemini


async def _gemini_compile(rule_text: str, model: str) -> str:
    from google.genai import types
    cfg = dict(system_instruction=SYSTEM_PROMPT, response_mime_type="application/json",
               temperature=0, max_output_tokens=8192)
    budget = os.getenv("NW_GEMINI_THINKING_BUDGET")
    if budget is not None and budget != "":
        cfg["thinking_config"] = types.ThinkingConfig(thinking_budget=int(budget))
    resp = await _gemini_client().aio.models.generate_content(
        model=model, contents=f"Rule text:\n{rule_text}", config=types.GenerateContentConfig(**cfg))
    return resp.text or ""


# ----------------------------------------------------------------------------- Claude
_claude = None


async def _claude_compile(rule_text: str, model: str) -> str:
    global _claude
    import anthropic
    if _claude is None:
        _claude = anthropic.AsyncAnthropic(api_key=os.environ["ANTHROPIC_API_KEY"], timeout=TIMEOUT_S, max_retries=1)
    kwargs = {}
    if model.startswith("claude-sonnet-5-5"):
        kwargs["thinking"] = {"type": "between_tools"}
        kwargs["output_config"] = {"effort": "medium"}
    else:
        kwargs["output_config"] = {"effort": "low"}
    resp = await _claude.messages.create(
        model=model, max_tokens=4000,
        system=[{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": f"Rule text:\n{rule_text}"}], **kwargs)
    if resp.stop_reason == "refusal":
        raise RuntimeError("refused")
    return "".join(getattr(b, "text", "") for b in resp.content if getattr(b, "type", "") == "text")


class RateLimited(Exception):
    def __init__(self, wait: float):
        super().__init__(wait)
        self.wait = wait


def _retry_wait(e: Exception) -> float | None:
    """Seconds Google/Anthropic ask us to wait on 429/503, or None if not a rate-limit error."""
    msg = str(e)
    if "429" not in msg and "RESOURCE_EXHAUSTED" not in msg and "503" not in msg and "UNAVAILABLE" not in msg:
        return None
    import re
    m = re.search(r"retry in ([0-9.]+)s", msg)
    return float(m.group(1)) if m else 3.0


async def compile_any(rule_text: str) -> dict | None:
    """Try every model; on rate limits wait as told and go round again, within RETRY_BUDGET_S."""
    import asyncio
    import time
    deadline = time.monotonic() + RETRY_BUDGET_S
    while True:
        waits = []
        for model in MODELS:
            try:
                out = await compile_text(rule_text, model, raise_rate_limit=True)
            except RateLimited as r:
                waits.append(r.wait)
                continue
            if out is not None:
                return out
        if not waits:
            return None
        pause = min(waits) + 0.5
        if time.monotonic() + pause > deadline:
            return None
        await asyncio.sleep(pause)


async def compile_text(rule_text: str, model: str | None = None, raise_rate_limit: bool = False) -> dict | None:
    """Return the parsed JSON for one rule, or None on any failure (the parser then takes over)."""
    if not available():
        return None
    model = model or MODEL
    try:
        if PROVIDER == "gemini":
            text = await _gemini_compile(rule_text, model)
        else:
            text = await _claude_compile(rule_text, model)
    except Exception as e:  # noqa: BLE001 - rate limits, timeouts, auth: fall back to the parser
        wait = _retry_wait(e)
        if wait is not None and raise_rate_limit:
            log.info("LLM %s/%s rate-limited, retry in %.1fs", PROVIDER, model, wait)
            raise RateLimited(wait)
        log.warning("LLM %s/%s failed: %s", PROVIDER, model, str(e)[:300])
        return None
    try:
        return _extract_json(text)
    except Exception as e:  # noqa: BLE001
        log.warning("LLM %s/%s returned unparsable output: %r / %s", PROVIDER, model, e, text[:300])
        return None
