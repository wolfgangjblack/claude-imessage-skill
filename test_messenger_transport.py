"""
Smoke test for messenger_transport.

Usage:
    python3 test_messenger_transport.py +15551234567

Sends a test ping to the given phone number, waits up to 5 minutes for
a reply, and prints the result. Reply from your phone to confirm the
round-trip works.

Prereqs (see references/imessage.md):
- brew install steipete/tap/imsg
- Full Disk Access for your terminal app
- Automation permission for terminal → Messages.app
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

# Make the local messenger_transport module importable when this script
# is invoked directly (not as part of a package).
sys.path.insert(0, str(Path(__file__).resolve().parent))

from messenger_transport import send, poll_replies, MessengerError  # noqa: E402


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: python3 test_messenger_transport.py <phone_e164>", file=sys.stderr)
        print("Example: python3 test_messenger_transport.py +15551234567", file=sys.stderr)
        return 2

    phone = sys.argv[1]
    print(f"[messenger smoke test] Sending ping to {phone}...")

    try:
        result = send(
            to=phone,
            body=(
                "Test from Claude Code messenger transport. "
                "Reply with anything to confirm round-trip."
            ),
        )
    except MessengerError as e:
        print(f"[messenger smoke test] SEND FAILED:\n{e}", file=sys.stderr)
        return 1

    print(f"[messenger smoke test] Sent OK at {time.ctime(result.timestamp)}")
    print(
        f"[messenger smoke test] Captured {len(result.skip_guids)} send-related "
        f"GUID(s) to skip (handles self-send loopbacks):"
    )
    for g in sorted(result.skip_guids):
        print(f"    {g}")
    print("[messenger smoke test] Waiting up to 5 minutes for a reply...")

    try:
        reply = poll_replies(
            from_number=phone,
            after_timestamp=result.timestamp,
            timeout_seconds=300,
            skip_guids=result.skip_guids,
        )
    except MessengerError as e:
        print(f"[messenger smoke test] POLL FAILED:\n{e}", file=sys.stderr)
        return 1

    if reply:
        print(f"[messenger smoke test] GOT REPLY: {reply!r}")
        print("[messenger smoke test] PASS")
        return 0

    print("[messenger smoke test] No reply within 5 minutes — FAIL", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
