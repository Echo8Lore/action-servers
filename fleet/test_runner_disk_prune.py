#!/usr/bin/env python3
"""Static and behavioural checks for age-limited Docker image pruning (OPS-376).

Run from the repository root: python3 fleet/test_runner_disk_prune.py
"""

import os
import pathlib
import re
import subprocess
import tempfile
import textwrap
import unittest

import yaml

HERE = pathlib.Path(__file__).resolve().parent
WORKFLOW = HERE.parent / ".github" / "workflows" / "runner-disk-clean.yml"


def remote_script():
    data = yaml.safe_load(WORKFLOW.read_text())
    jobs = data["jobs"]
    steps = jobs["clean-disk"]["steps"]
    run = next(s["run"] for s in steps if s.get("name", "").startswith("Clean regenerable"))
    remote = textwrap.dedent(run).split("<<'CLEAN'", 1)[1].rsplit("\nCLEAN", 1)[0]
    return remote.split("\n", 1)[1].strip() + "\n"


class RunnerDiskPruneTest(unittest.TestCase):
    def test_age_limited_prune_is_image_only_and_uses_docker_age_filter(self):
        script = remote_script()
        self.assertIn('PRUNE_OLDER_DAYS="${4:-0}"', script)
        self.assertIn('"$PRUNE" "$PRUNE_OLDER_DAYS" <<\'CLEAN\'', WORKFLOW.read_text())
        self.assertIn('docker image prune -af --filter "until=$(( PRUNE_OLDER_DAYS * 24 ))h"', script)
        self.assertNotRegex(script, r'docker image prune[^\n]*\$\{?OLD_IMAGE')
        age_block = script.split('if [ "$PRUNE_OLDER_DAYS" != "0" ]; then', 1)[1].split('elif [ "$PRUNE" = "1" ]', 1)[0]
        self.assertIn('if [ "$DRY" = "1" ]; then', age_block)
        self.assertNotIn('docker builder prune', age_block)
        self.assertNotIn('docker system prune', age_block)

    def test_prune_command_survives_pipeline_and_dry_run_does_not_call_it(self):
        # Execute the real age-limited branch with a Docker shim. This catches bad
        # argument construction and proves dry_run never invokes the prune command.
        script = remote_script()
        # Execute only the age-limited branch, not the unchanged broad-prune elif body.
        branch = script.split('if [ "$PRUNE_OLDER_DAYS" != "0" ]; then', 1)[1].split('elif [ "$PRUNE" = "1" ]', 1)[0]
        branch = 'if [ "$PRUNE_OLDER_DAYS" != "0" ]; then' + branch + 'fi\n'
        for dry, expected_calls in (("1", 0), ("0", 1)):
            with self.subTest(dry=dry), tempfile.TemporaryDirectory() as d:
                root = pathlib.Path(d)
                log = root / "docker.log"
                shim = root / "docker"
                shim.write_text(textwrap.dedent(f'''\
                    #!/bin/bash
                    printf '%s\\n' "$*" >> "$DOCKER_LOG"
                    if [ "$1" = images ]; then
                      echo 'sha256:old|old:latest|2026-01-01|1GB'
                    elif [ "$1" = system ]; then
                      echo 'TEST_DOCKER_DF'
                    fi
                '''))
                shim.chmod(0o755)
                env = dict(os.environ, PATH=str(root) + os.pathsep + os.environ["PATH"], DOCKER_LOG=str(log))
                test_script = f'''set -euo pipefail
S=""
priv() {{ "$@"; }}
id() {{ if [ "$1" = -u ]; then echo 0; else command id "$@"; fi; }}
date() {{ if [ "$1" = -u ]; then command date -u -d '2026-12-22 00:00:00 UTC' +%Y-%m-%dT%H:%M:%SZ; else command date "$@"; fi; }}
DRY={dry}
PRUNE=0
PRUNE_OLDER_DAYS=7
{branch}
'''
                result = subprocess.run(["bash", "-c", test_script], env=env, capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
                calls = log.read_text().splitlines() if log.exists() else []
                prunes = [c for c in calls if c.startswith("image prune")]
                self.assertEqual(len(prunes), expected_calls, calls)
                if prunes:
                    self.assertEqual(prunes[0], "image prune -af --filter until=168h")


if __name__ == "__main__":
    unittest.main()
