#!/usr/bin/env python3
"""Tests for the label rail of runner-move-wh40k-01.yml (OPS-316; stdlib unittest).

Run from the repo root:  python3 -m unittest discover -s fleet -v

The 2026-12-13 move registered wh40k-runner-01 from a hardcoded label list that
dropped its pin label, and every wh40k 'data' job queued behind it. The workflow
now reads the labels from fleet/inventory.yml (462866a) and, after registering,
checks the pin label in the registration _diag log (2009fee). Nothing else runs
those two pieces before a real move, so these tests run the workflow's own code:

  1. The label read: the python heredoc is cut out of the workflow and run against
     the real fleet/inventory.yml (it must print that block's labels, pin label
     included) and against copies with the pin label removed, the runner's block
     missing and the labels line missing (each must exit non-zero, so the step
     aborts before anything is touched). The register call takes "$LABELS" and the
     workflow carries no hardcoded label list.
  2. The pin check: the _diag block is cut out of the workflow and run in bash
     (set -euo pipefail, as on the box) against sample Runner_*.log files, with a
     sudo shim and RUNNER_DIR pointed at a temp dir. The pin label present passes;
     a near-miss label (wh40k-runner-010, wh40k-runner-01-old), no labels line, no
     log at all, an unparsable line and a later log without the pin all abort.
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
ROOT = HERE.parent
WORKFLOW = ROOT / ".github" / "workflows" / "runner-move-wh40k-01.yml"
INVENTORY = HERE / "inventory.yml"
PIN = "wh40k-runner-01"
REAL_RUNNER_DIR = "RUNNER_DIR=/opt/runners/repo-ResearchMonkey-warhammer-40k-database-wh40k-runner-01"


def workflow_text():
    return WORKFLOW.read_text()


def label_heredoc():
    """The python program between LABELS=$(python3 - <<'PY' and its closing PY line."""
    lines = workflow_text().splitlines()
    start = [i for i, l in enumerate(lines) if l.strip() == "LABELS=$(python3 - <<'PY'"]
    if len(start) != 1:
        raise AssertionError("expected one LABELS=$(python3 - <<'PY' line, found %d" % len(start))
    body = []
    for l in lines[start[0] + 1:]:
        if l.strip() == "PY":
            break
        body.append(l)
    else:
        raise AssertionError("no closing PY line after the label heredoc")
    return textwrap.dedent("\n".join(body)) + "\n"


def inventory_labels():
    """The wh40k-runner-01 labels, read independently of the workflow's code."""
    block = INVENTORY.read_text().split("  - name: " + PIN + "\n", 1)[1].split("\n  - name: ", 1)[0]
    line = [l for l in block.splitlines() if l.strip().startswith("labels:")][0]
    return [x.strip() for x in line.split("[", 1)[1].rsplit("]", 1)[0].split(",") if x.strip()]


def diag_block():
    """The workflow's _diag pin check, from RUNNER_DIR= to the pin-label abort."""
    lines = workflow_text().splitlines()
    start = [i for i, l in enumerate(lines) if l.strip() == REAL_RUNNER_DIR]
    if len(start) != 1:
        raise AssertionError("expected one %s line, found %d" % (REAL_RUNNER_DIR, len(start)))
    out = []
    for l in lines[start[0]:]:
        out.append(l)
        if "MOVE-ABORT: pin label wh40k-runner-01 missing" in l:
            break
    else:
        raise AssertionError("no pin-label MOVE-ABORT line after RUNNER_DIR=")
    return textwrap.dedent("\n".join(out)) + "\n"


class LabelReadTest(unittest.TestCase):
    def run_extract(self, inventory_text):
        with tempfile.TemporaryDirectory() as d:
            (pathlib.Path(d) / "fleet").mkdir()
            (pathlib.Path(d) / "fleet" / "inventory.yml").write_text(inventory_text)
            return subprocess.run([sys.executable, "-I", "-c", label_heredoc()], cwd=d,
                                  capture_output=True, text=True, timeout=30)

    def test_real_inventory_gives_the_blocks_labels_with_the_pin(self):
        want = inventory_labels()
        self.assertIn(PIN, want, "fleet/inventory.yml itself must carry the pin label")
        self.assertEqual(len(want), 7)
        r = self.run_extract(INVENTORY.read_text())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), ",".join(want))

    def test_pin_removed_from_inventory_aborts(self):
        text = INVENTORY.read_text()
        cut = text.replace(", " + PIN + "]", "]", 1)
        self.assertNotEqual(cut, text, "fixture: the pin label was not found to remove")
        r = self.run_extract(cut)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("pin label wh40k-runner-01 missing", r.stderr)
        self.assertEqual(r.stdout.strip(), "")

    def test_block_missing_aborts(self):
        text = INVENTORY.read_text()
        cut = text.replace("- name: " + PIN + "\n", "- name: some-other-runner\n", 1)
        self.assertNotEqual(cut, text)
        r = self.run_extract(cut)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("block not found", r.stderr)

    def test_labels_line_missing_aborts(self):
        text = INVENTORY.read_text()
        block_start = text.index("- name: " + PIN + "\n")
        line_start = text.index("    labels:", block_start)
        line_end = text.index("\n", line_start) + 1
        r = self.run_extract(text[:line_start] + text[line_end:])
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("labels line not found", r.stderr)

    def test_register_call_uses_the_inventory_labels_only(self):
        t = workflow_text()
        self.assertIn('--labels "$LABELS"', t)
        self.assertEqual(len(re.findall(r"--labels\b", t)), 1, "one --labels, the inventory value")
        self.assertNotRegex(t, r"self-hosted\s*,\s*Linux", "a hardcoded label list is back")
        # LABELS is only ever the heredoc's output or a positional argument, never a literal
        self.assertNotRegex(t, r"LABELS=['\"]?[A-Za-z]", "LABELS assigned a literal")


    def test_the_remote_script_gets_the_inventory_labels(self):
        # the ssh call passes "$TOKEN" "$LABELS" in the order the remote reads them,
        # so --labels never receives the token (review L1)
        t = workflow_text()
        self.assertEqual(len(re.findall(r'bash -s -- /tmp/register-runner\.sh\.\$\$ "\$TOKEN" "\$LABELS" <<', t)), 1)
        self.assertEqual(len(re.findall(r'SCRIPT="\$1"; TOKEN="\$2"; LABELS="\$3"', t)), 1)

    def test_the_pin_check_runs_before_any_cleanup(self):
        # the _diag pin check must come after the registration and before the old
        # work dir is deleted, MOVE-OK and the end of the remote script (review L4)
        t = workflow_text()
        order = [t.index('--labels "$LABELS"'),
                 t.index("MOVE-ABORT: pin label wh40k-runner-01 missing"),
                 t.index('rm -rf -- "$OLD/_work_wh40k"'),
                 t.index("MOVE-OK:"),
                 t.index("\n          REMOTE\n")]
        self.assertEqual(order, sorted(order))


class DiagPinCheckTest(unittest.TestCase):
    def run_check(self, logs):
        """logs: list of (file name, text). Returns (rc, stdout)."""
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            rd = d / "runner"
            (rd / "_diag").mkdir(parents=True)
            for name, text in logs:
                (rd / "_diag" / name).write_text(text)
            shim = d / "bin"
            shim.mkdir()
            (shim / "sudo").write_text('#!/bin/bash\n[ "$1" = "-n" ] && shift\nexec "$@"\n')
            (shim / "sudo").chmod(0o755)
            block = diag_block()
            self.assertEqual(block.count(REAL_RUNNER_DIR), 1)
            script = "set -euo pipefail\n" + block.replace(REAL_RUNNER_DIR, "RUNNER_DIR=%s" % rd) + "echo CHECK-OK\n"
            env = dict(os.environ, PATH="%s:%s" % (shim, os.environ.get("PATH", "/usr/bin:/bin")))
            r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, timeout=30)
            return r.returncode, r.stdout

    @staticmethod
    def line(labels):
        return ("[2026-12-14 06:00:00Z INFO ConfigurationManager] Adding option 'labels': '%s'\n" % labels)

    def test_pin_present_passes(self):
        rc, out = self.run_check([("Runner_20261214-060000-utc.log",
                                   "[..] starting\n" + self.line("self-hosted,Linux,X64,vps,ci-runner,warhammer,wh40k-runner-01"))])
        self.assertEqual(rc, 0, out)
        self.assertIn("verified: pin label wh40k-runner-01 present", out)
        self.assertIn("CHECK-OK", out)

    def test_near_miss_labels_abort(self):
        for near in ("wh40k-runner-010", "wh40k-runner-01-old", "xwh40k-runner-01", "wh40k-runner-01 "):
            with self.subTest(near=near):
                rc, out = self.run_check([("Runner_1.log", self.line("self-hosted,Linux,%s" % near))])
                self.assertNotEqual(rc, 0, out)
                self.assertIn("MOVE-ABORT: pin label wh40k-runner-01 missing", out)
                self.assertNotIn("CHECK-OK", out)

    # With no labels line the remote script's set -euo pipefail ends it at the failing
    # grep | tail -1 assignment, before its "MOVE-ABORT: no labels line" message prints.
    # It still fails closed (non-zero, nothing verified, the disk step never reached);
    # these tests pin that, and accept the message if the workflow later prints it.
    def assert_aborted(self, rc, out):
        self.assertNotEqual(rc, 0, out)
        self.assertNotIn("verified: pin label", out)
        self.assertNotIn("CHECK-OK", out)

    def test_no_labels_line_aborts(self):
        rc, out = self.run_check([("Runner_1.log", "[..] registered, no option lines\n")])
        self.assert_aborted(rc, out)

    def test_no_diag_log_aborts(self):
        rc, out = self.run_check([])
        self.assert_aborted(rc, out)

    def test_unparsable_labels_line_aborts(self):
        rc, out = self.run_check([("Runner_1.log", "Adding option 'labels' (value hidden)\n")])
        self.assertNotEqual(rc, 0)
        self.assertIn("MOVE-ABORT: could not parse", out)

    def test_the_last_registration_counts(self):
        # an older log with the pin and a newer one without it: the newer one decides
        rc, out = self.run_check([
            ("Runner_20261213-060000-utc.log", self.line("self-hosted,wh40k-runner-01")),
            ("Runner_20261214-060000-utc.log", self.line("self-hosted,Linux,X64")),
        ])
        self.assertNotEqual(rc, 0, out)
        self.assertIn("MOVE-ABORT: pin label wh40k-runner-01 missing", out)


if __name__ == "__main__":
    unittest.main()
