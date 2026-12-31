# action-servers

General-purpose, self-hosted **CI/build runners** and **deploy/ops automation** for all
my projects — the personal account and the `Echo8Lore` org — running on a shared VPS
fleet.

This repo is intentionally **public** so its reusable workflows can be referenced from
repos under *either* owner (GitHub forbids cross-owner references to private reusable
workflows). It contains **no secrets** — every credential is injected at run time via
GitHub repo/org secrets or a local, gitignored config file.

> Extracted and generalized from the `Weapons_Lore` DevOps layer. The n8n / agent
> automation stack stays in that project; this repo is runners + deploy/ops only.

## What's here

| Path | Purpose |
|---|---|
| `runners/bootstrap-host.sh` | One-time per-VPS setup: Node 20, Docker (+ Buildx, Compose), gh, Playwright/Chromium, base tools, every `runners/packages.d/*.txt` list, and a needrestart drop-in so upgrades never restart runner units (OPS-49) |
| `runners/packages.d/<project>.txt` | A project's extra system packages (e.g. wh40k's `libzbar0t64`), applied to every CI host so they stay identical; fleet-inventory reports package parity |
| `runners/register-runner.sh` | Register one self-hosted runner (repo- or org-scoped); supports many runners per host |
| `fleet/inventory.example.yml` | Template for the runner inventory the monitor reads |
| `deploy/deploy.sh` | Config-driven local/fallback deploy to a VPS |
| `deploy/config.example.json` | Per-project deploy config schema |
| `.github/workflows/deploy.yml` | **Reusable** deploy workflow — projects `uses:` this |
| `deploy/host-key.sh` | Host-key pinning for both deploy paths: the caller's `VPS_HOST_KEY`, verified with `StrictHostKeyChecking=yes` (warns when unset) |
| `.github/workflows/runner-health.yml` | Fleet health monitor — liveness, disk, stale jobs, auto-restart, and a check that the dispatch timers are firing. Critical alerts deduplicate by condition (`ops/alert_dedupe.py`); routine reboot-pending and scheduler NOTICE findings use the daily digest in `ops/routine_digest.py`. Every 30 min once the CI boxes' dispatch timers are installed; its cron is only a ~6/day backstop |
| `.github/workflows/runner-restart.yml` | Parameterized runner restart (dispatch + `workflow_call`) |
| `.github/workflows/queue-watchdog.yml`, `ops/queue_watchdog.py` | Alerts on jobs stuck in the queue across the fleet's repos (30 min if no runner can take the job, 2 h if runners are just busy; again at 6 h) and says which. Scans every 10 min once the dispatch timers are installed (~every 4-5 h on its throttled cron alone) |
| `ops/fleet-dispatch.sh`, `ops/systemd/`, `ops/install-fleet-dispatch.sh` | The dispatch timers (OPS-23): a systemd timer on each CI box dispatches runner-health and queue-watchdog through the REST API, staggered so both boxes together give every 30 / 10 min and one alone half that. `ops/dispatch_liveness.py` alerts when they stop |
| `ops/notify-telegram.sh` | Sends one plain-text alert via the Telegram Bot API (`sendMessage` only; token never logged). Used by the health monitor, restart and queue-watchdog workflows, and by the reusable deploy workflow for deploy notifications |
| `.github/workflows/fleet-inventory.yml` | Daily read-only poll of every inventory host (OS, uptime, disk, memory, runner units, nginx/docker presence); maps `domains[]` to hosts by DNS and reports runner drift vs the inventory. No IPs in the public report |
| `fleet/collect-facts.sh`, `fleet/collect-host.sh`, `fleet/fleet_facts.py` | The collector it runs over SSH, the per-host driver, and the parser/report builder |
| `fleet/known_hosts`, `fleet/pinned-ssh.sh` | Pinned SSH host keys (keyed by inventory host id, no addresses) and the ssh options every fleet workflow uses to verify them |
| `docs/ONBOARDING.md` | How to add a project (runner + deploy + secrets) |
| `docs/RUNBOOK.md` | Operate the fleet: restart, scale, disk, token rotation |

## Runner topology

GitHub has no user-account runner level — a runner binds to a **repo** or an **org**.

- **Org repos** (`Echo8Lore/*`) → one or two **org-level** runners, shared by every org
  repo automatically.
- **Personal repos** → one **repo-level** runner each.

Both kinds run as separate `systemd` services on the same VPS (multi-runner-per-host).
Every registration is recorded in `fleet/inventory.yml` (committed — no secrets, no IPs),
which drives the health monitor.

## Quick start

```bash
# 1. One-time, per VPS (as root):
sudo bash runners/bootstrap-host.sh

# 2. Register a runner (mint the token first — see docs/ONBOARDING.md):
sudo bash runners/register-runner.sh \
  --scope org --target Echo8Lore --name org-runner-01 \
  --labels self-hosted,Linux,X64 --token <REGISTRATION_TOKEN>

# 3. Record it in fleet/inventory.yml and commit.
```

See **[docs/ONBOARDING.md](docs/ONBOARDING.md)** to wire a project's CI and deploy, and
**[docs/RUNBOOK.md](docs/RUNBOOK.md)** for day-2 operations.
