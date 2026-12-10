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
- **anthropic** (official SDK): Claude compiles each spoken rule into the rule language
- **httpx**, **pytest**: tests and the replay tool
- **Docker**, deployed on **Render** (`render.yaml`)

## AI used

- **At runtime:** Claude via the Anthropic API compiles rule texts into JSON condition trees.
  The main model is `claude-sonnet-5-5`, with `claude-haiku-5-5` as a second try. The prompt is in `app/rules/prompt.py`.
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
app/rules/compiler.py  background compile: Claude first, parser fallback, cache by rule text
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
  - A money event that needs the rules waits up to 6.5 s for them. If they aren't ready, it uses the parser's result.
  - The response's `facts` lists every fact or feature read by an enabled rule, with `null` for missing.
- **Combining matches.** When several rules match, the most severe decision wins (DECLINE > HOLD > APPROVE), and
  `reason_codes` lists the matched rules' reasons in evaluation order. This choice is kept in one function,
  `engine.combine`.

## Run locally

```bash
pip install -r requirements-dev.txt
export ANTHROPIC_API_KEY=...          # optional; without it the parser compiles the rules
uvicorn app.main:app --port 8000 --workers 1
```

## Test

```bash
pytest -q                                                       # unit + end-to-end tests
python tools/replay.py --night Night_Watch_Night_0.json         # replay a night in-process
python tools/replay.py --night Night_Watch_Night_0.json --base-url https://<service> --sessions 10
python tools/eval_compiler.py                                   # check Claude's translations (needs the key)
```

The Night 0 file isn't committed. Pass its path to the tools.

## Deploy (Render)

1. On Render, create a **New → Blueprint** (or a Web Service with runtime **Docker**) from this repository.
   `render.yaml` sets up one instance with health check `/health`.
2. Set the environment variable `ANTHROPIC_API_KEY` in the Render dashboard.
3. Keep **exactly one instance**, because all night state lives in process memory.
4. The free plan sleeps after about 15 minutes idle. During the 48-hour evaluation, keep it awake with a paid
   instance or an uptime pinger hitting `/health` every 5 minutes.

Optional environment variables: `NW_MODEL`, `NW_FALLBACK_MODEL`, `NW_LLM_TIMEOUT_S`, `NW_THINKING`
(`off` or `adaptive`), `NW_LOG_LEVEL`.

## Credits

FastAPI, Starlette, uvicorn, orjson, httpx, pytest, Anthropic Python SDK. The Claude models are by Anthropic.
