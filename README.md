# Night Watch — BYTE CITY AI Hackathon, RUET CSE Fest 2K27 (Mission 01)

Night Watch is Byte City Bank's real-time fraud-rule engine. A grader streams simulated banking "nights" to
`POST /decide`. For each event the service puts it in the right place in its night, keeps the ledger, turns the
risk desk's **spoken English rules** into exact rules, and returns the one correct decision.

| Endpoint | Purpose |
|---|---|
| `GET /health` | `{"status":"ok"}` |
| `POST /decide` | one event in, one decision out (Problem Statement §7–§8) |

## Tech stack

- **Python 3.12** (3.11 also works), **FastAPI** + **uvicorn**: one process, one worker, all state of each night in memory
- **orjson**: fast JSON
- **google-genai** (Gemini API, default) or **anthropic** (Claude API): an LLM compiles each spoken rule into the rule language
- **httpx**, **pytest**: tests and the replay tool
- **Docker**, deployed on **Render** (`render.yaml`)

## AI used

- **At runtime:** Google **Gemini** compiles rule texts into JSON condition trees. It tries `gemini-3.5-flash`, then
  `gemini-3.5-flash-lite` and `gemini-3.1-flash-lite` (free-tier quotas are per model), and waits and retries on
  rate limits. On our 18 test rules Gemini translated every rule correctly. Claude (`claude-sonnet-5-5`) can be used instead with `NW_PROVIDER=claude` and
  `ANTHROPIC_API_KEY`. The prompt is in `app/rules/prompt.py`.
  A hand-written parser (`app/rules/parser.py`) is the fallback, and also gives an instant answer while Claude is still working.
- **To build it:** the code was written with **Claude Code** (Anthropic, model Claude Opus 5.5) as the AI coding assistant.
  The team reviewed and tested it.

## How it works

```
app/main.py         HTTP layer: JSON parsing, validation, one Session per session_id
app/validation.py   400 MALFORMED_JSON / MISSING_FIELD / INVALID_FIELD / UNKNOWN_TYPE / UNKNOWN_SESSION / UNKNOWN_ACCOUNT
app/session.py      sequencer (order, duplicates, gap timeout, STALE_SEQ) + ledger + the decision pipeline (§10.2)
app/features.py     every f.* feature of the keyword table, declared as data, one evaluator
app/facts.py        event.* fields and built-in facts (account.*, txn.*, counterparty.*)
app/rules/engine.py exact condition evaluation (strict types, missing -> false, NFC contains_any), priority/stop
app/rules/compiler.py  background compile: LLM first, parser fallback, cache by rule text
app/rules/llm.py       Gemini / Claude clients
app/rules/outcome.py   deterministic decision / reason / freeze / stop words
app/rules/parser.py    hand-written fallback parser for the §1.7 conventions
```

- **Ordering.** Every night has a `next_expected` seq. Events that arrive early are parked and their HTTP requests
  wait. When the missing seq arrives, the night is processed strictly in seq order. If it doesn't arrive within
  `gap_timeout_ms`, its slot is given up, and a late copy gets `409 STALE_SEQ`.
- **Idempotency.** Each response is stored under its seq. A duplicate (same payload, ignoring `received_at`) gets
  exactly the stored answer. A different payload gets `409 PAYLOAD_MISMATCH`.
- **Concurrency.** One asyncio event loop processes each night serially, so a rush of requests on one account
  can never approve more than the available balance.
- **Ledger.**
  - Available balance = opening balance + credits − approved debits − open holds.
  - Hold capacity is counted per Dhaka clock hour.
  - Analyst verdicts release or capture holds, credit internal receivers, and mark payees as confirmed fraud.
  - Freezes are permanent for the night.
- **Rules.**
  - SESSION_START and RULES_UPDATE are ACKed immediately, and the ruleset compiles in the background.
  - A money event that needs the rules waits up to 4 s for them. If they aren't ready, it uses the parser's result.
  - The response's `facts` lists every fact or feature read by an enabled rule, with `null` for missing.
- **Combining matches** (as clarified by the organizers). When several rules match, the strictest decision wins
  (DECLINE > HOLD > APPROVE), and `reason_codes` lists the reasons of only the matched rules whose decision is the
  winning one, in evaluation order. `matched_rules` still lists every matched rule. This is in `engine.combine`.

## Run locally

```bash
pip install -r requirements-dev.txt
export GEMINI_API_KEY=...             # optional; without it the parser compiles the rules
uvicorn app.main:app --port 8000 --workers 1
```

## Test

```bash
pytest -q                                                       # unit + end-to-end tests
python tools/replay.py --night Night_Watch_Night_0.json         # replay a night in-process
python tools/replay.py --night Night_Watch_Night_0.json --base-url https://<service> --sessions 10
python tools/eval_compiler.py                                   # check the LLM's translations (needs the key)
```

The Night 0 file isn't committed. Pass its path to the tools.

## Deploy (Render)

1. On Render, create a **New → Blueprint** (or a Web Service with runtime **Docker**) from this repository.
   `render.yaml` sets up one instance with health check `/health`.
2. Set the environment variable `GEMINI_API_KEY` in the Render dashboard (from aistudio.google.com).
3. Keep **exactly one instance**, because all night state lives in process memory.
4. The free plan sleeps after about 15 minutes idle. During the 48-hour evaluation, keep it awake with a paid
   instance or an uptime pinger hitting `/health` every 5 minutes.

Optional environment variables: `NW_PROVIDER` (`gemini` or `claude`), `NW_MODELS` (comma list), `NW_MODEL`,
`NW_GEMINI_THINKING_BUDGET`, `NW_LLM_TIMEOUT_S`, `NW_LOG_LEVEL`.

## Credits

FastAPI, Starlette, uvicorn, orjson, httpx, pytest, Google Gen AI SDK, Anthropic Python SDK.
Gemini models are by Google; Claude models are by Anthropic.
