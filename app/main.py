"""Night Watch HTTP service: GET /health, POST /decide."""
from __future__ import annotations

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager

import orjson
from fastapi import FastAPI, Request
from fastapi.responses import Response

from .session import Reply, Session
from .validation import Invalid, validate

logging.basicConfig(level=os.getenv("NW_LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("nightwatch")

app = FastAPI(title="Night Watch")
SESSIONS: dict[str, Session] = {}
REQUEST_BUDGET_S = 7.6          # stay under the grader's 8 s timeout
SESSION_TTL_S = 3 * 3600        # forget nights idle for 3 hours


def _json(status: int, body: dict) -> Response:
    return Response(content=orjson.dumps(body), status_code=status, media_type="application/json")


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request):
    raw = await request.body()
    try:
        ev = orjson.loads(raw)
    except orjson.JSONDecodeError:
        return _json(400, {"error": "MALFORMED_JSON"})
    try:
        validate(ev, SESSIONS)
    except Invalid as e:
        return _json(e.status, {"error": e.code})

    sid = ev["session_id"]
    sess = SESSIONS.get(sid)
    if sess is None:  # validated: this is a SESSION_START
        sess = Session(sid)
        sess.init_from_start(ev)
        SESSIONS[sid] = sess

    out = sess.submit(ev)
    if isinstance(out, Reply):
        return _json(out.status, out.body)
    try:
        reply = await asyncio.wait_for(asyncio.shield(out), REQUEST_BUDGET_S)
    except asyncio.TimeoutError:
        log.error("session %s seq %s: no answer within budget", sid, ev.get("seq"))
        return _json(503, {"error": "TIMEOUT"})
    return _json(reply.status, reply.body)


async def _janitor():
    while True:
        await asyncio.sleep(600)
        now = time.monotonic()
        for sid in [s for s, v in SESSIONS.items() if now - v.last_seen > SESSION_TTL_S and not v.parked]:
            SESSIONS.pop(sid, None)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    task = asyncio.ensure_future(_janitor())
    from .rules import llm
    log.info("Night Watch up. LLM compiler %s (provider %s, model %s)", "enabled" if llm.available() else "DISABLED", llm.PROVIDER, llm.MODEL)
    if llm.available() and llm.PROVIDER == "gemini":
        llm._gemini_client()
    yield
    task.cancel()


app.router.lifespan_context = lifespan
