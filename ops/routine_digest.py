#!/usr/bin/env python3
"""Collect routine fleet findings and send at most one Telegram digest per day.

The critical alert path remains in alert_dedupe.py. This helper is deliberately
separate: offline runners, disk/SSH/host-key failures and restart-path failures
page immediately; reboot-pending and other routine findings wait here.

Usage: routine_digest.py --state STATE.json --new-state NEW.json --message MSG.json \
       --out SEND.txt --run-url URL [--incomplete true] [--hour 18]

MSG.json is an object mapping condition keys to plain-text sections. STATE and
SEND are written only by this helper. Tests use UTC times directly; no network.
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
    messages = raw.get("routine_messages")
    if not isinstance(messages, dict):
        messages = {}
    return {
        "routine_digest_day": day,
        "routine_messages": {str(k): str(v) for k, v in messages.items()},
    }


def decide(state, messages, now, run_url="", digest_hour=DIGEST_HOUR_UTC, incomplete=False):
    """Return (send_text, new_state).

    Complete evaluations replace the pending map. Empty current findings clear
    pending items without sending. After the daily window, one digest is sent;
    successful delivery is required before the workflow adopts the new state.
    """
    state = normalize(state)
    current = {str(k): str(v) for k, v in (messages or {}).items() if str(v).strip()}
    today = now.date().isoformat()
    if incomplete:
        current = state["routine_messages"]
    if current:
        state["routine_messages"] = current
    else:
        state["routine_messages"] = {}
    # Clearing findings must not re-arm the same UTC day: once a digest has been
    # sent, a cleared/reappearing condition still cannot produce a second send.
    if state["routine_digest_day"] not in ("", today):
        state["routine_digest_day"] = ""
    due = (
        bool(current)
        and now.hour >= digest_hour
        and state["routine_digest_day"] != today
    )
    if not due:
        return "", state
    sections = [f"{key}\n{text.strip()}" for key, text in sorted(current.items())]
    text = "Daily fleet digest - routine findings\n\n" + "\n\n".join(sections)
    if run_url:
        text += f"\n\n{run_url}"
    state["routine_digest_day"] = today
    return text, state


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", required=True)
    parser.add_argument("--new-state", required=True)
    parser.add_argument("--message", required=True)
    parser.add_argument("--incomplete", default="")
    parser.add_argument("--out", required=True)
    parser.add_argument("--run-url", default="")
    parser.add_argument("--hour", type=int, default=DIGEST_HOUR_UTC)
    args = parser.parse_args(argv)
    try:
        state = json.loads(pathlib.Path(args.state).read_text())
    except (OSError, ValueError):
        state = {}
    try:
        messages = json.loads(pathlib.Path(args.message).read_text())
        if not isinstance(messages, dict):
            raise ValueError("routine message map must be an object")
    except (OSError, ValueError) as error:
        print(f"routine digest: invalid message map: {error}", file=sys.stderr)
        return 1
    incomplete = str(args.incomplete).strip().lower() == "true"
    text, new_state = decide(state, messages, dt.datetime.now(dt.timezone.utc), args.run_url, args.hour, incomplete)
    pathlib.Path(args.out).write_text(text)
    pathlib.Path(args.new_state).write_text(json.dumps(new_state, sort_keys=True))
    print(f"routine digest: {'send' if text else 'hold'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
