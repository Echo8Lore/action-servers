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
import tempfile
import textwrap
import unittest

HERE = pathlib.Path(__file__).resolve().parent
WORKFLOW = HERE.parent / ".github" / "workflows" / "runner-disk-clean.yml"


def diagnostic_assignments():
    """Return (variable, indentation, exact shell body) for every size assignment."""
    text = textwrap.dedent(WORKFLOW.read_text())
    # Capture the complete assignment so a guard in a comment or incorrectly
    # placed inside a pipeline cannot pass. Include both SZ and SZ2 tiers.
    return re.findall(
        r'^(?P<indent>[ ]*)(?P<name>SZ2?)=\$\((?P<body>.*)\)$',
        text,
        flags=re.MULTILINE,
    )


class RunnerDiskCleanGuardTest(unittest.TestCase):
    def test_all_diagnostic_size_assignments_survive_du_failure(self):
        assignments = diagnostic_assignments()
        # runner diag, tool/Playwright, Chrome session dirs, npm/pip/yarn, and both /tmp tiers.
        self.assertEqual(len(assignments), 6, assignments)
        self.assertTrue(any(name == "SZ2" for _, name, _ in assignments))
        for indent, name, body in assignments:
            with self.subTest(assignment=name, body=body):
                self.assertTrue(body.endswith("|| true"),
                                "diagnostic assignment must guard the complete pipeline: " + body)
                with tempfile.TemporaryDirectory() as d:
                    root = pathlib.Path(d)
                    bin_dir = root / "bin"
                    bin_dir.mkdir()
                    du_log = root / "du-called"
                    fake_path = root / "vanished-file"
                    # Execute the workflow's exact assignment, including `priv`.
                    # These shims only measure; they never delete anything.
                    (bin_dir / "du").write_text(
                        "#!/bin/bash\nprintf 'called\\n' >> \"$DU_LOG\"\nexit 123\n"
                    )
                    (bin_dir / "find").write_text(
                        "#!/bin/bash\n"
                        "for arg in \"$@\"; do\n"
                        "  if [ \"$arg\" = '-print0' ]; then\n"
                        "    printf '%s\\0' \"$FAKE_PATH\"\n"
                        "    exit 0\n"
                        "  fi\n"
                        "done\n"
                        "printf '%s\\n' \"$FAKE_PATH\"\n"
                    )
                    for shim in (bin_dir / "du", bin_dir / "find"):
                        shim.chmod(0o755)
                    script = """set -euo pipefail
priv() { command "$@"; }
d=%s
e=%s
c=%s
g=%s
""" % (root / "runner", root / "tool", root / "cache", root / "chrome")
                    script += indent + name + "=$(" + body + ")\n"
                    script += "echo SURVIVED\n"
                    env = dict(os.environ)
                    env.update({
                        "PATH": str(bin_dir) + os.pathsep + env.get("PATH", ""),
                        "DU_LOG": str(du_log),
                        "FAKE_PATH": str(fake_path),
                    })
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
                    self.assertTrue(du_log.exists() and du_log.read_text(),
                                    f"the failing du shim was never invoked: {body}")


if __name__ == "__main__":
    unittest.main()
