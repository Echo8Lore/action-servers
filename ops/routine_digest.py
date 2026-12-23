#!/usr/bin/env python3
"""Collect routine fleet findings and send at most one Telegram digest per UTC day.

The critical alert path remains in alert_dedupe.py. Reboot-pending and scheduler
NOTICE findings use stable condition keys here. Pending findings accumulate until
one digest is sent; reported conditions cannot reappear as a second same-day digest.
Incomplete checks merge observations without clearing findings and never send.

The workflow adopts the evaluation state after each helper run. It calls finalize
only after Telegram accepts a send; a failed send therefore retries with pending
findings intact and without consuming the day's digest slot. Stdlib only.
"""

import argparse
import datetime as dt
import json
import pathlib
import sys

DIGEST_HOUR_UTC = 18


def normalize(raw):
    if not isinstance(raw, dict):
        raw = {}
    day = raw.get("routine_digest_day")
    if not isinstance(day, str):
        day = ""
    try:
        dt.date.fromisoformat(day)
    except ValueError:
        day = ""
    pending = raw.get("routine_messages")
    if not isinstance(pending, dict):
        pending = {}
    reported = raw.get("routine_reported")
    if not isinstance(reported, dict):
        reported = {}
    if not day:
        reported = {}
    return {
        "routine_digest_day": day,
        "routine_messages": {str(k): str(v) for k, v in pending.items()},
        "routine_reported": {str(k): str(v) for k, v in reported.items()},
    }


def decide(state, observed, now, run_url="", digest_hour=DIGEST_HOUR_UTC, incomplete=False):
    """Return (prepared_digest_text, new_state), without finalizing the day."""
    state = normalize(state)
    observed = {str(k): str(v) for k, v in (observed or {}).items() if str(v).strip()}
    today = now.date().isoformat()
    if state["routine_digest_day"] not in ("", today):
        state["routine_digest_day"] = ""
        state["routine_reported"] = {}
    pending = state["routine_messages"]
    if incomplete:
        # Other checks may have failed, but newly observed routine findings are still
        # useful. Preserve every stored finding and merge these observations.
        pending.update(observed)
    else:
        # Complete observations add new conditions. Pending unreported findings remain
        # accumulated, including a condition that cleared before the daily window.
        for key, text in observed.items():
            if key not in state["routine_reported"]:
                pending[key] = text
    state["routine_messages"] = pending
    due = (
        not incomplete
        and bool(pending)
        and now.hour >= digest_hour
        and state["routine_digest_day"] != today
    )
    if not due:
        return "", state
    sections = [f"{key}\n{text.strip()}" for key, text in sorted(pending.items())]
    text = "Daily fleet digest - routine findings\n\n" + "\n\n".join(sections)
    if run_url:
        text += f"\n\n{run_url}"
    return text, state


def finalize(state, now):
    """Mark a prepared digest as sent after successful Telegram delivery."""
    state = normalize(state)
    state["routine_reported"].update(state["routine_messages"])
    state["routine_messages"] = {}
    state["routine_digest_day"] = now.date().isoformat()
    return state


def main(argv=None):
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    decide_parser = sub.add_parser("decide")
    for command in (decide_parser,):
        command.add_argument("--state", required=True)
        command.add_argument("--new-state", required=True)
        command.add_argument("--message", required=True)
        command.add_argument("--incomplete", default="")
        command.add_argument("--out", required=True)
        command.add_argument("--run-url", default="")
        command.add_argument("--hour", type=int, default=DIGEST_HOUR_UTC)
    finalize_parser = sub.add_parser("finalize")
    finalize_parser.add_argument("--state", required=True)
    finalize_parser.add_argument("--new-state", required=True)
    args = parser.parse_args(argv)
    try:
        state = json.loads(pathlib.Path(args.state).read_text())
    except (OSError, ValueError):
        state = {}
    if args.cmd == "finalize":
        new_state = finalize(state, dt.datetime.now(dt.timezone.utc))
        pathlib.Path(args.new_state).write_text(json.dumps(new_state, sort_keys=True))
        print("routine digest: finalized")
        return 0
    try:
        messages = json.loads(pathlib.Path(args.message).read_text())
        if not isinstance(messages, dict):
            raise ValueError("routine message map must be an object")
    except (OSError, ValueError) as error:
        print(f"routine digest: invalid message map: {error}", file=sys.stderr)
        return 1
    incomplete = str(args.incomplete).strip().lower() == "true"
    text, new_state = decide(
        state, messages, dt.datetime.now(dt.timezone.utc), args.run_url,
        args.hour, incomplete,
    )
    pathlib.Path(args.out).write_text(text)
    pathlib.Path(args.new_state).write_text(json.dumps(new_state, sort_keys=True))
    print(f"routine digest: {'prepared' if text else 'hold'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
