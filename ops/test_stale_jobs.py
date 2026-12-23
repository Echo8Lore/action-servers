#!/usr/bin/env python3
"""Unit tests for stale_jobs.py; no network access."""

import datetime as dt
import json
import pathlib
import sys
import tempfile
import unittest
import unittest.mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import stale_jobs as sj  # noqa: E402

T0 = dt.datetime(2026, 12, 23, 4, 0, tzinfo=dt.timezone.utc)


def stamp(hour, minute=0):
    return f"2026-12-23T{hour:02d}:{minute:02d}:00Z"


def run(run_id=123, started=stamp(0, 20), name="CI"):
    return {
        "id": run_id,
        "name": name,
        "run_started_at": started,
        "created_at": started,
        "html_url": f"https://example.test/runs/{run_id}",
    }


def job(job_id=1, status="in_progress", started: str | None = stamp(3, 59)):
    # None is intentional for a queued job's missing started_at.
    return {"id": job_id, "status": status, "started_at": started}


class ActiveAge(unittest.TestCase):
    def test_active_job_age_survives_old_run_and_restarted_suite(self):
        stamp_value, display, kind = sj.active_age(
            run(), [job(status="completed", started=stamp(0, 43)), job(started=stamp(3, 59))]
        )
        self.assertEqual(stamp_value, T0 - dt.timedelta(minutes=1))
        self.assertEqual(display, stamp(3, 59))
        self.assertEqual(kind, "active job started")

    def test_oldest_active_job_wins(self):
        stamp_value, _, _ = sj.active_age(run(), [job(1, started=stamp(3, 59)), job(2, started=stamp(2, 0))])
        self.assertEqual(stamp_value, dt.datetime(2026, 12, 23, 2, 0, tzinfo=dt.timezone.utc))

    def test_queued_job_uses_run_start(self):
        stamp_value, display, kind = sj.active_age(run(), [job(status="queued", started=None)])
        self.assertEqual(stamp_value, dt.datetime(2026, 12, 23, 0, 20, tzinfo=dt.timezone.utc))
        self.assertEqual(display, stamp(0, 20))
        self.assertEqual(kind, "queued since run start")

    def test_no_active_job_falls_back_to_run_start(self):
        stamp_value, _, kind = sj.active_age(run(), [job(status="completed")])
        self.assertEqual(stamp_value, dt.datetime(2026, 12, 23, 0, 20, tzinfo=dt.timezone.utc))
        self.assertEqual(kind, "run started")

    def test_missing_or_unknown_timestamp_fails_closed(self):
        for jobs in ([job(started=None)], [{"id": 1, "status": "waiting"}]):
            with self.assertRaises(ValueError):
                sj.active_age(run(), jobs)
        with self.assertRaises(ValueError):
            sj.active_age({"id": 1}, [])


class Scan(unittest.TestCase):
    def api_for(self, runs_by_repo, jobs_by_run):
        def api(path):
            for repo, runs in runs_by_repo.items():
                if path.startswith(f"repos/{repo}/actions/runs?"):
                    return {"workflow_runs": runs}
                for run_id, jobs in jobs_by_run.items():
                    if path.startswith(f"repos/{repo}/actions/runs/{run_id}/jobs?"):
                        return {"jobs": jobs}
            raise sj.ApiError("unexpected path")
        return api

    def test_old_active_job_is_reported_with_stable_identity(self):
        data = run()
        api = self.api_for({"o/a": [data]}, {123: [job(started=stamp(0, 20))]})
        findings, complete = sj.scan(api, ["o/a"], T0)
        self.assertTrue(complete)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["repo"], "o/a")
        self.assertEqual(findings[0]["id"], 123)

    def test_recent_active_job_is_not_stale_even_when_run_is_old(self):
        api = self.api_for({"o/a": [run()]}, {123: [job(started=stamp(3, 59))]})
        findings, complete = sj.scan(api, ["o/a"], T0)
        self.assertTrue(complete)
        self.assertEqual(findings, [])

    def test_api_failure_marks_check_incomplete(self):
        def api(path):
            raise sj.ApiError("HTTP 503")
        findings, complete = sj.scan(api, ["o/a"], T0)
        self.assertEqual(findings, [])
        self.assertFalse(complete)

    def test_one_bad_run_does_not_hide_other_findings(self):
        good = run(123)
        bad = run(456)
        def api(path):
            if "actions/runs?" in path:
                return {"workflow_runs": [good, bad]}
            if "/123/jobs" in path:
                return {"jobs": [job(started=stamp(0, 20))]}
            if "/456/jobs" in path:
                raise sj.ApiError("HTTP 503")
            raise sj.ApiError("unexpected")
        findings, complete = sj.scan(api, ["o/a"], T0)
        self.assertEqual([item["id"] for item in findings], [123])
        self.assertFalse(complete)


class Main(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        (self.root / "repos").write_text("o/a\n")

    def tearDown(self):
        self.tmp.cleanup()

    def args(self):
        return [
            "scan", "--repos-file", str(self.root / "repos"),
            "--message", str(self.root / "message"), "--keys", str(self.root / "keys"),
            "--incomplete", str(self.root / "incomplete"),
        ]

    def test_missing_token_is_incomplete(self):
        with unittest.mock.patch.dict("os.environ", {"GH_TOKEN": ""}):
            self.assertEqual(sj.main(self.args()), 0)
        self.assertEqual((self.root / "incomplete").read_text(), "true\n")
        self.assertEqual((self.root / "keys").read_text(), "")

    def test_cli_writes_display_and_stable_keys(self):
        data = run()
        api = lambda path: ({"workflow_runs": [data]} if "actions/runs?" in path else {"jobs": [job(started=stamp(0, 20))]})
        with unittest.mock.patch.dict("os.environ", {"GH_TOKEN": "test-token"}), \
                unittest.mock.patch.object(sj, "github_api", return_value=api), \
                unittest.mock.patch.object(sj, "now_utc", return_value=T0), \
                unittest.mock.patch("builtins.print"):
            self.assertEqual(sj.main(self.args()), 0)
        self.assertEqual((self.root / "incomplete").read_text(), "false\n")
        self.assertEqual((self.root / "keys").read_text(), "stale-run:o/a:123\n")
        self.assertIn("https://example.test/runs/123", (self.root / "message").read_text())


if __name__ == "__main__":
    unittest.main()
