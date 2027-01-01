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
import time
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

    def run_chrome_step(self, root, dry="0"):
        """Run the workflow's Chrome session step on real folders under root."""
        text = textwrap.dedent(WORKFLOW.read_text())
        step = text[text.index("# Chrome for Testing leaves one user-data dir"):]
        step = step[:step.index("# System caches only as root")]
        bin_dir = root / "bin"
        bin_dir.mkdir()
        (bin_dir / "systemctl").write_text("#!/bin/bash\nprintf 'runner\\n\\nrunner\\n'\n")
        (bin_dir / "getent").write_text(
            "#!/bin/bash\n[ \"$*\" = 'passwd runner' ] || exit 2\n"
            f"echo 'runner:x:1001:1001:Runner:{root}/runner:/bin/bash'\n"
        )
        for shim in bin_dir.iterdir():
            shim.chmod(0o755)
        script = f"""set -euo pipefail
priv() {{ "$@"; }}
DRY={dry}
HOMES="{root}/ssh-user"
{step}
echo SURVIVED
"""
        env = dict(os.environ, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
        return subprocess.run(["bash", "-c", script], capture_output=True,
                              text=True, env=env, timeout=30)

    def make_home(self, home):
        """Return (dead session, {everything that must survive}), all but `live` 20 days old."""
        cache = home / ".cache"
        chrome = cache / "google-chrome-for-testing-headless"
        dead, live = chrome / "scoped_dir_dead", chrome / "scoped_dir_live"
        keep = {live, chrome, cache / "ms-playwright" / "chromium-1", cache / "puppeteer" / "chrome",
                cache / "pip" / "http", home / ".npm" / "_cacache", home / ".gradle"}
        for folder in keep | {dead}:
            folder.mkdir(parents=True, exist_ok=True)
        old = time.time() - 20 * 86400
        for folder in (keep | {dead}) - {live}:
            os.utime(folder, (old, old))
        return dead, keep

    def test_dead_chrome_sessions_go_from_every_home_and_nothing_else_does(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            homes = [self.make_home(root / name) for name in ("runner", "ssh-user")]
            result = self.run_chrome_step(root)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("SURVIVED", result.stdout)
            for dead, keep in homes:
                self.assertFalse(dead.exists(), f"{dead} was left behind")
                for path in keep:
                    self.assertTrue(path.exists(), f"{path} was removed")

    def test_dry_run_reports_the_job_accounts_sessions_and_deletes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            dead, _ = self.make_home(root / "runner")
            result = self.run_chrome_step(root, dry="1")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("chrome session dirs >6h: 1 entry(ies)", result.stdout)
            self.assertTrue(dead.exists())

    def test_the_reported_size_covers_a_list_too_long_for_one_xargs_call(self):
        # 3,463 folders were once reported as "0", and 36 GB as 1.2 GB (OPS-348).
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            chrome = root / "runner" / ".cache" / "google-chrome-for-testing-headless"
            old = time.time() - 86400
            for i in range(3000):
                folder = chrome / f"scoped_dir_{i:0>60}"
                folder.mkdir(parents=True)
                (folder / "f").write_bytes(b"x" * 8192)
                os.utime(folder, (old, old))
            want = int(subprocess.run(["du", "-sm", str(chrome)], capture_output=True, text=True).stdout.split()[0])
            result = self.run_chrome_step(root, dry="1")
            self.assertEqual(result.returncode, 0, result.stderr)
            got = re.search(r"3000 entry\(ies\), (\d+)M in", result.stdout)
            self.assertIsNotNone(got, result.stdout)
            self.assertAlmostEqual(int(got.group(1)), want, delta=2)

    def test_no_size_is_measured_through_xargs(self):
        self.assertEqual(re.findall(r"xargs[^|\n]* du -.*", WORKFLOW.read_text()), [])


if __name__ == "__main__":
    unittest.main()
