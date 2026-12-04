"""The reference harness: each shot is a job with a key, a checkpoint and a budget line.

Rules it enforces:
  1. The key and the money are written down *before* the provider is called
     (state 'submitting', charge 'reserved'). A crash after the provider bills
     but before the answer is saved leaves a trace we can act on.
  2. A shot in flight carries a lease (owner + lease_until). No other worker
     touches it before the lease expires, so a second worker started during a
     submission never orders the same shot. The lease must outlast the longest
     provider call; this simulation has no client-side timeout.
  3. After the lease expires, the shot is looked up by its key. Found: recovered,
     not paid again. Not found: that proves nothing (the order may still land),
     so the shot goes 'on_hold' and its money stays reserved. Provider cannot
     look up: the shot goes 'unknown'. No new order is placed automatically.
  4. Budget = reserved + confirmed + unknown. Results received are not the
     measure; money that may already be spent counts.
  5. A timeout before acceptance is retried a bounded number of times, with
     exponential backoff, then the shot goes 'on_hold'.
  6. A clip is only 'verified' after ffprobe confirms its video and audio
     streams and its duration. A short clip is billed but never assembled.
  7. A result for an older version of a shot never replaces the current one.
  8. Claiming a shot is one atomic update; two workers cannot take the same shot.
  9. Every shot records the character reference version it was rendered with.
"""
import contextlib
import hashlib
import json
import os
import sqlite3
import subprocess
import time

from .provider import LookupUnsupported, ProviderTimeout, ResponseLost

COMMITTED = ("reserved", "confirmed", "unknown")
IN_FLIGHT = ("claimed", "submitting", "rendered")
MAX_ATTEMPTS = 3  # after three billed attempts a shot waits for a person


class Trace:
    def __init__(self, path, proc):
        self.path, self.proc = path, proc

    def __call__(self, event, shot=None, **detail):
        rec = {"t": time.time(), "proc": self.proc, "event": event, "shot": shot}
        rec.update(detail)
        with open(self.path, "a") as f:
            f.write(json.dumps(rec) + "\n")


def probe(path):
    """Duration of the video stream and the stream types, read by ffprobe."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,duration",
         "-of", "json", path], capture_output=True, text=True)
    if out.returncode != 0:
        return {"ok": False, "video_s": 0.0, "streams": []}
    streams = json.loads(out.stdout).get("streams", [])
    video = [float(s.get("duration", 0)) for s in streams if s.get("codec_type") == "video"]
    return {"ok": True, "video_s": video[0] if video else 0.0,
            "streams": sorted({s.get("codec_type") for s in streams})}


class Harness:
    def __init__(self, work_dir, provider, trace, episode="EP01", cap=None, worker="w1",
                 lease_s=30.0, max_timeouts=5, backoff_s=0.05):
        self.db_path = os.path.join(work_dir, "harness_state.db")
        self.provider, self.trace = provider, trace
        self.episode, self.cap, self.worker = episode, cap, worker
        self.lease_s, self.max_timeouts, self.backoff_s = lease_s, max_timeouts, backoff_s
        with self._db() as db:
            db.execute("""create table if not exists shots(
                shot int primary key, version int, ref_version text, kept_s real,
                state text, key text, task_id text, attempt int, clip text, owner text,
                lease_until real)""")
            db.execute("""create table if not exists charges(
                key text primary key, shot int, version int, amount real, status text)""")

    def _connect(self):
        db = sqlite3.connect(self.db_path, timeout=30, isolation_level=None)
        db.execute("pragma journal_mode=wal")
        return db

    @contextlib.contextmanager
    def _db(self):
        db = self._connect()
        try:
            yield db
        finally:
            db.close()

    def _lease(self):
        return time.time() + self.lease_s

    # planning -----------------------------------------------------------
    def plan(self, n_shots, kept_s, ref_version="char-ref-v3"):
        with self._db() as db:
            for n in range(1, n_shots + 1):
                db.execute("insert or ignore into shots values(?,?,?,?,?,?,?,?,?,?,?)",
                           (n, 1, ref_version, kept_s, "pending", None, None, 1, None, None, None))

    def revise(self, shot, ref_version):
        """The editor changes a shot: new version, new key, older results ignored."""
        with self._db() as db:
            db.execute("update shots set version=version+1, ref_version=?, state='pending', "
                       "key=null, task_id=null, clip=null, attempt=1 where shot=?", (ref_version, shot))
        self.trace("revised", shot, ref_version=ref_version)

    def key_for(self, shot, version, attempt):
        raw = f"{self.episode}:{shot}:v{version}:a{attempt}"
        return hashlib.sha256(raw.encode()).hexdigest()[:20]

    # money --------------------------------------------------------------
    def committed(self, db=None):
        if db is None:
            with self._db() as own:
                return self.committed(own)
        total = db.execute("select coalesce(sum(amount),0) from charges where status in (?,?,?)",
                           COMMITTED).fetchone()[0]
        return round(total, 2)

    # claiming -----------------------------------------------------------
    def claim(self, shot=None):
        with self._db() as db:
            db.execute("begin immediate")
            if shot is None:
                row = db.execute("select shot from shots where state='pending' order by shot limit 1").fetchone()
                if not row:
                    db.execute("commit")
                    return None
                shot = row[0]
            cur = db.execute("update shots set state='claimed', owner=?, lease_until=? "
                             "where shot=? and state='pending'", (self.worker, self._lease(), shot))
            db.execute("commit")
        if cur.rowcount != 1:
            self.trace("claim_refused", shot, worker=self.worker)
            return None
        self.trace("claimed", shot, worker=self.worker)
        return shot

    # one shot -----------------------------------------------------------
    def submit_claimed(self, shot):
        """Reserve the money and write the key, renew the lease, then call the provider."""
        with self._db() as db:
            db.execute("begin immediate")
            version, kept_s, attempt, state, owner = db.execute(
                "select version, kept_s, attempt, state, owner from shots where shot=?", (shot,)).fetchone()
            if state != "claimed" or owner != self.worker:
                db.execute("commit")
                self.trace("submit_skipped", shot, state=state)
                return "skipped"
            key = self.key_for(shot, version, attempt)
            if db.execute("select 1 from charges where key=? and status in (?,?,?)", (key,) + COMMITTED).fetchone():
                # this exact order was already sent once: never send it twice
                db.execute("update shots set state='submitting', key=?, lease_until=? where shot=?",
                           (key, self._lease(), shot))
                db.execute("commit")
                self.trace("duplicate_key_blocked", shot, attempt=attempt)
                return self.recover(shot)
            price = self.provider.price(kept_s)
            committed = self.committed(db)
            if self.cap is not None and committed + price > self.cap + 1e-9:
                db.execute("update shots set state='pending', owner=null, lease_until=null where shot=?", (shot,))
                db.execute("commit")
                self.trace("cap_block", shot, committed=committed, next_price=price, cap=self.cap)
                return "cap"
            db.execute("insert or replace into charges values(?,?,?,?,?)", (key, shot, version, price, "reserved"))
            db.execute("update shots set state='submitting', key=?, lease_until=? where shot=?",
                       (key, self._lease(), shot))
            db.execute("commit")
        self.trace("submitting", shot, attempt=attempt, amount=price, committed=round(committed + price, 2))
        try:
            res = self.provider.submit(key, shot, version, kept_s)
        except ProviderTimeout:
            self._release(key, shot, "timeout_before_accept")
            return "retry"
        except ResponseLost:
            self.trace("response_lost", shot)
            return self.recover(shot)
        return self._accept(shot, version, key, res)

    def _release(self, key, shot, why):
        with self._db() as db:
            db.execute("update charges set status='released' where key=?", (key,))
            db.execute("update shots set state='claimed', key=null where shot=?", (shot,))
        self.trace(why, shot, released=True)

    def _hold(self, shot, why):
        with self._db() as db:
            db.execute("update shots set state='on_hold', owner=null, lease_until=null where shot=?", (shot,))
        self.trace("on_hold", shot, reason=why, committed=self.committed())

    def recover(self, shot):
        """A shot whose answer we never saved. Ask the provider by key; never re-order blind."""
        with self._db() as db:
            version, key = db.execute("select version, key from shots where shot=?", (shot,)).fetchone()
        try:
            found = self.provider.find(key)
        except LookupUnsupported:
            with self._db() as db:
                db.execute("update shots set state='unknown', owner=null, lease_until=null where shot=?", (shot,))
                db.execute("update charges set status='unknown' where key=?", (key,))
            self.trace("unknown_blocked", shot, committed=self.committed())
            return "unknown"
        if found is None:
            # not found yet is not 'never accepted': keep the reservation, order nothing
            self._hold(shot, "order_not_found_by_key")
            return "on_hold"
        self.trace("recovered_by_key", shot, task_id=found["task_id"])
        return self._accept(shot, version, key, found)

    def _accept(self, shot, version, key, res):
        with self._db() as db:
            current = db.execute("select version from shots where shot=?", (shot,)).fetchone()[0]
            db.execute("update charges set status='confirmed' where key=?", (key,))
            if current != version:
                self.trace("stale_result_ignored", shot, result_version=version, current_version=current)
                return "stale"
            db.execute("update shots set state='rendered', task_id=?, clip=? where shot=?",
                       (res["task_id"], res["clip"], shot))
        return self.verify(shot, res["billed_s"])

    def verify(self, shot, billed_s):
        with self._db() as db:
            clip, kept_s = db.execute("select clip, kept_s from shots where shot=?", (shot,)).fetchone()
        p = probe(clip)
        ok = p["ok"] and p["streams"] == ["audio", "video"] and p["video_s"] >= min(billed_s, kept_s) - 0.1
        with self._db() as db:
            attempt = db.execute("select attempt from shots where shot=?", (shot,)).fetchone()[0]
            if ok:
                db.execute("update shots set state='verified', owner=null, lease_until=null where shot=?", (shot,))
            elif attempt >= MAX_ATTEMPTS:
                db.execute("update shots set state='needs_review', owner=null, lease_until=null where shot=?", (shot,))
            else:
                db.execute("update shots set state='pending', attempt=attempt+1, owner=null, lease_until=null, "
                           "key=null, task_id=null, clip=null where shot=?", (shot,))
        self.trace("verified" if ok else "rejected_short_clip", shot,
                   video_s=round(p["video_s"], 2), committed=self.committed())
        return "verified" if ok else "rejected"

    # leases and restart ---------------------------------------------------
    def take_over_expired(self):
        """Shots in flight whose lease has expired: their owner is gone. Take each one atomically."""
        now = time.time()
        with self._db() as db:
            rows = db.execute("select shot, state, kept_s from shots where state in (?,?,?) "
                              "and lease_until < ? order by shot", IN_FLIGHT + (now,)).fetchall()
        for shot, state, kept_s in rows:
            with self._db() as db:
                cur = db.execute("update shots set owner=?, lease_until=? where shot=? and state=? "
                                 "and lease_until < ?", (self.worker, self._lease(), shot, state, now))
            if cur.rowcount != 1:
                continue  # another worker took it first
            self.trace("lease_taken_over", shot, state=state)
            if state == "claimed":
                with self._db() as db:
                    db.execute("update shots set state='pending', owner=null, lease_until=null where shot=?", (shot,))
            elif state == "rendered":
                self.verify(shot, kept_s)
            else:
                self.recover(shot)

    def held_by_others(self):
        """Shots in flight under a live lease. Called when this worker has nothing in flight itself."""
        with self._db() as db:
            return db.execute("select shot, lease_until from shots where state in (?,?,?) "
                              "and lease_until >= ? order by shot", IN_FLIGHT + (time.time(),)).fetchall()

    def resume(self):
        """Called first after any restart. Only expired leases are taken over."""
        held = self.held_by_others()
        self.trace("resume", None, in_flight=[s for s, _ in held], committed=self.committed())
        for shot, until in held:
            self.trace("lease_held", shot, seconds_left=round(until - time.time(), 2))
        self.take_over_expired()

    def run(self):
        self.resume()
        while True:
            self.take_over_expired()
            shot = self.claim()
            if shot is None:
                held = self.held_by_others()
                if not held:
                    break
                time.sleep(max(0.05, min(0.5, held[0][1] - time.time() + 0.01)))
                continue
            out = self.submit_claimed(shot)
            timeouts = 0
            while out == "retry":
                timeouts += 1
                if timeouts > self.max_timeouts:
                    self._hold(shot, "provider_timeouts")
                    break
                time.sleep(self.backoff_s * 2 ** (timeouts - 1))
                out = self.submit_claimed(shot)
            if out == "cap":
                break
        self.trace("stopped", None, committed=self.committed(), states=self.states())

    def states(self):
        with self._db() as db:
            return dict(db.execute("select state, count(*) from shots group by state").fetchall())
