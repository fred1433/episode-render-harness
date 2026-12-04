"""The other injected cases, one test each."""
import threading

from render.harness import Harness, Trace, probe
from render.provider import SimulatedProvider
from tests.base import Case
from tools.scenarios import harness_states, ledger_rows, orders_for, run_inproc

PRICE = 1.02  # 6 s at 0.17 $/s


class Cases(Case):
    def harness(self, worker="w1", cap=None, **kw):
        p = SimulatedProvider(self.work, **kw)
        return Harness(self.work, p, Trace(self.trace, worker), cap=cap, worker=worker), p

    def test_double_submission_with_the_same_key_places_one_order(self):
        h, _ = self.harness()
        h.plan(3, 6.0)
        self.assertEqual(h.claim(1), 1)
        self.assertEqual(h.submit_claimed(1), "verified")
        # the same job is delivered again (a retried message, a second click)
        with h._db() as db:
            db.execute("update shots set state='claimed', owner='w1' where shot=1")
        h.submit_claimed(1)
        self.assertEqual(orders_for(self.work, 1), 1)
        self.assertTrue(self.events("duplicate_key_blocked"))

    def test_two_workers_cannot_take_the_same_shot(self):
        import os
        os.makedirs(self.work, exist_ok=True)
        h1, _ = self.harness("w1")
        h1.plan(10, 6.0)
        h2, _ = self.harness("w2")
        got, gate = [], threading.Barrier(2)

        def take(h):
            gate.wait()
            got.append(h.claim(5))
        threads = [threading.Thread(target=take, args=(h,)) for h in (h1, h2)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(sorted(got, key=str), [5, None])

    def test_crash_after_payment_before_checkpoint_in_process(self):
        run_inproc("harness", self.work, self.trace, shots=5, lose_on=[3])
        self.assertEqual(orders_for(self.work, 3), 1)
        self.assertTrue(self.events("recovered_by_key"))

    def test_short_clip_is_billed_but_never_verified(self):
        run_inproc("harness", self.work, self.trace, shots=5, truncate_on=[3])
        self.assertTrue(any(e["shot"] == 3 for e in self.events("rejected_short_clip")))
        self.assertEqual(orders_for(self.work, 3), 2)
        self.assertEqual(harness_states(self.work)[3]["state"], "verified")

    def test_naive_loop_marks_a_short_clip_ready(self):
        """Documents the defect planted in render/naive.py."""
        ready = run_inproc("naive", self.work, self.trace, shots=5, truncate_on=[3])
        self.assertLess(probe(ready[3])["video_s"], 6.0)

    def test_cap_reached_mid_episode(self):
        run_inproc("harness", self.work, self.trace, shots=10, cap=5.5)
        spend = sum(r["cost"] for r in ledger_rows(self.work))
        self.assertLessEqual(spend, 5.5)
        self.assertEqual(len(ledger_rows(self.work)), 5)
        self.assertTrue(self.events("cap_block"))

    def test_unknown_order_counts_against_the_cap(self):
        run_inproc("harness", self.work, self.trace, shots=10, cap=2 * PRICE,
                   lose_on=[2], lookup=False)
        self.assertEqual(len(ledger_rows(self.work)), 2)
        self.assertEqual(harness_states(self.work)[2]["state"], "unknown")
        self.assertTrue(self.events("cap_block"))

    def test_naive_cap_ignores_lost_orders(self):
        """Documents the defect planted in render/naive.py. The cap is a whole number of
        orders, so checking after spending alone does not cross it: only the lost order does."""
        cap = 5 * PRICE
        control = self.work + "-control"
        run_inproc("naive", control, self.trace, shots=10, cap=cap)
        self.assertLessEqual(round(sum(r["cost"] for r in ledger_rows(control)), 2), cap)
        run_inproc("naive", self.work, self.trace, shots=10, cap=cap, lose_on=[2])
        spend = round(sum(r["cost"] for r in ledger_rows(self.work)), 2)
        self.assertEqual(spend, round(cap + PRICE, 2))

    def test_late_result_for_an_older_version_is_ignored(self):
        h, p = self.harness()
        h.plan(5, 6.0)
        key_v1 = h.key_for(4, 1, 1)
        late = p.submit(key_v1, 4, 1, 6.0)         # v1 is ordered ...
        h.revise(4, "char-ref-v4")                 # ... the editor changes the shot ...
        self.assertEqual(h._accept(4, 1, key_v1, late), "stale")  # ... v1 arrives late
        h.run()
        s = harness_states(self.work)[4]
        self.assertEqual((s["state"], s["version"], s["ref_version"]), ("verified", 2, "char-ref-v4"))

    def test_every_shot_records_its_reference_version(self):
        run_inproc("harness", self.work, self.trace, shots=4)
        self.assertEqual({s["ref_version"] for s in harness_states(self.work).values()}, {"char-ref-v3"})
