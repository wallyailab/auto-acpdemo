import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import archive_runs as a


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        skill = base / "skill"
        cli = skill / "tools/acp-deploy-cli"
        jobs = cli / "global-orchestrator/jobs"
        jobs.mkdir(parents=True)
        ctx = patch.multiple(a, SKILL=skill, CLI=cli, JOBS=jobs, ARCHIVES=base/"archives")
        ctx.start()
        self.addCleanup(ctx.stop)
        self.name = "quick-acp-20261214-101823-ec8d"
        self.job = jobs / self.name
        self.job.mkdir()
        self.state = self.job / "job-state.json"
        self.state.write_text(json.dumps(dict(status="success", runId=self.name)))

    def test_protected(self):
        self.assertEqual(list(a.candidates(1)), [])
        locks = a.JOBS.parent/"locks"
        locks.mkdir()
        (locks/"run.lock").write_text(json.dumps(dict(runId=self.name)))
        self.assertEqual(list(a.candidates(0)), [])
        (locks/"run.lock").unlink()
        self.state.write_text(json.dumps(dict(status="running", runId=self.name)))
        self.assertEqual(list(a.candidates(0)), [])

    def test_round_trip(self):
        content = self.state.read_bytes()
        a.archive(a.candidates(0), False)
        self.assertTrue(self.state.exists())
        a.archive(a.candidates(0), True)
        self.assertFalse(self.state.exists())
        name = next(a.ARCHIVES.iterdir()).name
        a.restore(name, False)
        self.assertFalse(self.state.exists())
        a.restore(name, True)
        self.assertEqual(content, self.state.read_bytes())
        self.state.write_text("changed")
        with self.assertRaises(FileExistsError):
            a.restore(name, True)
        self.assertEqual("changed", self.state.read_text())
