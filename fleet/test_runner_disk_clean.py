#!/usr/bin/env python3
"""Behavioural regression tests for runner-disk-clean.yml's size measurements.

The remote cleanup block runs under `set -euo pipefail`. A file can vanish
between `find` and `du`, making xargs exit 123; on CI-2 dry run 50914999046
this aborted the whole clean before any deletion. Sibling `du` measurements
can fail for the same race. Those sizes are diagnostic only, so every such
assignment must be best-effort.

Run from the repo root: python3 fleet/test_runner_disk_clean.py
"""

import os
import pathlib
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest

HERE = pathlib.Path(__file__).resolve().parent
WORKFLOW = HERE.parent / ".github" / "workflows" / "runner-disk-clean.yml"


def diagnostic_assignments():
    """The three diagnostic SZ assignments, exactly as written in the workflow."""
    text = textwrap.dedent(WORKFLOW.read_text())
    # Match complete shell assignments rather than merely searching for "|| true".
    # This rejects a guard in a comment or incorrectly placed inside a pipeline.
    return re.findall(
        r'^(?P<indent>[ ]*)SZ=\$\((?:priv )?(?P<body>.*?)\)$',
        text,
        flags=re.MULTILINE,
    )


class RunnerDiskCleanGuardTest(unittest.TestCase):
    def test_all_diagnostic_size_assignments_survive_du_failure(self):
        assignments = diagnostic_assignments()
        # runner diag, tool/Playwright, npm/pip/yarn, and the pre-existing /tmp tier.
        # All are diagnostic-only and must tolerate du/xargs disappearing-file races.
        self.assertGreaterEqual(len(assignments), 3, assignments)
        self.assertTrue(any("xargs -0 -r du" in body for _, body in assignments))
        self.assertTrue(any('du -sh "$e"' in body for _, body in assignments))
        self.assertTrue(any('du -sh "$c"' in body for _, body in assignments))
        for indent, body in assignments:
            with self.subTest(body=body):
                self.assertTrue(body.endswith("|| true"),
                                "diagnostic assignment must guard the complete pipeline: " + body)
                with tempfile.TemporaryDirectory() as d:
                    root = pathlib.Path(d)
                    bin_dir = root / "bin"
                    bin_dir.mkdir()
                    # Execute the workflow's own assignment with a `du` that fails.
                    # No deletion commands are included in this focused test.
                    shim = bin_dir / "du"
                    shim.write_text("#!/bin/bash\nexit 123\n")
                    shim.chmod(0o755)
                    script = "set -euo pipefail\n" + indent + body + "\n"
                    script += "echo SURVIVED\n"
                    env = dict(os.environ)
                    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
                    result = subprocess.run(
                        ["bash", "-c", script],
                        capture_output=True,
                        text=True,
                        env=env,
                        timeout=30,
                    )
                    self.assertEqual(result.returncode, 0,
                                     f"diagnostic measurement aborted cleanup: {result.stderr}")
                    self.assertIn("SURVIVED", result.stdout)


if __name__ == "__main__":
    unittest.main()
