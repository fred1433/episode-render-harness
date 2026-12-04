"""A second worker starts while the first is still waiting on the provider, and a provider
that times out on every call. Both used to cost money or never end; both are fixed by the
lease and the bounded retries in render/harness.py."""
import os
import threading
import time

from render.harness import Harness, Trace
from render.provider import SimulatedProvider
from tests.base import Case
from tools.scenarios import harness_states, ledger_rows, orders_for

PRICE = 1.02  # 6 s at 0.17 $/s


class SlowProvider(SimulatedProvider):
    """Network latency before the provider accepts the order and writes its ledger row."""
    def submit(self, *a, **k):
        time.sleep(1.0)
        return super().submit(*a, **k)


class TwoWorkers(Case):
    def setUp(self):
        super().setUp()
        os.makedirs(self.work, exist_ok=True)

    def test_second_worker_started_mid_submission_never_orders_the_same_shot(self):
        cap = 2 * PRICE
        h1 = Harness(self.work, SlowProvider(self.work), Trace(self.trace, "w1"), cap=cap, worker="w1")
        h1.plan(3, 6.0)
        h2 = Harness(self.work, SimulatedProvider(self.work), Trace(self.trace, "w2"), cap=cap, worker="w2")
        self.assertEqual(h1.claim(1), 1)
        out = {}
        t = threading.Thread(target=lambda: out.setdefault("w1", h1.submit_claimed(1)))
        t.start()
        time.sleep(0.3)   # w1 has reserved and is waiting on the provider
        h2.run()          # w2 starts up while shot 1 is in flight
        t.join()
        self.assertEqual(out["w1"], "verified")
        self.assertEqual(orders_for(self.work, 1), 1)
        spend = round(sum(r["cost"] for r in ledger_rows(self.work)), 2)
        self.assertLessEqual(spend, cap)
        self.assertTrue(any(e["shot"] == 1 for e in self.events("lease_held")))

    def test_order_not_found_after_the_lease_stays_on_hold(self):
        """'Not found' right after a submission proves nothing: no new order, money kept reserved."""
        h = Harness(self.work, SimulatedProvider(self.work), Trace(self.trace, "w2"), worker="w2", lease_s=0.2)
        h.plan(1, 6.0)
        self.assertEqual(h.claim(1), 1)
        key = h.key_for(1, 1, 1)
        with h._db() as db:  # a worker reserved and wrote the key, then vanished before the provider wrote anything
            db.execute("insert into charges values(?,?,?,?,?)", (key, 1, 1, PRICE, "reserved"))
            db.execute("update shots set state='submitting', key=?, owner='gone', lease_until=? where shot=1",
                       (key, time.time() - 1))
        h.run()
        self.assertEqual(orders_for(self.work, 1), 0)
        self.assertEqual(harness_states(self.work)[1]["state"], "on_hold")
        self.assertEqual(h.committed(), PRICE)

    def test_provider_timing_out_on_every_call_ends_on_hold(self):
        p = SimulatedProvider(self.work, timeout_rate=1.0)
        h = Harness(self.work, p, Trace(self.trace, "w"), worker="w", backoff_s=0.01)
        h.plan(2, 6.0)
        calls = {"n": 0}
        orig = p.submit

        def counted(*a, **k):
            calls["n"] += 1
            if calls["n"] > 50:
                raise AssertionError("more than 50 calls for two shots: retries are not bounded")
            return orig(*a, **k)
        p.submit = counted
        h.run()
        self.assertEqual({s["state"] for s in harness_states(self.work).values()}, {"on_hold"})
        self.assertLessEqual(calls["n"], 2 * (1 + h.max_timeouts))
        self.assertEqual(len(ledger_rows(self.work)), 0)
        self.assertEqual(h.committed(), 0)
