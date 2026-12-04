"""A simulated video provider. No model is called and nothing is paid.

It keeps its own ledger (a SQLite file), the way a real provider keeps its own
billing records: every accepted order is written there before the answer goes
back to the caller. That is what makes a lost answer expensive: the provider
has the order and the money, the caller has nothing.

Faults are injected per shot number so a test can say exactly what happens:
  timeout_rate        random timeouts *before* the order is accepted (free, seeded)
  lose_response_on    the order is recorded, then the answer is lost
  hang_on             the order is recorded, then the call never returns
  truncate_on         the order succeeds but the clip is 2 s long (once per shot)
Price: rate_per_s per billed second, billed seconds rounded up to a whole
second with a minimum of 3 s (the shape of the Kling 3.0 Pro rule on Runway's
API grid: 3-15 s, 17 credits/s with audio, 1 credit = $0.01).
"""
import contextlib
import json
import math
import os
import random
import sqlite3
import subprocess
import time
import uuid


class ProviderTimeout(Exception):
    """The request timed out before the provider accepted it. Nothing was billed."""


class ResponseLost(Exception):
    """The provider accepted and billed the order, but the answer never arrived."""


class LookupUnsupported(Exception):
    """This provider cannot find an order by the caller's key."""


class SimulatedProvider:
    def __init__(self, root, rate_per_s=0.17, seed=37, timeout_rate=0.0,
                 lose_response_on=(), hang_on=(), truncate_on=(),
                 lookup_by_key=True, min_s=3, max_s=15):
        if not os.environ.get("SIM_PROVIDER_KEY"):
            raise RuntimeError("SIM_PROVIDER_KEY is not set (read from the environment only)")
        self._key = os.environ["SIM_PROVIDER_KEY"]  # never logged, never written
        self.root = root
        os.makedirs(os.path.join(root, "clips"), exist_ok=True)
        self.db_path = os.path.join(root, "provider_ledger.db")
        self.rate = rate_per_s
        self.rng = random.Random(seed)
        self.timeout_rate = timeout_rate
        self.lose_response_on = set(lose_response_on)
        self.hang_on = set(hang_on)
        self.truncate_on = set(truncate_on)
        self.lookup_by_key = lookup_by_key
        self.min_s, self.max_s = min_s, max_s
        with self._db() as db:
            db.execute("""create table if not exists orders(
                task_id text primary key, client_key text, shot int, version int,
                billed_s int, cost real, clip text, created real)""")

    @contextlib.contextmanager
    def _db(self):
        db = sqlite3.connect(self.db_path, timeout=30, isolation_level=None)
        try:
            db.execute("pragma journal_mode=wal")
            yield db
        finally:
            db.close()

    def billed_seconds(self, seconds):
        return min(self.max_s, max(self.min_s, math.ceil(seconds)))

    def price(self, seconds):
        return round(self.billed_seconds(seconds) * self.rate, 2)

    def submit(self, client_key, shot, version, seconds):
        if self.timeout_rate and self.rng.random() < self.timeout_rate:
            raise ProviderTimeout(f"shot {shot}: timed out before acceptance")
        billed = self.billed_seconds(seconds)
        task_id = "task_" + uuid.uuid4().hex[:12]
        clip = os.path.join(self.root, "clips", f"{task_id}.mp4")
        rendered = billed
        if shot in self.truncate_on:  # one short clip, then the fault clears
            self.truncate_on.discard(shot)
            rendered = 2.0
        self._render(clip, rendered)
        with self._db() as db:  # the provider bills here, before answering
            db.execute("insert into orders values(?,?,?,?,?,?,?,?)",
                       (task_id, client_key, shot, version, billed,
                        round(billed * self.rate, 2), clip, time.time()))
        if shot in self.hang_on:
            while True:  # the answer never comes back; the caller gets killed
                time.sleep(1)
        if shot in self.lose_response_on:
            self.lose_response_on.discard(shot)
            raise ResponseLost(f"shot {shot}: answer lost after the order was billed")
        return {"task_id": task_id, "status": "SUCCEEDED", "clip": clip, "billed_s": billed}

    def find(self, client_key):
        if not self.lookup_by_key:
            raise LookupUnsupported("no lookup by client key on this provider")
        with self._db() as db:
            row = db.execute("select task_id, clip, billed_s from orders where client_key=?",
                             (client_key,)).fetchone()
        if not row:
            return None
        return {"task_id": row[0], "status": "SUCCEEDED", "clip": row[1], "billed_s": row[2]}

    def ledger(self):
        with self._db() as db:
            rows = db.execute("select task_id, client_key, shot, version, billed_s, cost "
                              "from orders order by created").fetchall()
        return [dict(zip(("task_id", "client_key", "shot", "version", "billed_s", "cost"), r))
                for r in rows]

    @staticmethod
    def _render(path, seconds):
        subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", f"testsrc2=size=64x36:rate=24:duration={seconds}",
             "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={seconds}",
             "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", path],
            check=True)


def ledger_summary(rows):
    per_shot = {}
    for r in rows:
        per_shot[r["shot"]] = per_shot.get(r["shot"], 0) + 1
    return {"orders": len(rows),
            "spend": round(sum(r["cost"] for r in rows), 2),
            "reordered_shots": sorted(s for s, n in per_shot.items() if n > 1)}


if __name__ == "__main__":
    import sys
    if len(sys.argv) != 2:
        sys.exit("usage: python3 -m render.provider <work folder>")
    if not os.path.exists(os.path.join(sys.argv[1], "provider_ledger.db")):
        sys.exit(f"no provider ledger in {sys.argv[1]}")
    with contextlib.closing(sqlite3.connect(os.path.join(sys.argv[1], "provider_ledger.db"))) as db:
        rows = [dict(zip(("shot", "cost"), r)) for r in db.execute("select shot, cost from orders order by created")]
    print(json.dumps(ledger_summary(rows), indent=2))
