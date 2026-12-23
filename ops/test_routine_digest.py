#!/usr/bin/env python3
"""Hermetic tests for the one-daily-digest routine alert channel."""

import datetime as dt
import json
import pathlib
import sys
import tempfile
import unittest
import unittest.mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import routine_digest as rd  # noqa: E402

T0 = dt.datetime(2026, 9, 27, 0, 0, tzinfo=dt.timezone.utc)
MSG = "INFO - Reboot required on: ovh-staging\n"


class Decide(unittest.TestCase):
    def test_invalid_state_is_normalized(self):
        text, state = rd.decide([], {"reboot:ovh-staging": MSG}, T0 + dt.timedelta(hours=18))
        self.assertIn(MSG.strip(), text)
        self.assertEqual(state["routine_digest_day"], "")

    def test_first_routine_finding_is_held(self):
        text, state = rd.decide({}, {"reboot:ovh-staging": MSG}, T0)
        self.assertEqual(text, "")
        self.assertEqual(state["routine_messages"], {"reboot:ovh-staging": MSG})

    def test_changes_accumulate_until_one_daily_digest(self):
        second = "INFO - Reboot required on: ovh-devops-001\n"
        messages = {"reboot:ovh-staging": MSG, "reboot:ovh-devops-001": second}
        _, state = rd.decide({}, {"reboot:ovh-staging": MSG}, T0)
        _, state = rd.decide(state, messages, T0 + dt.timedelta(minutes=30))
        text, state = rd.decide(state, messages, T0 + dt.timedelta(hours=18), run_url="https://run/1")
        self.assertIn("Daily fleet digest", text)
        self.assertIn(MSG.strip(), text)
        self.assertIn(second, text)
        self.assertIn("https://run/1", text)
        self.assertEqual(state["routine_digest_day"], "")
        finalized = rd.finalize(state, T0 + dt.timedelta(hours=18))
        self.assertEqual(finalized["routine_digest_day"], "2026-09-27")
        text, state = rd.decide(finalized, messages, T0 + dt.timedelta(hours=19))
        self.assertEqual(text, "")

    def test_next_day_sends_once_again(self):
        messages = {"reboot:ovh-staging": MSG}
        _, state = rd.decide({}, messages, T0 + dt.timedelta(hours=18))
        state = rd.finalize(state, T0 + dt.timedelta(hours=18))
        _, state = rd.decide(state, messages, T0 + dt.timedelta(hours=18))
        text, _ = rd.decide(state, messages, T0 + dt.timedelta(days=1, hours=18))
        self.assertIn(MSG.strip(), text)

    def test_cleared_and_reappearing_findings_do_not_send_twice_same_day(self):
        messages = {"reboot:ovh-staging": MSG}
        sent, state = rd.decide({}, messages, T0 + dt.timedelta(hours=18, minutes=5))
        self.assertTrue(sent)
        state = rd.finalize(state, T0 + dt.timedelta(hours=18, minutes=5))
        self.assertEqual(state["routine_digest_day"], "2026-09-27")
        text, state = rd.decide(state, {}, T0 + dt.timedelta(hours=19))
        self.assertEqual(text, "")
        self.assertEqual(state["routine_messages"], {})
        self.assertEqual(state["routine_digest_day"], "2026-09-27")
        text, state = rd.decide(state, messages, T0 + dt.timedelta(hours=20))
        self.assertEqual(text, "")
        self.assertEqual(state["routine_digest_day"], "2026-09-27")

    def test_unreported_cleared_finding_is_held_for_daily_digest(self):
        _, state = rd.decide({}, {"reboot:ovh-staging": MSG}, T0)
        text, state = rd.decide(state, {}, T0 + dt.timedelta(hours=18))
        self.assertIn("ovh-staging", text)
        self.assertEqual(state["routine_digest_day"], "")

    def test_reported_then_cleared_findings_send_nothing(self):
        _, state = rd.decide({}, {"reboot:ovh-staging": MSG}, T0 + dt.timedelta(hours=18))
        state = rd.finalize(state, T0 + dt.timedelta(hours=18))
        text, state = rd.decide(state, {}, T0 + dt.timedelta(hours=19))
        self.assertEqual(text, "")
        self.assertEqual(state["routine_messages"], {})

    def test_incomplete_merges_new_findings_without_sending(self):
        _, state = rd.decide({}, {"reboot:ovh-old": MSG}, T0 + dt.timedelta(hours=10))
        new = "INFO - Reboot required on: ovh-new\n"
        text, state = rd.decide(state, {"reboot:ovh-new": new},
                                T0 + dt.timedelta(hours=18, minutes=5), incomplete=True)
        self.assertEqual(text, "")
        self.assertEqual(state["routine_digest_day"], "")
        self.assertEqual(state["routine_messages"], {"reboot:ovh-old": MSG, "reboot:ovh-new": new})
        text, state = rd.decide(state, {"reboot:ovh-old": MSG, "reboot:ovh-new": new},
                                T0 + dt.timedelta(hours=18, minutes=30))
        self.assertIn("ovh-old", text)
        self.assertIn("ovh-new", text)

    def test_incomplete_does_not_send_stale_pending_content(self):
        state = rd.normalize({"routine_messages": {"reboot:ovh-staging": MSG}})
        text, new_state = rd.decide(state, {}, T0 + dt.timedelta(hours=18), incomplete=True)
        self.assertEqual(text, "")
        self.assertEqual(new_state["routine_digest_day"], "")
        self.assertEqual(new_state["routine_messages"], {"reboot:ovh-staging": MSG})

    def test_before_daily_window_is_silent(self):
        text, _ = rd.decide({}, {"reboot:ovh-staging": MSG}, T0 + dt.timedelta(hours=17, minutes=59))
        self.assertEqual(text, "")


class Main(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_cli_reads_and_writes_state(self):
        (self.dir / "state.json").write_text("{}")
        (self.dir / "message.json").write_text(json.dumps({"reboot:ovh-staging": MSG}))
        with unittest.mock.patch.object(rd.dt, "datetime") as now:
            now.now.return_value = T0 + dt.timedelta(hours=18)
            now.timezone = dt.timezone
            self.assertEqual(rd.main([
                "decide", "--state", str(self.dir / "state.json"),
                "--new-state", str(self.dir / "new.json"),
                "--message", str(self.dir / "message.json"),
                "--out", str(self.dir / "send.txt"),
            ]), 0)
        self.assertIn(MSG.strip(), (self.dir / "send.txt").read_text())
        self.assertEqual(json.loads((self.dir / "new.json").read_text())["routine_digest_day"], "")

    def test_incomplete_check_preserves_pending_findings(self):
        state = rd.normalize({"routine_messages": {"reboot:ovh-staging": MSG}})
        _, new_state = rd.decide(state, {}, T0 + dt.timedelta(hours=18), incomplete=True)
        self.assertEqual(new_state["routine_messages"], {"reboot:ovh-staging": MSG})

    def test_invalid_message_map_fails_closed_without_sending(self):
        (self.dir / "state.json").write_text("{}")
        (self.dir / "message.json").write_text("[]")
        self.assertEqual(rd.main([
            "decide", "--state", str(self.dir / "state.json"),
            "--new-state", str(self.dir / "new.json"),
            "--message", str(self.dir / "message.json"),
            "--out", str(self.dir / "send.txt"),
        ]), 1)
        self.assertFalse((self.dir / "send.txt").exists())


if __name__ == "__main__":
    unittest.main()
