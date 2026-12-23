#!/usr/bin/env python3
"""Find in-progress Actions runs whose active work has lasted too long.

The run's original start time is not enough: a long-running run can restart one
of its jobs. Age the active jobs instead, falling back to the run start for a
queued job or when the run has no active job yet.

Usage: stale_jobs.py scan --repos-file REPOS.txt --message MSG.txt --keys KEYS.txt
                         --incomplete FILE [--threshold-min 60]

Env: GH_TOKEN. API failures are reported in --incomplete and never masquerade as
an empty, healthy result. Stdlib only; tests inject the API function.
"""

import argparse
import datetime as dt
import json
import os
import pathlib
import sys
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.github.com"
PER_PAGE = 100
DEFAULT_THRESHOLD_MIN = 60


class ApiError(Exception):
    pass


def github_api(token):
    def api(path):
        request = urllib.request.Request(
            f"{API}/{path.lstrip('/')}",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "action-servers-stale-jobs",
            },
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    return api


def call(api, path):
    try:
        return api(path)
    except urllib.error.HTTPError as error:
        raise ApiError(f"HTTP {error.code}") from None
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise ApiError(type(error).__name__) from None


def parse_ts(value):
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def now_utc():
    return dt.datetime.now(dt.timezone.utc)


def list_runs(api, repo):
    runs = []
    page = 1
    while True:
        query = urllib.parse.urlencode({
            "status": "in_progress", "per_page": PER_PAGE, "page": page,
        })
        data = call(api, f"repos/{repo}/actions/runs?{query}")
        batch = data.get("workflow_runs") or []
        runs.extend(batch)
        if len(batch) < PER_PAGE:
            return runs
        page += 1


def run_jobs(api, repo, run_id):
    jobs = []
    page = 1
    while True:
        query = urllib.parse.urlencode({"per_page": PER_PAGE, "page": page})
        data = call(api, f"repos/{repo}/actions/runs/{run_id}/jobs?{query}")
        batch = data.get("jobs") or []
        jobs.extend(batch)
        if len(batch) < PER_PAGE:
            return jobs
        page += 1


def run_start(run):
    value = run.get("run_started_at") or run.get("created_at")
    if not value:
        raise ValueError("run has no start timestamp")
    return parse_ts(value), value


def active_age(run, jobs):
    """Return (timestamp, display timestamp, kind) for the oldest active job.

    A queued job has no started_at; its run start is the useful lower bound for
    queue age. An in-progress job uses its own started_at, which is essential
    when a long run has restarted a suite. Unknown active-job states are an
    incomplete check rather than a reason to invent an age.
    """
    candidates = []
    for job in jobs:
        status = job.get("status")
        if status == "completed":
            continue
        if status == "in_progress":
            value = job.get("started_at")
            if not value:
                raise ValueError(f"active job {job.get('id')} has no started_at")
            candidates.append((parse_ts(value), value, "active job started"))
        elif status == "queued":
            stamp, value = run_start(run)
            candidates.append((stamp, value, "queued since run start"))
        else:
            raise ValueError(f"job {job.get('id')} has unknown status {status!r}")
    if not candidates:
        stamp, value = run_start(run)
        return stamp, value, "run started"
    return min(candidates, key=lambda item: item[0])


def scan(api, repos, now, threshold_min=DEFAULT_THRESHOLD_MIN, warn=lambda _: None):
    """Return (findings, complete). Findings contain stable repo/run identity."""
    cutoff = now - dt.timedelta(minutes=threshold_min)
    findings = []
    complete = True
    for repo in sorted(set(repos)):
        try:
            runs = list_runs(api, repo)
        except ApiError as error:
            warn(f"stale jobs: cannot list {repo} runs ({error}); not checked")
            complete = False
            continue
        for run in runs:
            run_id = run.get("id")
            if run_id is None:
                warn(f"stale jobs: {repo} run has no id; not checked")
                complete = False
                continue
            try:
                jobs = run_jobs(api, repo, run_id)
                stamp, display, kind = active_age(run, jobs)
            except (ApiError, ValueError) as error:
                warn(f"stale jobs: cannot age {repo} run {run_id} ({error}); not checked")
                complete = False
                continue
            if stamp < cutoff:
                findings.append({
                    "repo": repo,
                    "id": run_id,
                    "name": str(run.get("name") or "Actions").replace("\n", " "),
                    "url": run.get("html_url") or "",
                    "started_at": display,
                    "kind": kind,
                })
    findings.sort(key=lambda item: (item["repo"], item["id"]))
    return findings, complete


def main(argv=None):
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    scan_parser = sub.add_parser("scan")
    scan_parser.add_argument("--repos-file", required=True)
    scan_parser.add_argument("--message", required=True)
    scan_parser.add_argument("--keys", required=True)
    scan_parser.add_argument("--incomplete", required=True)
    scan_parser.add_argument("--threshold-min", type=int, default=DEFAULT_THRESHOLD_MIN)
    args = parser.parse_args(argv)

    message_path = pathlib.Path(args.message)
    keys_path = pathlib.Path(args.keys)
    incomplete_path = pathlib.Path(args.incomplete)
    message_path.write_text("")
    keys_path.write_text("")
    incomplete_path.write_text("true\n")

    token = os.environ.get("GH_TOKEN", "")
    if not token:
        print("::warning::stale jobs: no GH_TOKEN - not checked.")
        return 0
    try:
        repos = [line.strip() for line in pathlib.Path(args.repos_file).read_text().splitlines()
                 if line.strip()]
    except OSError as error:
        print(f"::warning::stale jobs: cannot read repo list ({error}); not checked.")
        return 0

    findings, complete = scan(github_api(token), repos, now_utc(), args.threshold_min,
                              warn=lambda text: print(f"::warning::{text}"))
    if findings:
        lines = [
            f"  - {item['repo']}: {item['name']} — {item['kind']} {item['started_at']} — {item['url']}"
            for item in findings[:5]
        ]
        message_path.write_text("\n".join(lines) + "\n")
        keys_path.write_text("".join(
            f"stale-run:{item['repo']}:{item['id']}\n" for item in findings
        ))
    if complete:
        incomplete_path.write_text("false\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
