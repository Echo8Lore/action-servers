#!/usr/bin/env python3
"""Tests for stable routine-digest message maps."""

import json
import pathlib
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import routine_messages as rm  # noqa: E402


class RoutineMessages(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_disk_has_one_stable_key_per_reboot_host(self):
        legs = self.root / "legs"
        legs.write_text(
            '{"name":"check-disk (ovh-staging)","step":"No reboot pending"}\n'
            '{"name":"check-disk (hosting-vps)","step":"No reboot pending"}\n'
            '{"name":"check-disk (ovh-devops-001)","step":"Disk under threshold"}\n'
        )
        messages = rm.disk(legs)
        self.assertEqual(set(messages), {"reboot:ovh-staging", "reboot:hosting-vps"})
        self.assertIn("ovh-staging", messages["reboot:ovh-staging"])

    def test_unreadable_disk_legs_produce_no_routine_finding(self):
        self.assertEqual(rm.disk(self.root / "missing"), {})

    def test_scheduler_keys_keep_each_workflow_and_slot_separate(self):
        keys = self.root / "keys"
        message = self.root / "message"
        keys.write_text(
            "scheduler:NOTICE:runner-health.yml:a\n"
            "scheduler:NOTICE:queue-watchdog.yml:b\n"
        )
        message.write_text("NOTICE - slot a\n\nNOTICE - slot b\n")
        messages = rm.scheduler(keys, message)
        self.assertEqual(set(messages), {
            "scheduler:NOTICE:runner-health.yml:a",
            "scheduler:NOTICE:queue-watchdog.yml:b",
        })

    def test_scheduler_key_message_mismatch_fails_closed(self):
        keys = self.root / "keys"
        message = self.root / "message"
        keys.write_text("scheduler:NOTICE:runner-health.yml:a\n")
        message.write_text("")
        self.assertEqual(rm.scheduler(keys, message), {})

    def test_merge_rejects_non_object_without_writing(self):
        bad = self.root / "bad"
        out = self.root / "out"
        bad.write_text("[]")
        self.assertEqual(rm.main(["merge", "--inputs", str(bad), "--out", str(out)]), 1)
        self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
