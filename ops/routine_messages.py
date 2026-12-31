#!/usr/bin/env python3
"""Build stable per-condition JSON messages for the routine daily digest."""

import argparse
import json
import pathlib
import sys

import alert_dedupe


def write(path, messages):
    pathlib.Path(path).write_text(json.dumps(messages, sort_keys=True) + "\n")


def disk(legs_path):
    try:
        legs = alert_dedupe.parse_disk_legs(pathlib.Path(legs_path).read_text()) or []
    except OSError:
        # An unreadable leg list remains a critical unknown condition; there is no
        # evidence for a routine reboot finding here.
        return {}
    return {
        f"reboot:{host}": (
            f"INFO - Reboot required on: {host}\n"
            "Action: arrange an attended maintenance window (OPS-52).\n"
        )
        for host, cause in legs if cause == "reboot"
    }


def scheduler(keys_path, message_path):
    try:
        keys = [line.strip() for line in pathlib.Path(keys_path).read_text().splitlines()
                if line.strip().startswith("scheduler:NOTICE:")]
        text = pathlib.Path(message_path).read_text()
    except OSError:
        return {}
    # dispatch_liveness.py emits one NOTICE finding per stable key, separated by a
    # blank line. Empty current keys mean no current routine scheduler findings.
    sections = [section.strip() for section in text.split("\n\n") if section.strip()]
    if len(sections) != len(keys):
        return {}
    return dict(zip(keys, [section + "\n" for section in sections]))


def main(argv=None):
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    disk_parser = sub.add_parser("disk")
    disk_parser.add_argument("--legs", required=True)
    disk_parser.add_argument("--out", required=True)
    scheduler_parser = sub.add_parser("scheduler")
    scheduler_parser.add_argument("--keys", required=True)
    scheduler_parser.add_argument("--message", required=True)
    scheduler_parser.add_argument("--out", required=True)
    merge_parser = sub.add_parser("merge")
    merge_parser.add_argument("--inputs", nargs="+", required=True)
    merge_parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    if args.cmd == "disk":
        write(args.out, disk(args.legs))
    elif args.cmd == "scheduler":
        write(args.out, scheduler(args.keys, args.message))
    else:
        messages = {}
        for path in args.inputs:
            try:
                current = json.loads(pathlib.Path(path).read_text())
                if not isinstance(current, dict):
                    raise ValueError("message map must be an object")
            except (OSError, ValueError) as error:
                print(f"routine messages: invalid input {path}: {error}", file=sys.stderr)
                return 1
            messages.update(current)
        write(args.out, messages)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
