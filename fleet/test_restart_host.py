#!/usr/bin/env python3
"""fleet/restart-host.sh against a stand-in server, and restart-server.yml's limits (OPS-384).

Each test runs the real script with ssh, gh, curl, date and sleep replaced. The fake ssh
runs the real remote command with sh (dash on the CI runner) beside fake docker, sudo,
systemctl, pgrep and reboot, so quoting and shell syntax are tested too. No network, no
secrets. Run: python3 -m unittest discover -s fleet -v
"""

import json
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
WORKFLOWS = ROOT / ".github" / "workflows"
TODAY = "2027-01-01"
SECRETS = {"SSH_HOST": "secret-host.example", "SSH_USER": "secret-user", "SSH_KEY": "secret-key",
           "GH_TOKEN": "secret-token"}
INVENTORY = {
    "hosts": [{"id": "ovh-staging"}, {"id": "ovh-devops-001"}, {"id": "hosting-vps"}],
    "runners": [
        {"name": "r-org", "host": "ovh-devops-001", "scope": "org", "target": "O",
         "systemd_unit": "actions.runner.O.r-org.service"},
        {"name": "r-repo", "host": "ovh-devops-001", "scope": "repo", "target": "O/R",
         "systemd_unit": "actions.runner.O-R.r-repo.service"},
        {"name": "other", "host": "ovh-staging", "scope": "repo", "target": "O/R",
         "systemd_unit": "actions.runner.O-R.other.service"},
    ],
}

# $ST holds the fake server's state: a file that exists is a condition that is true.
LOCAL = {
    "ssh": r'''#!/bin/bash
cmd="${@: -1}"; echo "$cmd" >> "$ST/calls"
if [ -e "$ST/slow" ] && [ -e "$ST/reboots" ]; then   # still up, with the old boot id, for two polls
  n=$(cat "$ST/slow"); if [ "$n" -gt 0 ]; then echo $((n - 1)) > "$ST/slow"; echo old; exit 0; fi
fi
if [ -e "$ST/keybad" ]; then echo "Host key verification failed. 203.0.113.9" >&2; exit 255; fi
if [ -e "$ST/sshdown" ]; then echo "connect to 203.0.113.9: refused" >&2; exit 255; fi
if [ -e "$ST/down" ]; then
  n=$(cat "$ST/down"); if [ "$n" -gt 0 ]; then echo $((n - 1)) > "$ST/down"; exit 255; fi
fi
cmd=${cmd//\/var\/run\/reboot-required/$ST\/flag}
cmd=${cmd//\/proc\/sys\/kernel\/random\/boot_id/$ST\/boot}
PATH="$REMOTE:$PATH" exec sh -c "$cmd"
''',
    "gh": r'''#!/bin/bash
{ [ -e "$ST/ghdown" ] || { [ -e "$ST/ghdown-after" ] && grep -q new "$ST/boot"; }; } && { echo "HTTP 502" >&2; exit 1; }
if [ "$2" = --paginate ]; then
  after=$(grep -c new "$ST/boot")
  s() { if [ -e "$ST/offline" ] || { [ -e "$ST/offline-after" ] && [ "$after" = 1 ]; }; then echo offline; else echo online; fi; }
  b() { if [ -e "$ST/runnerbusy" ]; then echo true; else echo false; fi; }
  case "$3" in
    orgs/O/actions/runners) echo '{"runners":[{"name":"x","status":"offline","busy":false}]}'
      echo '{"runners":[{"name":"r-org","status":"'$(s)'","busy":false}]}' ;;
    repos/O/R/actions/runners) echo '{"runners":[{"name":"r-repo","status":"online","busy":'$(b)'},{"name":"other","status":"offline","busy":true}]}' ;;
    *) exit 1 ;;
  esac
else
  case "$2" in
    *deploy-production.yml/runs\?status=*)
      # deploy holds the run's status; "moving" starts a queued run once anything was asked.
      s=${2#*status=}; s=${s%%&*}
      if [ "$s" = "$(cat "$ST/deploy" 2>/dev/null)" ]; then echo 1; else echo 0; fi
      if [ -e "$ST/moving" ]; then echo in_progress > "$ST/deploy"; fi ;;
    *) exit 1 ;;
  esac
fi
''',
    "curl": r'''#!/bin/bash
bad=""; [ -e "$ST/sitedown" ] && bad=1; [ -e "$ST/sitedown-after" ] && grep -q new "$ST/boot" && bad=1
case "$*" in
  *http_code*) if [ -n "$bad" ]; then printf 502; else printf 200; fi ;;
  *) [ -n "$bad" ] && exit 22; if [ -e "$ST/dbdown" ]; then printf '{"status":"ok","db_ready":false}'; else printf '{"status":"ok"}'; fi ;;
esac
''',
    "date": '#!/bin/sh\n[ "$TZ" = America/Chicago ] && { echo %s; exit; }\nexec /bin/date "$@"\n' % TODAY,
    "sleep": "#!/bin/sh\nexec /bin/sleep 0.02\n",
}
REMOTE = {
    "docker": r'''#!/bin/sh
[ -e "$ST/nodocker" ] && exit 1
case "$1 $2" in
  "ps --filter") cat "$ST/names"
    # crash: the second look after the restart finds a container gone.
    if [ -e "$ST/crash" ] && grep -q new "$ST/boot"; then echo app > "$ST/names"; fi ;;
  "ps -q") sed 's/.*/id/' "$ST/names" ;;
  "inspect -f") cat "$ST/policies" ;;
esac
''',
    "id": "#!/bin/sh\necho 1000\n",
    "sudo": '#!/bin/sh\nif [ "$2" = -l ]; then [ ! -e "$ST/nosudo" ]; exit; fi\nshift; exec "$@"\n',
    "systemctl": r'''#!/bin/sh
shift; for u in "$@"; do
  case "$u" in *r-repo*) if [ -e "$ST/unitdead" ]; then echo failed; continue; fi ;; esac
  echo active
done
''',
    "pgrep": r'''#!/bin/sh
[ -e "$ST/nopgrep" ] && exit 2
[ "$1" = -u ] && exit 0
# $ST/procs holds "name<TAB>command line": the script's own patterns decide what matches.
case "$1" in
  -x) cut -f1 "$ST/procs" | grep -qxE "$2" && exit 0 ;;
  -f) cut -f2 "$ST/procs" | grep -qE "$2" && exit 0 ;;
esac
if [ -e "$ST/busy-late" ]; then
  if [ -e "$ST/asked" ]; then exit 0; fi
  [ "$1" = -f ] && touch "$ST/asked"
fi
exit 1
''',
    "reboot": r'''#!/bin/sh
echo reboot >> "$ST/reboots"
[ -e "$ST/refused" ] && exit 1
[ -e "$ST/ignored" ] && exit 0
echo new > "$ST/boot"; [ -e "$ST/keepflag" ] || rm -f "$ST/flag"
if [ -e "$ST/gone" ]; then echo 999999 > "$ST/down"; else echo 3 > "$ST/down"; fi
[ -e "$ST/lose" ] && echo app > "$ST/names"
exit "$(cat "$ST/rc" 2>/dev/null || echo 255)"
''',
}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        for name, files in (("bin", LOCAL), ("remote", REMOTE)):
            (self.tmp / name).mkdir()
            for f, text in files.items():
                (self.tmp / name / f).write_text(text)
                (self.tmp / name / f).chmod(0o755)
        self.st = self.tmp / "st"
        self.st.mkdir()
        (self.st / "boot").write_text("old\n")
        (self.st / "flag").touch()
        (self.st / "procs").write_text("systemd\t/sbin/init\n")
        (self.st / "names").write_text("nginx\napp\n")
        (self.st / "policies").write_text("always\nunless-stopped\n")
        (self.tmp / "inventory.json").write_text(json.dumps(INVENTORY))

    def run_it(self, host, *state, mode="restart", confirm=None, attempt="1", **env):
        for s in state:
            (self.st / s).touch()
        e = {"PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}", "HOME": str(self.tmp),
             "ST": str(self.st), "REMOTE": str(self.tmp / "remote"),
             "RUNNER_TEMP": str(self.tmp), "INVENTORY": str(self.tmp / "inventory.json"),
             "GITHUB_STEP_SUMMARY": str(self.tmp / "summary"),
             "HOST_ID": host, "MODE": mode, "RUN_ATTEMPT": attempt,
             "CONFIRM": f"{host} {TODAY}" if confirm is None else confirm,
             "BOOT_WAIT": "2", "UP_WAIT": "1", **SECRETS, **env}
        p = subprocess.run(["bash", str(HERE / "restart-host.sh")], env=e, text=True,
                           capture_output=True, timeout=60)
        self.out = p.stdout + p.stderr
        self.reboots = len((self.st / "reboots").read_text().split()) if (self.st / "reboots").exists() else 0
        self.sent = (self.tmp / "restart-sent").exists()
        summary = (self.tmp / "summary").read_text() if (self.tmp / "summary").exists() else ""
        for v in [*SECRETS.values(), "203.0.113.9"]:
            self.assertNotIn(v, self.out + summary)
        self.assertFalse((self.tmp / "key").exists(), "the key file was left behind")
        return p.returncode

    def refused(self, host, *state, why, **kw):
        self.assertNotEqual(self.run_it(host, *state, **kw), 0, self.out)
        self.assertIn(why, self.out)
        self.assertIn("Nothing was done.", self.out)
        self.assertEqual((self.reboots, self.sent), (0, False), self.out)

    def failed_after(self, host, *state, why, reboots=1, **kw):
        self.assertNotEqual(self.run_it(host, *state, **kw), 0, self.out)
        self.assertIn(why, self.out)
        self.assertIn("do not send another", self.out)
        self.assertEqual((self.reboots, self.sent), (reboots, True), self.out)


class Restart(Base):
    def test_build_server(self):
        self.assertEqual(self.run_it("ovh-devops-001"), 0, self.out)
        self.assertIn("healthy again: 2 runners online. Restart still needed: no.", self.out)
        self.assertEqual(self.reboots, 1)

    def test_live_site(self):
        self.assertEqual(self.run_it("hosting-vps"), 0, self.out)
        self.assertIn("healthy again: 2 containers running, https://weaponslore.com up", self.out)
        self.assertEqual(self.reboots, 1)

    def test_exit_code_does_not_decide(self):
        for rc in ("0", "143"):
            with self.subTest(rc=rc):
                self.setUp()
                (self.st / "rc").write_text(rc)
                self.assertEqual(self.run_it("hosting-vps"), 0, self.out)

    def test_flag_still_set_afterwards_is_reported(self):
        self.assertEqual(self.run_it("hosting-vps", "keepflag"), 0, self.out)
        self.assertIn("Restart still needed: yes.", self.out)

    def test_slow_shutdown_is_not_a_failure(self):
        (self.st / "slow").write_text("2")
        self.assertEqual(self.run_it("hosting-vps"), 0, self.out)
        self.assertEqual(self.reboots, 1)

    def test_crash_after_looking_healthy(self):
        self.failed_after("hosting-vps", "crash", why="containers missing")

    def test_never_comes_back(self):
        self.failed_after("hosting-vps", "gone", why="did not come back over SSH")

    def test_never_restarted(self):
        self.failed_after("hosting-vps", "ignored", why="never restarted")
        self.setUp()
        self.failed_after("ovh-devops-001", "refused", why="never restarted")

    def test_site_host_not_healthy_afterwards(self):
        self.failed_after("hosting-vps", "lose", why="containers missing")
        self.setUp()
        self.failed_after("hosting-vps", "sitedown-after", why="not healthy")

    def test_build_server_not_healthy_afterwards(self):
        self.failed_after("ovh-devops-001", "unitdead", why="a runner service is not running")
        self.setUp()
        self.failed_after("ovh-devops-001", "offline-after", why="runner r-org is not online")
        self.setUp()
        self.failed_after("ovh-devops-001", "ghdown-after", why="could not read its runners from GitHub")


class Refuse(Base):
    def test_no_restart_needed(self):
        for host in ("ovh-devops-001", "hosting-vps"):
            with self.subTest(host=host):
                self.setUp()
                (self.st / "flag").unlink()
                self.assertEqual(self.run_it(host), 0, self.out)
                self.assertIn("no restart needed. Nothing was done.", self.out)
                self.assertEqual((self.reboots, self.sent), (0, False))

    def test_confirm(self):
        for bad in ("", "hosting-vps", TODAY, "ovh-staging " + TODAY, "hosting-vps 2026-12-31",
                    f"hosting-vps {TODAY} ", f"x hosting-vps {TODAY}"):
            with self.subTest(confirm=bad):
                self.setUp()
                self.refused("hosting-vps", confirm=bad, why="confirm must be")
                self.assertFalse((self.st / "calls").exists(), "it connected")

    def test_rerun(self):
        self.refused("hosting-vps", attempt="2", why="a re-run is not a new approval")
        self.assertFalse((self.st / "calls").exists(), "it connected")

    def test_bad_arguments(self):
        self.refused("nope", why="not a host")
        self.refused("hosting-vps", mode="reboot", why="mode must be")
        self.refused("hosting-vps", SSH_KEY="", why="SSH secrets")
        self.refused("hosting-vps", GH_TOKEN="", why="no token")

    def test_both_kinds_of_host(self):
        for host in ("ovh-devops-001", "hosting-vps"):
            for state, why in (("keybad", "HOST KEY VERIFICATION FAILED"), ("sshdown", "could not connect"),
                               ("nosudo", "may not restart"),
                               ("busy-late", "started just now"), ("nopgrep", "could not check whether it is busy"),
                               ("ghdown", "from GitHub")):
                with self.subTest(host=host, state=state):
                    self.setUp()
                    self.refused(host, state, why=why)

    def test_build_server(self):
        for state, why in (("runnerbusy", "runner r-repo is running a job"), ("offline", "runner r-org is not online")):
            with self.subTest(state=state):
                self.setUp()
                self.refused("ovh-devops-001", state, why=why)

    def test_live_site(self):
        for state, why in (("sitedown", "not healthy before"), ("dbdown", "not healthy before"),
                           ("nodocker", "could not list the containers")):
            with self.subTest(state=state):
                self.setUp()
                self.refused("hosting-vps", state, why=why)

    def test_deploy(self):
        for status in ("requested", "waiting", "pending", "queued", "in_progress"):
            with self.subTest(status=status):
                self.setUp()
                (self.st / "deploy").write_text(status)
                self.refused("hosting-vps", why="a deploy is running or waiting")
        self.setUp()
        (self.st / "deploy").write_text("queued")
        self.refused("hosting-vps", "moving", why="a deploy is running or waiting")

    def test_what_counts_as_busy(self):
        busy = ["Runner.Worker\t/r/bin/Runner.Worker spawnclient 1 2", "rsync\trsync --server", "dpkg\t/usr/bin/dpkg",
                "apt\tapt upgrade", "apt-get\tapt-get install x", "sudo\tsudo docker compose build app",
                "docker\tdocker compose up -d", "docker\t/usr/bin/docker build .",
                "docker-compose\t/usr/libexec/docker/cli-plugins/docker-compose compose up -d",
                "unattended-upgr\t/usr/bin/python3 /usr/bin/unattended-upgrade"]
        for proc in busy:
            with self.subTest(busy=proc):
                self.setUp()
                (self.st / "procs").write_text(proc + "\n")
                self.refused("hosting-vps", why="is running")
        self.setUp()
        (self.st / "procs").write_text(
            "Runner.Listener\t/r/bin/Runner.Listener run\ndockerd\t/usr/bin/dockerd -H fd://\ndocker\tdocker logs -f app\n"
            "unattended-upgr\t/usr/bin/python3 /usr/share/unattended-upgrades/unattended-upgrade-shutdown --wait-for-signal\n"
            "sh\tsh -c pgrep docker compose up -d\n")
        self.assertEqual(self.run_it("hosting-vps", mode="check"), 0, self.out)
        self.assertIn("safe to restart now", self.out)

    def test_containers(self):
        (self.st / "names").write_text("")
        self.refused("hosting-vps", why="no containers are running")
        self.setUp()
        (self.st / "policies").write_text("always\nno\n")
        self.refused("hosting-vps", why="would not start again by itself")


class Check(Base):
    def test_check_never_restarts(self):
        for host in ("ovh-devops-001", "hosting-vps"):
            with self.subTest(host=host):
                self.setUp()
                self.assertEqual(self.run_it(host, mode="check", confirm=""), 0, self.out)
                self.assertIn("safe to restart now", self.out)
                self.assertEqual((self.reboots, self.sent), (0, False))
                for call in (self.st / "calls").read_text().splitlines():
                    self.assertNotRegex(call, r"(then|-n) reboot")

    def test_check_refuses_like_restart(self):
        (self.st / "procs").write_text("dpkg\t/usr/bin/dpkg --unpack x.deb\n")
        self.refused("hosting-vps", mode="check", confirm="", why="is running")


class Workflow(unittest.TestCase):
    TEXT = (WORKFLOWS / "restart-server.yml").read_text()

    def test_manual_only(self):
        on = re.search(r"^on:\n((?:  .*\n|\n)+)", self.TEXT, re.M).group(1)
        self.assertEqual(re.findall(r"^  (\w+):", on, re.M), ["workflow_dispatch"])
        self.assertIn("if: github.ref == 'refs/heads/main'", self.TEXT)
        self.assertRegex(self.TEXT, r"default: check\n")

    def test_nothing_else_starts_it(self):
        for p in [*WORKFLOWS.glob("*.yml"), *(ROOT / "ops").rglob("*")]:
            if p.is_file() and p.suffix != ".pyc" and p.name != "restart-server.yml":
                self.assertNotRegex(p.read_text(), r"restart-server\.yml|restart-host\.sh", p.name)

    def test_hosts_match_the_inventory(self):
        hosts = (HERE / "inventory.yml").read_text().split("\nhosts:")[1].split("\nwatch_repos:")[0]
        options = re.search(r"options: \[(ovh[^\]]*)\]", self.TEXT).group(1).split(", ")
        self.assertEqual(options, re.findall(r"^  - id: (\S+)", hosts, re.M))


if __name__ == "__main__":
    unittest.main()
