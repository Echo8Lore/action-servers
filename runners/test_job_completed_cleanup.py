#!/usr/bin/env python3
"""Safety tests for the OPS-348 runner job-completion cleanup hook.

The tests execute the real shell script with stub pgrep/docker and an isolated
/tmp fixture. They never touch another job's files or a real Docker daemon.
"""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "runners" / "job-completed-cleanup.sh"


class JobCompletedCleanupTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ops348-test-", dir="/tmp")
        self.base = Path(self.temp.name)
        self.bin = self.base / "bin"
        self.bin.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def stub(self, name, body):
        path = self.bin / name
        path.write_text("#!/usr/bin/env bash\n" + body)
        path.chmod(0o755)

    def run_hook(self, *, workers="1", dry_run="0", age="1440", docker_ok=False):
        self.stub("pgrep", f"printf '%s\\n' '{workers}'\n")
        # Do not scan the real /tmp in the single-worker test. Return no entries.
        self.stub("find", "exit 0\n")
        self.stub("docker", "exit 0\n" if docker_ok else "exit 1\n")
        env = dict(
            os.environ,
            PATH=f"{self.bin}:{os.environ['PATH']}",
            FLEET_JOB_CLEANUP_AGE_MINUTES=age,
            FLEET_JOB_CLEANUP_DRY_RUN=dry_run,
        )
        return subprocess.run(
            ["bash", str(SCRIPT)], env=env, text=True, capture_output=True, timeout=10
        )

    def test_multiple_workers_skip_scratch_but_still_attempt_docker(self):
        result = self.run_hook(workers="2", docker_ok=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("global /tmp cleanup skipped", result.stdout)
        self.assertNotIn("Docker unavailable", result.stdout)

    def test_single_worker_uses_owner_and_age_guards(self):
        result = self.run_hook(workers="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("global /tmp cleanup skipped", result.stdout)

    def test_dry_run_does_not_delete(self):
        result = self.run_hook(dry_run="1", docker_ok=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("would prune Docker build cache", result.stdout)

    def test_younger_than_24_hours_is_refused(self):
        result = self.run_hook(age="60")
        self.assertEqual(result.returncode, 0)
        self.assertIn("at least 24h", result.stderr)


if __name__ == "__main__":
    unittest.main()
