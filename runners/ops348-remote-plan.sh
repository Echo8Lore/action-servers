#!/usr/bin/env bash
# Read-only OPS-348 planning probe. Executed through pinned SSH by the workflow.
set -u
echo "OPS-348-DRY-RUN: no files written and no services restarted"
echo "would install /usr/local/libexec/fleet-job-completed-cleanup.sh"
echo "planned hook: ACTIONS_RUNNER_HOOK_JOB_COMPLETED=/usr/local/libexec/fleet-job-completed-cleanup.sh"
echo "runner workers currently active: $(pgrep -c -x Runner.Worker 2>/dev/null || true)"
