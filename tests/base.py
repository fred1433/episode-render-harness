import os
import secrets
import shutil
import tempfile
import unittest

# A canary key, made at run time so it can never already sit in the repository.
CANARY = "canary-" + secrets.token_hex(8)
os.environ["SIM_PROVIDER_KEY"] = CANARY


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="episode-")
        self.work = os.path.join(self.dir, "work")
        self.trace = os.path.join(self.dir, "trace.jsonl")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def events(self, name=None):
        import json
        if not os.path.exists(self.trace):
            return []
        with open(self.trace) as f:
            rows = [json.loads(l) for l in f]
        return [r for r in rows if name is None or r["event"] == name]
