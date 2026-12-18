#!/usr/bin/env bash
# OPS-348: best-effort cleanup after each self-hosted-runner job.
#
# Remove only entries directly below /tmp that are owned by the runner service
# account and untouched for at least 24 hours. Root-owned entries and symlinks
# are left alone. If another runner worker is active, global /tmp cleanup is
# unsafe and is skipped. Docker's own age filter independently removes build
# cache unused for 24 hours. All cleanup is best-effort and never fails the job.

set -u

AGE_MINUTES=${FLEET_JOB_CLEANUP_AGE_MINUTES:-1440}
case "$AGE_MINUTES" in
  ''|*[!0-9]*) echo "OPS-348: invalid cleanup age: $AGE_MINUTES" >&2; exit 0 ;;
esac
if [ "$AGE_MINUTES" -lt 1440 ] || [ $((AGE_MINUTES % 60)) -ne 0 ]; then
  echo "OPS-348: cleanup age must be a whole number of hours, at least 24h; refusing" >&2
  exit 0
fi
AGE_HOURS=$((AGE_MINUTES / 60))
DRY_RUN=${FLEET_JOB_CLEANUP_DRY_RUN:-0}
SERVICE_USER=$(id -un)

if ! command -v pgrep >/dev/null 2>&1; then
  echo "OPS-348: pgrep unavailable; global /tmp cleanup skipped" >&2
else
  workers=$(pgrep -c -x Runner.Worker 2>/dev/null || true)
  case "$workers" in
    ''|*[!0-9]*) workers=0 ;;
  esac
  if [ "$workers" -ne 1 ]; then
    echo "OPS-348: global /tmp cleanup skipped (expected one worker, found ${workers:-0})"
  else
    while IFS= read -r -d '' path; do
      case "$path" in
        /tmp/*) ;;
        *) echo "OPS-348: refusing unsafe scratch path: $path" >&2; continue ;;
      esac
      if [ "$DRY_RUN" = "1" ]; then
        echo "OPS-348: would remove old runner scratch: $path"
      elif rm -rf --one-file-system -- "$path" 2>/dev/null; then
        echo "OPS-348: removed old runner scratch: $path"
      else
        echo "OPS-348: could not remove old runner scratch; leaving it: $path" >&2
      fi
    done < <(find /tmp -maxdepth 1 -mindepth 1 -user "$SERVICE_USER" \
      ! -type l ! -name '.*' ! -name 'systemd-private-*' -mmin "+$AGE_MINUTES" -print0 2>/dev/null || true)
  fi
fi

# This is independent of the /tmp worker check: Docker's filter only selects
# cache entries unused for the requested interval.
if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  if [ "$DRY_RUN" = "1" ]; then
    echo "OPS-348: would prune Docker build cache unused for ${AGE_HOURS}h or more"
  elif docker builder prune --all --force --filter "until=${AGE_HOURS}h" >/dev/null 2>&1; then
    echo "OPS-348: pruned Docker build cache unused for ${AGE_HOURS}h or more"
  else
    echo "OPS-348: Docker cache prune unavailable; leaving cache intact" >&2
  fi
else
  echo "OPS-348: Docker unavailable; no cache deleted"
fi

exit 0
