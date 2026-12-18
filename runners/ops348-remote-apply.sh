#!/usr/bin/env bash
# OPS-348 privileged apply body, executed through pinned SSH only after the
# workflow's apply/confirmation gates. No sudoers changes or reboots.
set -euo pipefail
SCRIPT="$1"; RUNNERS_FILE="$2"
trap 'rm -f -- "$SCRIPT" /tmp/ops348-runners.tsv' EXIT

if ! sudo -n true >/dev/null 2>&1; then
  echo "OPS-348-ABORT: passwordless sudo required for the gated install"; exit 1
fi
workers=$(pgrep -c -x Runner.Worker 2>/dev/null || true); workers=${workers:-0}
if [ "$workers" != "0" ]; then
  echo "OPS-348-ABORT: $workers Runner.Worker process(es) active; no changes made"; exit 1
fi

# Validate every planned target before installing anything. A missing runner or
# service must abort the whole apply rather than leave a partial configuration.
while IFS=$'\t' read -r name unit; do
  [ -n "$name" ] || continue
  case "$name" in
    *[!A-Za-z0-9._-]*) echo "OPS-348-ABORT: unsafe runner name: $name"; exit 1 ;;
  esac
  if [ -z "$unit" ]; then
    [ "$name" = "cron-ops-ci-01" ] || { echo "OPS-348-ABORT: unexpected user-unit runner $name"; exit 1; }
    [ -f /home/cronops-ci/runner/.runner ] || { echo "OPS-348-ABORT: cron-ops runner registration missing"; exit 1; }
    grep -q '"agentName"[[:space:]]*:[[:space:]]*"cron-ops-ci-01"' /home/cronops-ci/runner/.runner || { echo "OPS-348-ABORT: cron-ops registration identity mismatch"; exit 1; }
    id cronops-ci >/dev/null 2>&1 || { echo "OPS-348-ABORT: cronops-ci user missing"; exit 1; }
    sudo -u cronops-ci env XDG_RUNTIME_DIR="/run/user/$(id -u cronops-ci)" systemctl --user is-active --quiet cron-ops-ci.service || { echo "OPS-348-ABORT: cron-ops-ci.service is not active"; exit 1; }
  else
    case "$unit" in
      actions.runner.*.service) ;;
      *) echo "OPS-348-ABORT: unexpected system unit: $unit"; exit 1 ;;
    esac
    matches=()
    while IFS= read -r candidate; do
      if sudo -n grep -q "\"agentName\"[[:space:]]*:[[:space:]]*\"$name\"" "$candidate" 2>/dev/null; then
        matches+=("$(dirname "$candidate")")
      fi
    done < <(sudo -n find /opt/runners /home/wl_admin /home/runner -maxdepth 8 -type f -name .runner -print 2>/dev/null || true)
    [ "${#matches[@]}" -eq 1 ] || { echo "OPS-348-ABORT: expected one registration for $name, found ${#matches[@]}"; exit 1; }
    owner=$(sudo -n systemctl show -p User --value "$unit")
    [ -n "$owner" ] || { echo "OPS-348-ABORT: cannot read User= for $unit"; exit 1; }
    sudo -n systemctl is-active --quiet "$unit" || { echo "OPS-348-ABORT: $unit is not active"; exit 1; }
  fi
done < "$RUNNERS_FILE"

sudo -n install -d -o root -g root -m 0755 /usr/local/libexec
sudo -n install -o root -g root -m 0755 "$SCRIPT" /usr/local/libexec/fleet-job-completed-cleanup.sh

# Use root-owned drop-ins rather than modifying runner-owned .env files. The
# hook path is therefore not writable by the job's service account.
while IFS=$'\t' read -r name unit; do
  [ -n "$name" ] || continue
  if [ -z "$unit" ]; then
    uid=$(id -u cronops-ci)
    sudo -n install -d -o cronops-ci -g cronops-ci /home/cronops-ci/.config/systemd/user/cron-ops-ci.service.d
    printf '[Service]\nEnvironment=ACTIONS_RUNNER_HOOK_JOB_COMPLETED=/usr/local/libexec/fleet-job-completed-cleanup.sh\n' > /tmp/ops348-user-hook.conf
    sudo -n install -o cronops-ci -g cronops-ci -m 0644 /tmp/ops348-user-hook.conf /home/cronops-ci/.config/systemd/user/cron-ops-ci.service.d/ops348-hook.conf
    rm -f /tmp/ops348-user-hook.conf
    sudo -u cronops-ci env XDG_RUNTIME_DIR="/run/user/$uid" systemctl --user daemon-reload
  else
    sudo -n install -d -o root -g root -m 0755 "/etc/systemd/system/$unit.d"
    printf '[Service]\nEnvironment=ACTIONS_RUNNER_HOOK_JOB_COMPLETED=/usr/local/libexec/fleet-job-completed-cleanup.sh\n' > /tmp/ops348-system-hook.conf
    sudo -n install -o root -g root -m 0644 /tmp/ops348-system-hook.conf "/etc/systemd/system/$unit.d/ops348-hook.conf"
    rm -f /tmp/ops348-system-hook.conf
  fi
done < "$RUNNERS_FILE"

sudo -n systemctl daemon-reload
while IFS=$'\t' read -r name unit; do
  [ -n "$name" ] || continue
  if [ -z "$unit" ]; then
    uid=$(id -u cronops-ci)
    sudo -u cronops-ci env XDG_RUNTIME_DIR="/run/user/$uid" systemctl --user restart cron-ops-ci.service
    state=$(sudo -u cronops-ci env XDG_RUNTIME_DIR="/run/user/$uid" systemctl --user is-active cron-ops-ci.service)
    sudo -u cronops-ci env XDG_RUNTIME_DIR="/run/user/$uid" systemctl --user cat cron-ops-ci.service | grep -q 'ACTIONS_RUNNER_HOOK_JOB_COMPLETED=/usr/local/libexec/fleet-job-completed-cleanup.sh'
  else
    sudo -n systemctl restart "$unit"
    state=$(sudo -n systemctl is-active "$unit")
    sudo -n systemctl cat "$unit" | grep -q 'ACTIONS_RUNNER_HOOK_JOB_COMPLETED=/usr/local/libexec/fleet-job-completed-cleanup.sh'
  fi
  [ "$state" = "active" ] || { echo "OPS-348-ABORT: $name unit is $state"; exit 1; }
  sudo -n test -x /usr/local/libexec/fleet-job-completed-cleanup.sh
  echo "OPS-348-OK: $name hook configured; unit active"
done < "$RUNNERS_FILE"

echo "OPS-348-INSTALL-OK: root-owned hook drop-ins installed with idle preflight"
