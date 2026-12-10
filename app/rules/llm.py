"""Claude client that compiles one rule text into JSON."""
from __future__ import annotations

import json
import logging
import os

import anthropic

from .prompt import SYSTEM_PROMPT

log = logging.getLogger("nightwatch.llm")

MODEL = os.getenv("NW_MODEL", "claude-sonnet-5-5")
FALLBACK_MODEL = os.getenv("NW_FALLBACK_MODEL", "claude-haiku-5-5")
TIMEOUT_S = float(os.getenv("NW_LLM_TIMEOUT_S", "20"))
THINKING = os.getenv("NW_THINKING", "off")   # "off" (fast) or "adaptive"

_client: anthropic.AsyncAnthropic | None = None


def available() -> bool:
    return bool(os.getenv("ANTHROPIC_API_KEY"))


def _get_client() -> anthropic.AsyncAnthropic:
    global _client
    if _client is None:
        _client = anthropic.AsyncAnthropic(api_key=os.environ["ANTHROPIC_API_KEY"], auth_token=None, timeout=TIMEOUT_S, max_retries=1)
    return _client


def _extract_json(text: str):
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in reply")
    return json.loads(text[start:end + 1])


async def compile_text(rule_text: str, model: str | None = None) -> dict | None:
    """Return the parsed JSON for one rule, or None on any failure."""
    if not available():
        return None
    model = model or MODEL
    kwargs = {}
    if THINKING == "adaptive":
        kwargs["thinking"] = {"type": "adaptive"}
        kwargs["output_config"] = {"effort": "low"}
    elif model.startswith("claude-sonnet-5-5"):
        kwargs["thinking"] = {"type": "between_tools"}
        kwargs["output_config"] = {"effort": "medium"}
    else:
        kwargs["output_config"] = {"effort": "low"}
    try:
        resp = await _get_client().messages.create(
            model=model,
            max_tokens=4000,
            system=[{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": f"Rule text:\n{rule_text}"}],
            **kwargs,
        )
    except anthropic.APIStatusError as e:
        log.warning("LLM %s status error %s: %s", model, e.status_code, e)
        return None
    except anthropic.APIConnectionError as e:
        log.warning("LLM %s connection error: %s", model, e)
        return None
    except Exception as e:  # noqa: BLE001 - any failure falls back to the parser
        log.warning("LLM %s failed: %r", model, e)
        return None
    if resp.stop_reason == "refusal":
        log.warning("LLM %s refused", model)
        return None
    text = "".join(getattr(b, "text", "") for b in resp.content if getattr(b, "type", "") == "text")
    try:
        return _extract_json(text)
    except Exception as e:  # noqa: BLE001
        log.warning("LLM %s returned unparsable output: %r / %s", model, e, text[:300])
        return None
