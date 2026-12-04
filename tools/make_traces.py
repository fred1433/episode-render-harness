"""Run the three scenarios with both loops and write the trace files the web page replays.

python3 tools/make_traces.py            # writes traces/*.json (about three minutes)
The code commit is recorded in each file; the run refuses to start on uncommitted code.
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("SIM_PROVIDER_KEY", "local-trace-run")

from render.harness import probe  # noqa: E402
from tools.scenarios import harness_states, ledger_rows, run_inproc, run_kill  # noqa: E402

SHOTS, KEPT, RATE, SEED = 100, 6.0, 0.17, 37
KEEP = {"submitting", "verified", "marked_ready", "response_lost", "retry_new_order", "killed",
        "resume", "lease_held", "lease_taken_over", "on_hold", "recovered_by_key", "unknown_blocked", "rejected_short_clip", "cap_block", "stopped"}


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True).stdout.strip()


def scenario(name, mode, work, trace):
    if name == "lost-response-37":
        run_kill(mode, work, trace, kill_at=37, shots=SHOTS, timeout_rate=0.03, seed=SEED)
        return {"kill_at": 37, "fault": "provider bills shot 37, the answer never returns, worker killed (SIGKILL), worker restarted"}
    if name == "short-clip-58":
        ready = run_inproc(mode, work, trace, shots=SHOTS, kept=KEPT, timeout_rate=0.03, seed=SEED, truncate_on=[58])
        extra = {"fault": "provider answers SUCCEEDED for shot 58 with a 2 s clip"}
        if mode == "naive":
            extra["ready_shot_58_video_s"] = round(probe(ready[58])["video_s"], 2)
        return extra
    if name == "cap-40":
        run_inproc(mode, work, trace, shots=SHOTS, kept=KEPT, timeout_rate=0.03, seed=SEED,
                   cap=40.0, lose_on=[37], lookup=False)
        return {"cap": 40.0, "fault": "answer for shot 37 lost after billing; provider has no lookup by key; cap $40"}
    raise ValueError(name)


def main():
    if git("status", "--porcelain", "--", "render", "tools", "tests"):
        sys.exit("commit the code first: traces must name the commit that produced them")
    commit = git("rev-parse", "HEAD")
    os.makedirs(os.path.join(ROOT, "traces"), exist_ok=True)
    for name in ("lost-response-37", "short-clip-58", "cap-40"):
        for mode in ("naive", "harness"):
            tmp = tempfile.mkdtemp(prefix="trace-")
            work, trace = os.path.join(tmp, "work"), os.path.join(tmp, "trace.jsonl")
            meta = scenario(name, mode, work, trace)
            timeline = []
            with open(trace) as f:
                for line in f:
                    e = json.loads(line)
                    if e["event"] in KEEP:
                        timeline.append((e["t"], e["proc"], e["event"], e["shot"], None))
            db = sqlite3.connect(os.path.join(work, "provider_ledger.db"))
            for created, shot, cost in db.execute("select created, shot, cost from orders"):
                timeline.append((created, "provider", "billed", shot, cost))  # the provider's own ledger
            db.close()
            timeline.sort(key=lambda x: x[0])
            events = [[p, ev, shot] + ([cost] if cost is not None else []) for _, p, ev, shot, cost in timeline]
            out = {
                "scenario": name, "mode": mode, "code_commit": commit,
                "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "provider": "simulated", "seed": SEED, "shots": SHOTS, "kept_s": KEPT,
                "rate_per_billed_s": RATE, **meta,
                "events": events,  # [proc, event, shot(, cost)] in time order; "billed" rows come from the ledger
                "ledger": [[r["shot"], r["cost"]] for r in ledger_rows(work)],
            }
            if mode == "harness":
                out["final_states"] = {str(k): v["state"] for k, v in harness_states(work).items()}
            path = os.path.join(ROOT, "traces", f"{name}.{mode}.json")
            with open(path, "w") as f:
                json.dump(out, f, separators=(",", ":"))
            print(f"{path}: {len(out['ledger'])} orders, ${sum(c for _, c in out['ledger']):.2f}")
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
