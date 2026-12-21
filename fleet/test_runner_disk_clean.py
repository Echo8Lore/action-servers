#!/usr/bin/env python3
"""Regression test for runner-disk-clean.yml's remote cleanup block (OPS-376).

The remote block runs under `set -euo pipefail`. Measuring old runner `_diag`
logs can race a log file that vanishes between `find` and `du`; xargs then
exits 123 and, without a guard, kills the whole clean before it deletes
anything (CI-2 dry run 50914999046, 2026-12-21). The size is diagnostic only,
so the pipeline must be best-effort.

Run from the repo root: python3 fleet/test_runner_disk_clean.py
"""

import pathlib
import unittest

HERE = pathlib.Path(__file__).resolve().parent
WORKFLOW = HERE.parent / ".github" / "workflows" / "runner-disk-clean.yml"


class RunnerDiskCleanGuardTest(unittest.TestCase):
    def test_runner_diag_size_pipeline_is_race_guarded(self):
        lines = WORKFLOW.read_text().splitlines()
        matches = [
            ln for ln in lines
            if ln.strip().startswith('SZ=$(priv find "$d"')
        ]
        self.assertEqual(len(matches), 1,
                         "runner-disk-clean.yml: expected exactly one runner-diag size line")
        self.assertIn("|| true", matches[0],
                      "runner-disk-clean.yml: runner-diag size must be best-effort (xargs 123)")


if __name__ == "__main__":
    unittest.main()
