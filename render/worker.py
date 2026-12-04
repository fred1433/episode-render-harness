"""Command line worker. The provider key is read from SIM_PROVIDER_KEY only.

python -m render.worker --mode harness --work out/run1 --trace out/run1/trace.jsonl
"""
import argparse
import os
import sys

from .harness import Harness, Trace
from .naive import run_naive
from .provider import SimulatedProvider


def ints(text):
    return [int(x) for x in text.split(",") if x.strip()] if text else []


def main(argv=None):
    ap = argparse.ArgumentParser(description="Render one episode against the simulated provider.")
    ap.add_argument("--mode", choices=["harness", "naive"], required=True)
    ap.add_argument("--work", required=True, help="working folder (state, ledger, clips)")
    ap.add_argument("--trace", required=True, help="JSONL trace file, appended to")
    ap.add_argument("--proc", default="worker")
    ap.add_argument("--shots", type=int, default=100)
    ap.add_argument("--kept", type=float, default=6.0, help="kept seconds per shot")
    ap.add_argument("--cap", type=float, default=None, help="spend cap for the episode, USD")
    ap.add_argument("--seed", type=int, default=37)
    ap.add_argument("--timeout-rate", type=float, default=0.0)
    ap.add_argument("--hang-on", default="", help="shots whose answer never returns, e.g. 37")
    ap.add_argument("--lose-on", default="", help="shots whose answer is lost after billing")
    ap.add_argument("--truncate-on", default="", help="shots returned shorter than billed")
    ap.add_argument("--lease-s", type=float, default=30.0,
                    help="seconds a shot in flight stays reserved to its worker; must outlast a provider call")
    ap.add_argument("--no-lookup", action="store_true", help="provider cannot find an order by key")
    a = ap.parse_args(argv)
    if a.shots < 1 or a.kept <= 0 or a.lease_s <= 0:
        ap.error("--shots must be at least 1, --kept and --lease-s above 0")
    os.makedirs(a.work, exist_ok=True)
    try:
        provider = SimulatedProvider(a.work, seed=a.seed, timeout_rate=a.timeout_rate,
                                     hang_on=ints(a.hang_on), lose_response_on=ints(a.lose_on),
                                     truncate_on=ints(a.truncate_on), lookup_by_key=not a.no_lookup)
    except RuntimeError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    trace = Trace(a.trace, a.proc)
    if a.mode == "naive":
        run_naive(provider, a.shots, a.kept, trace, cap=a.cap)
    else:
        h = Harness(a.work, provider, trace, cap=a.cap, worker=a.proc, lease_s=a.lease_s)
        h.plan(a.shots, a.kept)
        h.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
