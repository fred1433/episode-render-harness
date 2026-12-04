"""The provider key is read from the environment and never written anywhere."""
import os
import subprocess

from tests.base import CANARY, Case
from tools.scenarios import ROOT, run_inproc


def contains(folder, needle):
    hits = []
    for base, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d != ".git"]
        for f in files:
            try:
                with open(os.path.join(base, f), "rb") as fh:
                    if needle.encode() in fh.read():
                        hits.append(os.path.join(base, f))
            except OSError:
                pass
    return hits


class Canary(Case):
    def test_key_never_reaches_traces_logs_repo_or_site(self):
        run_inproc("harness", self.work, self.trace, shots=3, lose_on=[2])
        out = subprocess.run(["python3", "-m", "render.worker", "--mode", "harness", "--work",
                              self.work + "-cli", "--trace", self.trace, "--shots", "2"],
                             cwd=ROOT, capture_output=True, text=True)
        self.assertNotIn(CANARY, out.stdout + out.stderr)
        self.assertEqual(contains(self.dir, CANARY), [])
        self.assertEqual(contains(ROOT, CANARY), [])
        site = os.environ.get("SITE_DIR")
        if site:
            self.assertEqual(contains(site, CANARY), [])

    def test_worker_refuses_to_start_without_a_key(self):
        env = {k: v for k, v in os.environ.items() if k != "SIM_PROVIDER_KEY"}
        out = subprocess.run(["python3", "-m", "render.worker", "--mode", "harness", "--work",
                              self.work, "--trace", self.trace], cwd=ROOT, env=env,
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 2)
        self.assertIn("SIM_PROVIDER_KEY is not set", out.stderr)
