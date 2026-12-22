#!/usr/bin/env python3
"""Behavior tests for the OPS-376 CI-2 age-limited Docker image prune.

Uses only the Python standard library and command shims; never contacts a VPS.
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


def between(start_marker, end_marker):
    script = remote_script()
    start = script.index(start_marker)
    end = script.index(end_marker, start)
    return script[start:end]


def prune_function():
    return between("prune_old_images() {", 'if [ "$before_pct" -lt "$THRESHOLD" ]; then')


def early_gate():
    return between("before_pct=$(pct)", "# ── Discover runner dirs")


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
            'if [ "$HOST_ID" != "ovh-devops-001" ]; then return 0; fi',
            'running container(s) present; no images removed',
            'priv docker image prune -a --filter "until=168h" -f',
            'priv docker image ls -a --filter "until=168h" --no-trunc',
        ):
            self.assertIn(value, text)
        function = prune_function()
        for banned in ("system prune", "builder prune", "container prune"):
            self.assertNotIn(banned, function)

    def test_exact_remote_payload_passes_bash_syntax(self):
        result = subprocess.run(
            ["bash", "-n"], input=remote_script(), capture_output=True,
            text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def run_prune(self, *, host="ovh-devops-001", event="schedule", dry="0",
                  percent=90, running="", inspect_fails=False, prune_fails=False):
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
  printf 'DANGLING_AND_TAGGED_OLD_IMAGE\\n'
elif [ "$1 $2" = 'image prune' ] && [ "$PRUNE_FAIL" = 1 ]; then
  exit 1
fi
""")
            docker.chmod(0o755)
            env = dict(os.environ)
            env.update(
                PATH=str(root) + os.pathsep + env.get("PATH", ""),
                DOCKER_LOG=str(log), RUNNING=running,
                INSPECT_FAIL="1" if inspect_fails else "0",
                PRUNE_FAIL="1" if prune_fails else "0",
            )
            script = f"""set -euo pipefail
HOST_ID={host}
EVENT_NAME={event}
DRY={dry}
S=""
priv() {{ "$@"; }}
id() {{ if [ "$1" = -u ]; then echo 0; else command id "$@"; fi; }}
pct() {{ echo {percent}; }}
{prune_function()}
prune_old_images
echo PRUNE_SURVIVED
"""
            result = run_bash(script, env=env)
            calls = log.read_text().splitlines() if log.exists() else []
            return result, calls

    def test_scheduled_prune_uses_only_age_limited_image_prune(self):
        result, calls = self.run_prune()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PRUNE_SURVIVED", result.stdout)
        self.assertIn("image prune -a --filter until=168h -f", calls)
        self.assertFalse(any("system prune" in call or "builder prune" in call for call in calls))
        self.assertFalse(any("container prune" in call for call in calls))

    def test_post_clean_80_percent_boundary(self):
        for percent, should_prune in ((81, True), (80, False), (79, False)):
            with self.subTest(percent=percent):
                result, calls = self.run_prune(percent=percent)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(
                    any(call.startswith("image prune ") for call in calls), should_prune, calls
                )

    def test_running_container_or_inspection_failure_skips_prune(self):
        for kwargs in ({"running": "running-1"}, {"inspect_fails": True}):
            with self.subTest(**kwargs):
                result, calls = self.run_prune(**kwargs)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(any(call.startswith("image prune ") for call in calls), calls)

    def test_dry_run_lists_all_old_candidates_without_deleting(self):
        result, calls = self.run_prune(dry="1", event="workflow_dispatch")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("image ls -a --filter until=168h --no-trunc", calls)
        self.assertIn("would run docker image prune -a --filter until=168h -f", result.stdout)
        self.assertFalse(any(call.startswith("image prune ") for call in calls), calls)

    def test_manual_non_dry_run_and_other_host_do_not_prune(self):
        for kwargs in ({"event": "workflow_dispatch"}, {"host": "ovh-staging"}):
            with self.subTest(**kwargs):
                result, calls = self.run_prune(**kwargs)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(calls, [])

    def test_prune_failure_does_not_abort_disk_report(self):
        result, calls = self.run_prune(prune_fails=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PRUNE_SURVIVED", result.stdout)
        self.assertIn("image prune failed", result.stderr)
        self.assertIn("image prune -a --filter until=168h -f", calls)

    def run_early_gate(self, *, host, event, dry="0", percent=84):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            log = root / "commands.log"
            for command in ("docker", "journalctl", "apt-get", "find", "rm", "du"):
                shim = root / command
                shim.write_text(f"""#!/bin/bash
printf '%s\\n' "{command} $*" >> "$COMMAND_LOG"
if [ "$1" = ps ] && [ "$2" = -q ]; then exit 0; fi
if [ "$1 $2" = 'image ls' ]; then printf 'OLD_IMAGE\\n'; fi
""")
                shim.chmod(0o755)
            id_shim = root / "id"
            id_shim.write_text("#!/bin/bash\n[ \"$1\" != -u ] || printf '0\\n'\n")
            id_shim.chmod(0o755)
            df = root / "df"
            df.write_text(f"""#!/bin/bash
case "$*" in
  *--output=pcent*) printf 'Pcent\\n{percent}%%\\n' ;;
  *--output=avail*) printf 'Filesystem 1B-blocks\\n/ 1000\\n' ;;
esac
""")
            df.chmod(0o755)
            env = dict(os.environ)
            env.update(PATH=str(root) + os.pathsep + env.get("PATH", ""), COMMAND_LOG=str(log))
            script = f"""set -euo pipefail
THRESHOLD=85
HOST_ID={host}
EVENT_NAME={event}
DRY={dry}
pct() {{ df --output=pcent / | awk 'NR==2 {{gsub(/%/, ""); print $1}}'; }}
avail() {{ df --output=avail -B1 / | awk 'NR==2 {{print $1}}'; }}
S=""
priv() {{ if [ -z "$S" ]; then "$@"; else $S "$@"; fi; }}
{early_gate()}
"""
            result = run_bash(script, env=env)
            calls = log.read_text().splitlines() if log.exists() else []
            return result, calls

    def test_below_threshold_band_is_image_only_then_exits(self):
        result, calls = self.run_early_gate(host="ovh-devops-001", event="schedule")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("image-prune check only", result.stdout)
        self.assertIn("docker image prune -a --filter until=168h -f", calls)
        for forbidden in ("journalctl", "apt-get", "find", "rm ", "du "):
            self.assertFalse(any(call.startswith(forbidden) for call in calls), calls)

    def test_below_threshold_manual_and_other_hosts_noop(self):
        for kwargs in (
            {"host": "ovh-devops-001", "event": "workflow_dispatch"},
            {"host": "ovh-staging", "event": "schedule"},
            {"host": "ovh-devops-001", "event": "schedule", "percent": 79},
        ):
            with self.subTest(**kwargs):
                result, calls = self.run_early_gate(**kwargs)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("under threshold; nothing to do", result.stdout)
                self.assertEqual(calls, [])

    def test_manual_dry_run_can_preview_below_threshold(self):
        result, calls = self.run_early_gate(
            host="ovh-devops-001", event="workflow_dispatch", dry="1"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("docker image ls -a --filter until=168h --no-trunc", calls)
        self.assertFalse(any(call.startswith("docker image prune ") for call in calls), calls)
        for forbidden in ("journalctl", "apt-get", "find", "rm ", "du "):
            self.assertFalse(any(call.startswith(forbidden) for call in calls), calls)


if __name__ == "__main__":
    unittest.main()
