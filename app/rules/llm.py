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
    MODEL = os.getenv("NW_MODEL", "gemini-2.5-flash")
    FALLBACK_MODEL = os.getenv("NW_FALLBACK_MODEL", "gemini-2.5-flash-lite")
else:
    MODEL = os.getenv("NW_MODEL", "claude-sonnet-5-5")
    FALLBACK_MODEL = os.getenv("NW_FALLBACK_MODEL", "claude-haiku-5-5")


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


async def compile_text(rule_text: str, model: str | None = None) -> dict | None:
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
        log.warning("LLM %s/%s failed: %r", PROVIDER, model, e)
        return None
    try:
        return _extract_json(text)
    except Exception as e:  # noqa: BLE001
        log.warning("LLM %s/%s returned unparsable output: %r / %s", PROVIDER, model, e, text[:300])
        return None
