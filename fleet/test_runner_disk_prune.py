#!/usr/bin/env python3
"""Behavior tests for the OPS-376 CI-2 age-limited Docker image prune.

Uses only the Python standard library and a Docker shim; never contacts a VPS.
"""

import os
import pathlib
import subprocess
import tempfile
import textwrap
import unittest

HERE = pathlib.Path(__file__).resolve().parent
WORKFLOW = HERE.parent / ".github" / "workflows" / "runner-disk-clean.yml"


def remote_script():
    """Extract only the remote heredoc body, not the outer GitHub run block."""
    lines = WORKFLOW.read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if "<<'CLEAN'" in line) + 1
    end = next(i for i in range(start, len(lines)) if lines[i].strip() == "CLEAN")
    return textwrap.dedent("\n".join(lines[start:end])).strip() + "\n"


def section(start_marker, end_marker):
    script = remote_script()
    start = script.index(start_marker)
    end = script.index(end_marker, start)
    return script[start:end]


def run_bash(script, env=None):
    return subprocess.run(
        ["bash", "-c", script], env=env, capture_output=True, text=True, timeout=30
    )


class RunnerDiskPruneTest(unittest.TestCase):
    def test_static_safety_and_remote_host_plumbing(self):
        text = WORKFLOW.read_text()
        for value in (
            '"$THRESHOLD" "$DRY_RUN" "$PRUNE" "$EVENT_NAME" "$HOST_ID"',
            'THRESHOLD="$1"; DRY="$2"; PRUNE="${3:-0}"; EVENT_NAME="${4:-workflow_dispatch}"; HOST_ID="${5:?missing host id}"',
            'if [ "$after_clean_pct" -le 80 ]; then',
            'if [ "$HOST_ID" = "ovh-devops-001" ]; then',
            'running container(s) present; no images removed',
            'priv docker image prune -a --filter "until=168h" -f',
        ):
            self.assertIn(value, text)
        # Existing manual operator-gated broad prune remains separate from the new
        # scheduled image-only path. The new block itself contains neither command.
        prune_block = section("after_clean_pct=$(pct)", "after_pct=$(pct)")
        self.assertNotIn("system prune", prune_block)
        self.assertNotIn("builder prune", prune_block)
        self.assertNotIn("container prune", prune_block)

    def test_exact_remote_payload_passes_bash_syntax(self):
        result = subprocess.run(
            ["bash", "-n"], input=remote_script(), capture_output=True,
            text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_threshold_gate(self):
        gate = section("before_pct=$(pct)", "# Privilege prefix")
        for host, event, percent, survived in (
            ("ovh-staging", "schedule", 84, False),
            ("ovh-devops-001", "schedule", 84, True),
            ("ovh-devops-001", "schedule", 79, False),
            ("ovh-devops-001", "workflow_dispatch", 84, False),
        ):
            with self.subTest(host=host, event=event, percent=percent):
                script = f"""set -euo pipefail
pct() {{ echo {percent}; }}
avail() {{ echo 1000; }}
THRESHOLD=85
HOST_ID={host}
EVENT_NAME={event}
{gate}
echo GATE_SURVIVED
"""
                result = run_bash(script)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual("GATE_SURVIVED" in result.stdout, survived, result.stdout)

    def run_prune(self, *, host="ovh-devops-001", event="schedule", dry="0",
                  running="", inspect_fails=False):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            log = root / "docker.log"
            docker = root / "docker"
            docker.write_text("""#!/bin/bash
printf '%s\\n' "$*" >> "$DOCKER_LOG"
if [ "$1" = ps ] && [ "$2" = -q ]; then
  if [ "$INSPECT_FAIL" = 1 ]; then exit 1; fi
  [ -z "$RUNNING" ] || printf '%s\\n' "$RUNNING"
elif [ "$1 $2" = 'image ls' ]; then
  printf 'OLD_IMAGE\\n'
fi
""")
            docker.chmod(0o755)
            env = dict(os.environ)
            env.update(
                PATH=str(root) + os.pathsep + env.get("PATH", ""),
                DOCKER_LOG=str(log), RUNNING=running,
                INSPECT_FAIL="1" if inspect_fails else "0",
            )
            script = f"""set -euo pipefail
HOST_ID={host}
EVENT_NAME={event}
DRY={dry}
S=""
priv() {{ "$@"; }}
id() {{ if [ "$1" = -u ]; then echo 0; else command id "$@"; fi; }}
pct() {{ echo 90; }}
{section("after_clean_pct=$(pct)", "after_pct=$(pct)")}
echo PRUNE_SURVIVED
"""
            result = run_bash(script, env=env)
            calls = log.read_text().splitlines() if log.exists() else []
            return result, calls

    def test_no_running_containers_invokes_only_age_limited_image_prune(self):
        result, calls = self.run_prune()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PRUNE_SURVIVED", result.stdout)
        self.assertIn("image prune -a --filter until=168h -f", calls)
        self.assertFalse(any("system prune" in call or "builder prune" in call for call in calls))
        self.assertFalse(any("container prune" in call for call in calls))

    def test_running_container_skips_entire_prune(self):
        result, calls = self.run_prune(running="running-1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("running container(s) present", result.stdout)
        self.assertFalse(any(call.startswith("image prune ") for call in calls), calls)

    def test_dry_run_never_removes_images(self):
        result, calls = self.run_prune(dry="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("would run docker image prune -a --filter until=168h -f", result.stdout)
        self.assertFalse(any(call.startswith("image prune ") for call in calls), calls)

    def test_other_host_never_touches_docker(self):
        result, calls = self.run_prune(host="ovh-staging")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [])

    def test_container_inspection_failure_skips_prune(self):
        result, calls = self.run_prune(inspect_fails=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("cannot inspect running containers", result.stdout)
        self.assertFalse(any(call.startswith("image prune ") for call in calls), calls)


if __name__ == "__main__":
    unittest.main()
