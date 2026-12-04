"""A worker is killed after the provider billed shot 37 and before the answer was saved."""
from tests.base import Case
from tools.scenarios import harness_states, ledger_rows, orders_for, run_kill


class KillAt37(Case):
    def test_harness_recovers_shot_37_without_paying_again(self):
        run_kill("harness", self.work, self.trace)
        self.assertEqual(orders_for(self.work, 37), 1)
        for shot in range(1, 37):
            self.assertEqual(orders_for(self.work, shot), 1, f"shot {shot} ordered twice")
        self.assertTrue(any(e["shot"] == 37 for e in self.events("recovered_by_key")))
        states = harness_states(self.work)
        self.assertEqual({s["state"] for s in states.values()}, {"verified"})

    def test_harness_without_lookup_blocks_shot_37(self):
        run_kill("harness", self.work, self.trace, no_lookup_after=True)
        self.assertEqual(orders_for(self.work, 37), 1)
        self.assertEqual(harness_states(self.work)[37]["state"], "unknown")
        self.assertEqual(len(ledger_rows(self.work)), 100)

    def test_naive_loop_orders_shots_1_to_37_twice(self):
        """Documents the defect planted in render/naive.py."""
        run_kill("naive", self.work, self.trace)
        for shot in range(1, 38):
            self.assertEqual(orders_for(self.work, shot), 2)
