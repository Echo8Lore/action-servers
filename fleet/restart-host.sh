#!/usr/bin/env bash
# restart-host.sh - check, and when asked restart, ONE fleet host (OPS-384). Run by
# restart-server.yml, which only a person or EDI can dispatch. Never by a schedule: the
# "Page only" ruling (OPS-52) stands, and every restart needs Caleb's own yes that day.
#
# MODE=check    reads only, and says whether a restart is needed and safe right now.
# MODE=restart  makes the same checks, restarts the host once, and waits for it to be
#               healthy again. CONFIRM must be "<host id> <today's date in Chicago>", so
#               an old command, or a re-run of an old job, can't restart anything.
#
# A check that can't be made counts as a refusal. Inputs (env): HOST_ID, MODE, CONFIRM,
# RUN_ATTEMPT, INVENTORY (fleet/inventory.yml as JSON), SSH_HOST, SSH_USER, SSH_KEY,
# GH_TOKEN (reads runners and deploys), RUNNER_TEMP. It creates $RUNNER_TEMP/restart-sent
# just before it restarts the host; restart-server.yml alerts on a failure after that.
# The repo is public: this prints counts and states, never an address or ssh's stderr.

set -euo pipefail

: "${HOST_ID:?}" "${MODE:?}" "${INVENTORY:?}" "${RUNNER_TEMP:?}"
BOOT_WAIT="${BOOT_WAIT:-600}" UP_WAIT="${UP_WAIT:-600}" HOLD="${HOLD:-60}" POLL="${POLL:-10}"   # shorter in tests only
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SENT=""

say() {
  echo "${HOST_ID}: $1"
  if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then echo "- **${HOST_ID}:** $1" >> "$GITHUB_STEP_SUMMARY"; fi
}
fail() {
  local end="Nothing was done."
  if [ -n "$SENT" ]; then end="The restart was sent: do not send another."; fi
  echo "::error::${HOST_ID}: $1 $end"
  if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then echo "- **${HOST_ID}:** FAILED. $1 $end" >> "$GITHUB_STEP_SUMMARY"; fi
  exit 1
}

# ---- What was asked for ------------------------------------------------------------------
jq -e --arg h "$HOST_ID" 'any(.hosts[]; .id == $h)' "$INVENTORY" > /dev/null || fail "not a host in fleet/inventory.yml."
case "$MODE" in
  check) ;;
  restart)
    [ "${RUN_ATTEMPT:-}" = 1 ] || fail "this is a re-run, and a re-run is not a new approval. Start a new run."
    [ "${CONFIRM:-}" = "$HOST_ID $(TZ=America/Chicago date +%F)" ] \
      || fail "confirm must be the host and today's date in Chicago, like '$HOST_ID 2027-01-31'." ;;
  *) fail "mode must be check or restart." ;;
esac

RUNNERS=$(jq -r --arg h "$HOST_ID" '.runners[] | select(.host == $h)
  | [.name, (if .scope == "org" then "orgs/" else "repos/" end) + .target + "/actions/runners", .systemd_unit] | @tsv' "$INVENTORY")
UNITS=$(cut -f3 <<< "$RUNNERS" | tr '\n' ' ')
[[ "$UNITS" =~ ^[A-Za-z0-9@._:\ -]*$ ]] || fail "a runner's systemd_unit in the inventory is not a plain unit name."
SITE="" DEPLOYS=""
if [ "$HOST_ID" = hosting-vps ]; then
  SITE=https://weaponslore.com
  DEPLOYS=repos/Echo8Lore/Weapons_Lore/actions/workflows/deploy-production.yml/runs
fi
[ -n "$RUNNERS$SITE" ] || fail "has neither runners nor a site, so there is nothing to check it by."
if [ -z "${SSH_HOST:-}" ] || [ -z "${SSH_USER:-}" ] || [ -z "${SSH_KEY:-}" ]; then fail "SSH secrets not configured."; fi
[ -n "${GH_TOKEN:-}" ] || fail "no token to read runners and deploys with."

# ---- How it looks ------------------------------------------------------------------------
# shellcheck source=fleet/pinned-ssh.sh
source "${HERE}/pinned-ssh.sh"
trap 'rm -f "$RUNNER_TEMP/key"' EXIT
(umask 077; printf '%s\n' "$SSH_KEY" > "$RUNNER_TEMP/key")
pinned_ssh_opts "$HOST_ID" "$RUNNER_TEMP/key" || fail "no pinned host key."
# The keepalives end a connection that the restart leaves hanging. Commands run in the
# user's login shell there, which may be dash: plain sh only.
remote() {
  ssh "${PINNED_SSH_OPTS[@]}" -n -o ServerAliveInterval=10 -o ServerAliveCountMax=3 \
    "${SSH_USER}@${SSH_HOST}" "$1" 2> "$RUNNER_TEMP/ssh.err"
}
BOOT_ID='cat /proc/sys/kernel/random/boot_id'
FLAG='if [ -f /var/run/reboot-required ]; then echo yes; else echo no; fi'
MAY='if [ "$(id -u)" -eq 0 ] || sudo -n -l reboot >/dev/null 2>&1; then echo yes; else echo no; fi'
CONTAINERS='docker ps --filter status=running --format "{{.Names}}"'
POLICIES='docker inspect -f "{{.HostConfig.RestartPolicy.Name}}" $(docker ps -q)'
# A job, deploy, image build or package update. The first pgrep proves that pgrep works and
# can see root's processes; the -f patterns are anchored so they can't match their own shell.
# unattended-upgrade runs dpkg in many short steps, so between two of them only it shows.
BUSY='pgrep -u root -x systemd >/dev/null || exit 1; if pgrep -x "Runner.Worker|rsync|dpkg|apt|apt-get" >/dev/null || pgrep -f "^(sudo )?([^ ]*/)?docker(-compose)? .*(build|up)( |\$)|^[^ ]*python3 [^ ]*/unattended-upgrade( |\$)" >/dev/null; then echo yes; else echo no; fi'

# runners_are <idle|online>: every inventory runner of this host is online (and not busy).
# 0 yes, 1 no (the reason in WHY), 2 GitHub did not answer.
runners_are() {
  local name api state rows
  WHY=""
  while IFS=$'\t' read -r name api _; do
    rows=$(gh api --paginate "$api" 2> /dev/null) || return 2
    state=$(jq -rs --arg n "$name" '[.[].runners[] | select(.name == $n)] | if length == 1 then "\(.[0].status) \(.[0].busy)" else "missing" end' <<< "$rows") || return 2
    case "$1:$state" in
      idle:"online false"|online:"online "*) ;;
      idle:"online true") WHY="runner $name is running a job"; return 1 ;;
      *) WHY="runner $name is not online"; return 1 ;;
    esac
  done <<< "$RUNNERS"
}
# 0 no deploy is running or waiting, 1 one is, 2 GitHub did not answer. In the order a run
# moves through them, so one that moves on between two calls is still seen.
no_deploy() {
  local status n
  for status in requested waiting pending queued in_progress; do
    n=$(gh api "$DEPLOYS?status=$status&per_page=1" --jq .total_count 2> /dev/null) || return 2
    [[ "$n" =~ ^[0-9]+$ ]] || return 2
    [ "$n" -eq 0 ] || return 1
  done
}
site_ok() {
  local health
  [ "$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 "$SITE")" = 200 ] || return 1
  health=$(curl -sf --max-time 15 "$SITE/api/health") || return 1
  [[ "$health" == *'"status":"ok"'* && "$health" != *'"db_ready":false'* ]]
}

# ---- 1. Is a restart needed, and may this user do it? --------------------------------------
# The first connection, so this is where a wrong host key stops everything.
rc=0
pending=$(remote "$FLAG") || rc=$?
pinned_ssh_check "$HOST_ID" "$rc" "$RUNNER_TEMP/ssh.err" || fail "could not connect (exit $rc)."
if [ "$pending" = no ]; then say "no restart needed. Nothing was done."; exit 0; fi
[ "$pending" = yes ] || fail "could not read the restart flag."
may=$(remote "$MAY") || fail "could not check the right to restart."
[ "$may" = yes ] || fail "this user may not restart the host."

# ---- 2. Is it healthy, and idle? -----------------------------------------------------------
before=""
if [ -n "$SITE" ]; then
  before=$(remote "$CONTAINERS" | LC_ALL=C sort) || fail "could not list the containers."
  [ -n "$before" ] || fail "no containers are running, so something is already wrong."
  policies=$(remote "$POLICIES") || fail "could not read the containers' restart settings."
  if grep -qvxE 'always|unless-stopped' <<< "$policies"; then fail "a running container would not start again by itself."; fi
  site_ok || fail "$SITE is not healthy before the restart."
fi
old_boot=$(remote "$BOOT_ID") || fail "could not read the boot id."
[ -n "$old_boot" ] || fail "could not read the boot id."
busy=$(remote "$BUSY") || fail "could not check whether it is busy."
[ "$busy" = no ] || fail "a job, deploy or package update is running. Try again when it has finished."
# Last, because jobs and deploys start from GitHub at any time.
if [ -n "$RUNNERS" ]; then
  rc=0; runners_are idle || rc=$?
  [ "$rc" -ne 2 ] || fail "could not read its runners from GitHub."
  [ "$rc" -eq 0 ] || fail "$WHY."
fi
if [ -n "$DEPLOYS" ]; then
  rc=0; no_deploy || rc=$?
  [ "$rc" -ne 2 ] || fail "could not read the deploys from GitHub."
  [ "$rc" -eq 0 ] || fail "a deploy is running or waiting. Try again when it has finished."
fi

if [ "$MODE" = check ]; then
  say "needs a restart, and it is healthy and idle, so it is safe to restart now. This was only a check: nothing was done."
  exit 0
fi

# ---- 3. Restart ----------------------------------------------------------------------------
# The busy check runs again in the same command. ssh often exits 255 because the server
# drops the connection, so the new boot id decides whether it happened, not the exit code.
touch "$RUNNER_TEMP/restart-sent"; SENT=1
rc=0
remote 'b=$('"$BUSY"') && [ "$b" = no ] || exit 75; if [ "$(id -u)" -eq 0 ]; then reboot; else sudo -n reboot; fi' > /dev/null || rc=$?
if [ "$rc" -eq 75 ]; then
  rm -f "$RUNNER_TEMP/restart-sent"; SENT=""
  fail "a job, deploy or package update started just now. Try again when it has finished."
fi
say "restart sent (exit $rc)."

end=$((SECONDS + BOOT_WAIT)); new_boot=""
while [ "$SECONDS" -lt "$end" ]; do
  sleep "$POLL"
  new_boot=$(remote "$BOOT_ID") || new_boot=""
  if [ -n "$new_boot" ] && [ "$new_boot" != "$old_boot" ]; then break; fi
done
[ -n "$new_boot" ] || fail "did not come back over SSH within $((BOOT_WAIT / 60)) minutes."
[ "$new_boot" != "$old_boot" ] || fail "is reachable but never restarted."
say "back up after a restart."

# ---- 4. Is everything back? ----------------------------------------------------------------
# Healthy twice, HOLD seconds apart: GitHub can still show a runner as online from before
# the restart, and a container can start and then crash.
healthy() {
  local after up
  if [ -n "$SITE" ]; then
    WHY="containers missing"
    after=$(remote "$CONTAINERS" | LC_ALL=C sort) || return 1
    [ -z "$(LC_ALL=C comm -23 <(printf '%s\n' "$before") <(printf '%s\n' "$after"))" ] || return 1
    WHY="$SITE not healthy"
    site_ok || return 1
  fi
  if [ -n "$RUNNERS" ]; then
    WHY="a runner service is not running"
    # is-active succeeds when any unit is active, so count them instead.
    up=$(remote "systemctl is-active $UNITS" | grep -cx active) || return 1
    [ "$up" -eq "$(wc -l <<< "$RUNNERS")" ] || return 1
    runners_are online || { WHY="${WHY:-could not read its runners from GitHub}"; return 1; }
  fi
}
end=$((SECONDS + UP_WAIT)); good=""
while :; do
  if healthy; then
    if [ -n "$good" ]; then break; fi
    good=1; sleep "$HOLD"
  else
    good=""
    [ "$SECONDS" -lt "$end" ] || fail "restarted, but not healthy after $((UP_WAIT / 60)) minutes: $WHY."
    sleep "$POLL"
  fi
done
flag=$(remote "$FLAG") || flag=unknown
say "healthy again: $(if [ -n "$SITE" ]; then echo "$(wc -l <<< "$before") containers running, $SITE up"; else echo "$(wc -l <<< "$RUNNERS") runners online"; fi). Restart still needed: $flag."
