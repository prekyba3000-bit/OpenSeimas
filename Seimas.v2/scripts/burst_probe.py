"""Burst probe for MP profile pages (evaluation PERF-07 / PERF-08).

Simulates V readers opening member profiles at the same moment, with the
dashboard's own request pattern: the profile together with faction alignment,
speeches, diary and replies, then votes, vote topics, attendance trajectory and
activity once the profile succeeds. Each request
follows the client retry policy, so the probe measures what readers see and
how many HTTP requests the server receives for it.

  python scripts/burst_probe.py --base http://127.0.0.1:18300 -V 50
  python scripts/burst_probe.py --base ... -V 50 --policy layered   # pre-fix client
  python scripts/burst_probe.py --base ... -V 50 --spread 10        # 10 different members

A page is complete when all nine requests succeed. Amplification is HTTP
requests sent divided by the nine a page needs.

Run it against local servers only. Pointed at production it is a load test
on a free-tier service.
"""
from __future__ import annotations

import argparse
import asyncio
import random
import time

import httpx

RETRYABLE_LAYERED = {408, 429, 500, 502, 503, 504}
RETRYABLE_SINGLE = {408, 500, 502, 503, 504}
REQUEST_TIMEOUT_S = 8.0


class Stats:
    def __init__(self) -> None:
        self.http_requests = 0
        self.statuses: dict[str, int] = {}

    def record(self, key: str) -> None:
        self.statuses[key] = self.statuses.get(key, 0) + 1


async def _request(client: httpx.AsyncClient, url: str, stats: Stats, policy: str) -> bool:
    """One api.request() call: (retries + 1) attempts with backoff."""
    if policy == "layered":
        retries, retryable = 2, RETRYABLE_LAYERED
    else:
        retries, retryable = 2, RETRYABLE_SINGLE
    for attempt in range(retries + 1):
        stats.http_requests += 1
        retry_after = None
        try:
            r = await client.get(url, timeout=REQUEST_TIMEOUT_S)
            stats.record(str(r.status_code))
            if r.status_code < 400:
                return True
            if r.status_code not in retryable:
                return False
            retry_after = r.headers.get("retry-after")
        except httpx.TimeoutException:
            stats.record("timeout")
        except httpx.HTTPError:
            stats.record("network")
        if attempt < retries:
            if policy == "layered":
                delay = 0.25 * (2 ** attempt)
            else:
                base = 0.25 * (2 ** attempt)
                if retry_after and retry_after.isdigit():
                    base = max(base, float(retry_after))
                delay = base * (0.5 + random.random())
            await asyncio.sleep(delay)
    return False


async def _query(client, url, stats, policy) -> bool:
    """One React Query query: the layered client retries the whole request twice more."""
    rq_attempts = 3 if policy == "layered" else 1
    for n in range(rq_attempts):
        if await _request(client, url, stats, policy):
            return True
        if n < rq_attempts - 1:
            await asyncio.sleep(min(1.0 * (2 ** n), 30.0))
    return False


# The per-member requests MpProfileView sends (seen in the browser, 2026-12-09).
# Four start with the profile; four more wait for it to succeed.
PAGE_REQUESTS = 9


async def _reader(client, base, mp_id, stats, policy) -> tuple[bool, float]:
    t0 = time.perf_counter()
    alongside = [
        f"{base}/api/mps/{mp_id}/faction-alignment?only=diverged&limit=25&offset=0",
        f"{base}/api/mps/{mp_id}/speeches?limit=30",
        f"{base}/api/mps/{mp_id}/diary?limit=50&offset=0",
        f"{base}/api/trust/replies/{mp_id}",
    ]
    after = [
        f"{base}/api/mps/{mp_id}/votes?limit=40",
        f"{base}/api/mps/{mp_id}/vote-topics",
        f"{base}/api/mps/{mp_id}/attendance-trajectory",
        f"{base}/api/mps/{mp_id}/activity",
    ]

    async def profile_then_rest():
        if not await _query(client, f"{base}/api/v2/heroes/{mp_id}", stats, policy):
            return [False]
        return await asyncio.gather(*(_query(client, u, stats, policy) for u in after))

    side, rest = await asyncio.gather(
        asyncio.gather(*(_query(client, u, stats, policy) for u in alongside)),
        profile_then_rest(),
    )
    return all(side) and all(rest), time.perf_counter() - t0


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("-V", type=int, default=50, help="simultaneous readers")
    ap.add_argument("--policy", choices=["layered", "single"], default="single",
                    help="layered = client before PERF-08, single = after")
    ap.add_argument("--spread", type=int, default=1, help="how many different members the readers open")
    args = ap.parse_args()

    limits = httpx.Limits(max_connections=args.V * 6, max_keepalive_connections=args.V * 6)
    async with httpx.AsyncClient(limits=limits) as client:
        r = await client.get(f"{args.base}/api/v2/heroes/leaderboard?limit={max(args.spread, 1)}", timeout=60)
        r.raise_for_status()
        ids = [row["mp"]["id"] for row in r.json()][: args.spread]
        stats = Stats()
        t0 = time.perf_counter()
        out = await asyncio.gather(
            *(_reader(client, args.base, ids[i % len(ids)], stats, args.policy) for i in range(args.V))
        )
        wall = time.perf_counter() - t0

    complete = sum(1 for ok, _ in out if ok)
    times = sorted(t for _, t in out)
    p50 = times[len(times) // 2]
    p95 = times[min(len(times) - 1, int(len(times) * 0.95))]
    print(
        f"V={args.V} policy={args.policy} spread={args.spread}: "
        f"complete {complete}/{args.V}, http {stats.http_requests} "
        f"(x{stats.http_requests / (PAGE_REQUESTS * args.V):.2f}), "
        f"p50 {p50:.1f}s p95 {p95:.1f}s wall {wall:.1f}s, statuses {dict(sorted(stats.statuses.items()))}"
    )


if __name__ == "__main__":
    asyncio.run(main())
