"""Replay a night file (Night_Watch_Night_0.json format) against the service and diff the answers.

  python tools/replay.py --night path/to/night.json                    # in-process (no server needed)
  python tools/replay.py --night night.json --base-url https://x.onrender.com
  python tools/replay.py --night night.json --sessions 5                 # 5 copies of the night at once

Sequential deliveries are sent one by one; consecutive "ooo" deliveries of the same block are sent
concurrently with up to 100 ms stagger, in the listed order. Exits 1 on any mismatch.
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import json
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

GRADED = ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "error")


def diff(expected_status, expected, status, got) -> list[str]:
    out = []
    if status != expected_status:
        out.append(f"status {status} != {expected_status}")
    for k in GRADED:
        if k in expected and expected.get(k) is not None and got.get(k) != expected.get(k):
            out.append(f"{k}: got {got.get(k)!r} expected {expected.get(k)!r}")
    for k, v in (expected.get("facts") or {}).items():
        gv = (got.get("facts") or {}).get(k)
        if gv != v or type(gv) is not type(v):
            out.append(f"facts.{k}: got {gv!r} expected {v!r}")
    return out


def _groups(deliveries):
    groups, cur, key = [], [], None
    for d in deliveries:
        k = (d.get("wave"), d.get("block")) if d.get("wave") == "ooo" else None
        if k is not None and k == key:
            cur.append(d)
            continue
        if cur:
            groups.append(cur)
        cur, key = [d], k
    if cur:
        groups.append(cur)
    return groups


async def run_night(client: httpx.AsyncClient, night: dict, sid_suffix: str = "", verbose=True) -> int:
    deliveries = copy.deepcopy(night["deliveries"])
    if sid_suffix:
        for d in deliveries:
            if isinstance(d.get("event"), dict) and "session_id" in d["event"]:
                d["event"]["session_id"] += sid_suffix
    bad = 0

    async def send(d, delay=0.0):
        if delay:
            await asyncio.sleep(delay)
        ev = d["event"]
        content = ev if isinstance(ev, str) else json.dumps(ev)
        t0 = time.perf_counter()
        r = await client.post("/decide", content=content, headers={"content-type": "application/json"})
        dt = time.perf_counter() - t0
        try:
            body = r.json()
        except Exception:  # noqa: BLE001
            body = {"_raw": r.text}
        return d, r.status_code, body, dt

    for group in _groups(deliveries):
        if len(group) == 1:
            results = [await send(group[0])]
        else:
            results = await asyncio.gather(*(send(d, i * 0.03) for i, d in enumerate(group)))
        for d, status, body, dt in results:
            problems = diff(d.get("status", 200), d.get("body") or {}, status, body)
            seq = d["event"].get("seq") if isinstance(d["event"], dict) else "?"
            typ = d["event"].get("type") if isinstance(d["event"], dict) else "?"
            if problems:
                bad += 1
                print(f"  MISMATCH seq {seq} {typ} ({dt*1000:.0f} ms): " + "; ".join(problems))
            elif verbose:
                print(f"  ok seq {seq} {typ} -> {status} {body.get('decision', body.get('error'))} ({dt*1000:.0f} ms)")
    return bad


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--night", required=True, nargs="+")
    ap.add_argument("--base-url")
    ap.add_argument("--sessions", type=int, default=1)
    args = ap.parse_args()
    if args.base_url:
        client = httpx.AsyncClient(base_url=args.base_url.rstrip("/"), timeout=10)
    else:
        from app.main import app
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", timeout=10)
    total_bad = 0
    async with client:
        for path in args.night:
            night = json.loads(Path(path).read_text(encoding="utf-8"))
            print(f"night {night.get('night')} from {path}")
            stamp = f"-{int(time.time() * 1000) % 10**8}"
            res = await asyncio.gather(*(run_night(client, night, f"{stamp}-{i}", verbose=args.sessions == 1)
                                         for i in range(args.sessions)))
            total_bad += sum(res)
    print("ALL OK" if total_bad == 0 else f"{total_bad} mismatching responses")
    sys.exit(1 if total_bad else 0)


if __name__ == "__main__":
    asyncio.run(main())
