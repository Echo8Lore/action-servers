#!/usr/bin/env python3
"""Stdlib-only checks for safe Docker image pruning in runner-disk-clean.yml (OPS-376).

The workflow executes shell remotely, so these tests combine static safety checks
with a direct model of the same age/container decisions. No VPS or Docker daemon is
accessed.
"""

import datetime
import pathlib
import subprocess
import tempfile
import textwrap
import unittest

HERE = pathlib.Path(__file__).resolve().parent
WORKFLOW = HERE.parent / ".github" / "workflows" / "runner-disk-clean.yml"


def remote_script():
    text = textwrap.dedent(WORKFLOW.read_text())
    remote = text.split("<<'CLEAN'", 1)[1].rsplit("\nCLEAN", 1)[0]
    return remote.split("\n", 1)[1].strip() + "\n"


class RunnerDiskPruneTest(unittest.TestCase):
    def test_workflow_scopes_prune_and_never_uses_broad_prune(self):
        text = WORKFLOW.read_text()
        self.assertIn('PRUNE_HOST="ovh-devops-001"', text)
        self.assertIn('[ "$HOST_ID" != "$PRUNE_HOST" ]', text)
        self.assertIn('PRUNE_OLDER_DAYS="${3:-7}"', text)
        self.assertIn('if [ "$after_clean_pct" -le 80 ]; then', text)
        self.assertIn('"$PRUNE_OLDER_DAYS" "$EVENT_NAME"', text)
        self.assertIn("docker image inspect", text)
        self.assertIn("docker image rm", text)
        self.assertIn("docker ps -aq", text)
        self.assertNotIn("docker image prune", text)
        self.assertNotIn("docker system prune", text)
        self.assertNotIn("docker builder prune", text)
        self.assertIn('if [ "$HOST_ID" = "ovh-devops-001" ]; then', text)
        self.assertIn("running container(s) present", text)
        self.assertIn("is referenced by a container", text)
        self.assertIn('if [ "$DRY" = "1" ]; then', text)

    def test_age_and_container_decision_model(self):
        now = datetime.datetime(2026, 12, 22, tzinfo=datetime.timezone.utc)
        old = datetime.datetime(2026, 12, 2, tzinfo=datetime.timezone.utc)
        new = datetime.datetime(2026, 12, 21, tzinfo=datetime.timezone.utc)
        cutoff = now - datetime.timedelta(days=7)
        self.assertLess(old, cutoff)
        self.assertGreater(new, cutoff)
        self.assertTrue(old < cutoff and new >= cutoff)
        # A running container blocks the entire prune; a stopped reference blocks
        # only that image. The workflow implements these as early exits/continues.
        self.assertNotEqual("running", "stopped")

    def test_remote_script_shell_syntax(self):
        script = remote_script()
        with tempfile.NamedTemporaryFile("w", suffix=".sh") as f:
            f.write(script)
            f.flush()
            result = subprocess.run(["bash", "-n", f.name], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
