"""Scenario runners shared by the tests and by make_traces.py."""
import os
import signal
import sqlite3
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from render.harness import Harness, Trace  # noqa: E402
from render.naive import run_naive  # noqa: E402
from render.provider import SimulatedProvider  # noqa: E402


def ledger_rows(work):
    db = sqlite3.connect(os.path.join(work, "provider_ledger.db"))
    try:
        return [dict(zip(("shot", "version", "billed_s", "cost", "client_key"), r)) for r in
                db.execute("select shot, version, billed_s, cost, client_key from orders order by created")]
    except sqlite3.OperationalError:
        return []
    finally:
        db.close()


def orders_for(work, shot):
    return sum(1 for r in ledger_rows(work) if r["shot"] == shot)


def harness_states(work):
    db = sqlite3.connect(os.path.join(work, "harness_state.db"))
    try:
        return {r[0]: {"state": r[1], "version": r[2], "ref_version": r[3]} for r in
                db.execute("select shot, state, version, ref_version from shots")}
    finally:
        db.close()


def _worker(mode, work, trace, proc, extra):
    cmd = [sys.executable, "-m", "render.worker", "--mode", mode, "--work", work,
           "--trace", trace, "--proc", proc] + extra
    return subprocess.Popen(cmd, cwd=ROOT, env=os.environ.copy(),
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def run_kill(mode, work, trace, kill_at=37, shots=100, no_lookup_after=False,
             timeout_rate=0.03, seed=37, wait_s=300, lease_s=3.0):
    """First worker: the provider bills shot `kill_at` and never answers. The test kills
    the worker process (SIGKILL), then starts a second worker on the same folders.
    The second worker leaves shot `kill_at` alone until the dead worker's lease expires."""
    os.makedirs(work, exist_ok=True)
    common = ["--shots", str(shots), "--timeout-rate", str(timeout_rate), "--seed", str(seed),
              "--lease-s", str(lease_s)]
    first = _worker(mode, work, trace, "first-run", common + ["--hang-on", str(kill_at)])
    deadline = time.time() + wait_s
    while orders_for(work, kill_at) < 1:
        if first.poll() is not None:
            raise RuntimeError("first worker exited early: " + first.stderr.read().decode()[-400:])
        if time.time() > deadline:
            first.kill()
            raise TimeoutError("shot %d was never ordered" % kill_at)
        time.sleep(0.05)
    time.sleep(0.3)  # the provider has billed; the answer is not coming
    os.kill(first.pid, signal.SIGKILL)
    first.wait()
    first.stderr.close()
    Trace(trace, "test")("killed", kill_at, signal="SIGKILL", pid_exit=first.returncode)
    extra = common + (["--no-lookup"] if no_lookup_after else [])
    second = _worker(mode, work, trace, "second-run", extra)
    rc = second.wait(timeout=wait_s)
    err = second.stderr.read().decode()
    second.stderr.close()
    if rc != 0:
        raise RuntimeError("second worker failed: " + err[-400:])


def run_inproc(mode, work, trace, shots=10, kept=6.0, cap=None, seed=37, timeout_rate=0.0,
               lose_on=(), truncate_on=(), lookup=True, proc="worker"):
    os.makedirs(work, exist_ok=True)
    provider = SimulatedProvider(work, seed=seed, timeout_rate=timeout_rate,
                                 lose_response_on=lose_on, truncate_on=truncate_on,
                                 lookup_by_key=lookup)
    t = Trace(trace, proc)
    if mode == "naive":
        return run_naive(provider, shots, kept, t, cap=cap)
    h = Harness(work, provider, t, cap=cap, worker=proc)
    h.plan(shots, kept)
    h.run()
    return h
