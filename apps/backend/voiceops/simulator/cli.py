"""voiceops-sim: synthetic traffic from the command line.

  voiceops-sim seed --days 14 --calls-per-day 300 --seed 42      # historical backfill
  voiceops-sim stream --calls-per-minute 6                         # real-time live calls
  voiceops-sim scenario error_spike --param error_rate=0.5         # one lab scenario
  voiceops-sim scenarios                                           # list scenarios

All traffic is signed and sent to the gateway over HTTP, so it exercises the full
pipeline (gateway -> queue -> worker -> PostgreSQL).
"""

from __future__ import annotations

import argparse
import heapq
import json
import os
import signal
import sys
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from voiceops.config import DEV_SYNTHETIC_SECRET
from voiceops.simulator.client import Delivery, SendStats, WebhookClient
from voiceops.simulator.generator import TrafficGenerator
from voiceops.simulator.scenarios import SCENARIOS, build_plan, validate_params


def _client(args: argparse.Namespace) -> WebhookClient:
    secret = os.environ.get("SYNTHETIC_WEBHOOK_SECRET", DEV_SYNTHETIC_SECRET)
    return WebhookClient(args.target, secret, concurrency=args.concurrency)


def cmd_seed(args: argparse.Namespace) -> int:
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) if args.align_hour else datetime.now(UTC)
    gen = TrafficGenerator(seed=args.seed, namespace=f"hist{args.seed}")
    plans = list(gen.historical(args.days, args.calls_per_day, now))
    deliveries = [
        Delivery(payload=ev, correlation_id=f"seed-{args.seed}-{i:06d}-{j}")
        for i, p in enumerate(plans)
        for j, ev in enumerate(gen.events(p, now=now))
    ]
    print(
        f"Backfilling {len(plans)} calls / {len(deliveries)} events over {args.days} days "
        f"(seed={args.seed}) -> {args.target}",
        flush=True,
    )
    client = _client(args)
    started = time.perf_counter()
    stats = SendStats()
    batch = 2000
    for i in range(0, len(deliveries), batch):
        client.send_all(deliveries[i : i + batch], stats)
        print(f"  sent {min(i + batch, len(deliveries))}/{len(deliveries)}", flush=True)
    client.close()
    elapsed = time.perf_counter() - started
    print(
        json.dumps(
            {
                **stats.as_dict(),
                "elapsed_s": round(elapsed, 1),
                "requests_per_s": round(stats.sent / elapsed, 1) if elapsed else None,
            },
            indent=2,
        )
    )
    return 0 if stats.errors == 0 else 1


def cmd_stream(args: argparse.Namespace) -> int:
    """Real-time calls: call_started now, call_ended after the call's real duration."""
    gen = TrafficGenerator(
        seed=args.seed if args.seed is not None else int(time.time()), namespace=f"live{uuid.uuid4().hex[:6]}"
    )
    client = _client(args)
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    heap: list[tuple[float, int, dict[str, Any]]] = []
    seq = 0
    interval = 60.0 / args.calls_per_minute
    next_call = time.time()
    deadline = time.time() + args.duration_minutes * 60 if args.duration_minutes else float("inf")
    stats = SendStats()
    print(f"Streaming ~{args.calls_per_minute} calls/min to {args.target} (Ctrl+C to stop)", flush=True)
    while not stop.is_set():
        now = time.time()
        if now >= next_call and now < deadline:
            plan = gen.plan_call(datetime.now(UTC))
            shift = timedelta(milliseconds=plan.duration_ms) if plan.connected else timedelta(0)
            plan.started_at = datetime.now(UTC)
            plan.ended_at = plan.started_at + shift
            for ev in gen.events(plan):
                when = datetime.fromisoformat(ev["occurred_at"]).timestamp()
                heapq.heappush(heap, (when, seq, ev))
                seq += 1
            next_call = now + gen.rng.expovariate(1 / interval)
        while heap and heap[0][0] <= time.time():
            _, _, ev = heapq.heappop(heap)
            ev["occurred_at"] = datetime.now(UTC).isoformat()
            client.send(Delivery(payload=ev), stats)
        if now >= deadline and not heap:
            break
        stop.wait(0.2)
    client.close()
    print(json.dumps(stats.as_dict(), indent=2))
    return 0


def cmd_scenario(args: argparse.Namespace) -> int:
    scenario = SCENARIOS[args.key]
    raw: dict[str, Any] = {}
    for item in args.param or []:
        k, _, v = item.partition("=")
        raw[k] = v
    params = validate_params(scenario, raw, 100_000)
    run_id = str(uuid.uuid4())
    plan = build_plan(args.key, params, run_id, seed=args.seed)
    if plan.chaos:
        print(
            "This scenario uses a chaos window; run it from the dashboard lab or POST /api/v1/simulations.",
            file=sys.stderr,
        )
        return 2
    client = _client(args)
    stats = client.send_all(plan.deliveries)
    client.close()
    print(
        json.dumps(
            {"scenario": args.key, "params": params, **stats.as_dict(), "expectations": plan.expectations}, indent=2
        )
    )
    return 0


def cmd_list(_: argparse.Namespace) -> int:
    for s in SCENARIOS.values():
        params = ", ".join(f"{p.name}={p.default}" for p in s.params)
        print(f"{s.key:28} {s.title} ({params})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="voiceops-sim", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--target", default=os.environ.get("SIM_TARGET_URL", "http://localhost:8000"))
    parser.add_argument("--concurrency", type=int, default=16)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("seed", help="generate historical demo data")
    p.add_argument("--days", type=int, default=14)
    p.add_argument("--calls-per-day", type=int, default=300)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument(
        "--align-hour",
        action="store_true",
        help="anchor history to the current hour so re-runs within the hour are exact duplicates",
    )
    p.set_defaults(fn=cmd_seed)

    p = sub.add_parser("stream", help="stream live calls in real time")
    p.add_argument("--calls-per-minute", type=float, default=6.0)
    p.add_argument("--duration-minutes", type=float, default=0, help="0 = until interrupted")
    p.add_argument("--seed", type=int, default=None)
    p.set_defaults(fn=cmd_stream)

    p = sub.add_parser("scenario", help="run one lab scenario that needs no chaos window")
    p.add_argument("key", choices=sorted(SCENARIOS))
    p.add_argument("--param", action="append", help="name=value")
    p.add_argument("--seed", type=int, default=None)
    p.set_defaults(fn=cmd_scenario)

    p = sub.add_parser("scenarios", help="list scenarios")
    p.set_defaults(fn=cmd_list)

    args = parser.parse_args(argv)
    return int(args.fn(args))


if __name__ == "__main__":
    raise SystemExit(main())
