"""
iMessage transport for the Claude Code messenger skill.

Wraps Peter Steinberger's `imsg` CLI (https://github.com/steipete/imsg),
a Swift tool installed via Homebrew. macOS-only. No network calls of any
kind. No third-party dependencies. Stdlib only.

Safety properties:
- Zero network I/O (no urllib/requests/socket imports anywhere)
- Subprocess args are always lists, never shell strings (no injection)
- No persistence: nothing is logged or written to disk
- No background daemons: poll_replies spawns one `imsg watch` per call
  and tears it down on every exit path via try/finally
- `sender` arg is a documented no-op on iMessage (cannot spoof sender)

Public API:
    send(to, body, sender=None) -> SendResult(timestamp, guid)
    poll_replies(from_number, after_timestamp=None, timeout_seconds=300,
                 skip_guids=None) -> str | None

Self-send loopback note: when `to` is one of the Mac's own Apple-ID
numbers, iMessage emits TWO entries on `imsg watch` for each send — one
with `is_from_me: true` (the outbound) and a loopback with
`is_from_me: false` (the same message arriving back via iCloud sync).
The loopback would otherwise be misread as a reply, so `send()` captures
the outbound GUID via `imsg history` and the smoke test passes it to
`poll_replies(skip_guids=...)` to dedupe.

Prerequisites (one-time, see references/imessage.md for full details):
1. brew install steipete/tap/imsg
2. Grant Full Disk Access to your terminal app
   (System Settings → Privacy & Security → Full Disk Access)
3. Grant Automation permission for terminal → Messages.app
   (System Settings → Privacy & Security → Automation)
"""

from __future__ import annotations

import json
import re
import select
import shutil
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable, Optional


class MessengerError(RuntimeError):
    """Raised when the iMessage transport fails."""


@dataclass(frozen=True)
class SendResult:
    """Return value of `send()`.

    Attributes:
        timestamp: unix epoch float at which the send was issued. Pass
            to `poll_replies` as `after_timestamp` to scope reply
            matching to messages that arrive after this send.
        skip_guids: frozenset of GUIDs to ignore when polling for
            replies. Always includes the outbound message's GUID. When
            sending to one of your own Apple-ID numbers, iMessage emits
            a self-loopback (same body, different GUID, is_from_me=false)
            ~50ms after send; this set also captures that loopback so
            `poll_replies(skip_guids=...)` can filter it out. Pass this
            field straight through to `poll_replies`. Empty set means
            the post-send history lookup couldn't confirm anything; the
            smoke test still works but may misfire on self-loopbacks.
    """

    timestamp: float
    skip_guids: frozenset


_FDA_ERROR_HINT = """\
iMessage transport hit a Full Disk Access permission error.

To fix:
  1. Open System Settings → Privacy & Security → Full Disk Access
  2. Click + and add the application that runs Python
     (Terminal.app, iTerm2, Warp, Ghostty — wherever you launch `claude`)
  3. Also grant Automation: System Settings → Privacy & Security
     → Automation → enable Messages.app under your terminal
  4. QUIT and re-launch the terminal — FDA only takes effect on relaunch
"""


def _imsg_path() -> str:
    path = shutil.which("imsg")
    if not path:
        raise MessengerError(
            "imsg not found on PATH. Install with: brew install steipete/tap/imsg"
        )
    return path


def _normalize_phone(num: str) -> str:
    """Strip whitespace; imsg handles E.164 normalization itself."""
    return re.sub(r"\s+", "", num)


def _parse_msg_timestamp(value) -> Optional[float]:
    """Convert an imsg timestamp to a unix epoch float.

    Defensive: tries numeric epoch first, then ISO8601 string. Returns
    None if the value can't be parsed (caller should treat None as
    'unknown' and not filter on it).
    """
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _resolve_chat_id(participant: str) -> Optional[int]:
    """Find the chat rowid for a 1:1 conversation with `participant`.

    Walks `imsg chats --json` (the output is sorted by recency, so the
    target chat is usually in the first few entries right after a send)
    and returns the integer `id` of the first chat whose `identifier`
    equals the participant. Returns None if no match is found within a
    reasonable scan window.

    Note: `imsg history` requires `--chat-id` at runtime even though
    `--participants` appears in its help text, so we have to resolve
    the chat-id ourselves.
    """
    cmd = [_imsg_path(), "chats", "--limit", "100", "--json"]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    except subprocess.TimeoutExpired:
        return None
    if result.returncode != 0:
        return None
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            chat = json.loads(line)
        except json.JSONDecodeError:
            continue
        if chat.get("identifier") == participant:
            cid = chat.get("id")
            if isinstance(cid, int):
                return cid
    return None


def _lookup_send_related_guids(
    to: str, body: str, sent_at: float
) -> frozenset:
    """Find all GUIDs related to a just-issued send.

    Resolves the chat-id for `to`, waits ~1.2s for chat.db to settle
    (the outbound entry lags ~100ms behind `imsg send`'s return, and
    any self-loopback materializes ~50ms after the outbound), then runs
    a single `imsg history --chat-id <id> --limit 20 --json` query and
    returns the GUIDs of every message whose text equals `body` AND
    whose `created_at` is at or after `sent_at - 5s` (the buffer
    accounts for clock skew between Python's `time.time()` and the
    chat.db timestamp).

    The timestamp filter is essential: prior runs of the smoke test
    leave messages with the same body in the chat.db, and we must NOT
    include their GUIDs (the watch stream will never re-emit them, but
    counting them as "captured" can cause us to early-exit before the
    new send's GUIDs land).

    Returns an empty frozenset on any failure; callers should treat
    this as "couldn't confirm" and proceed without dedup (smoke test
    still works, just may misfire on self-loopback).
    """
    chat_id = _resolve_chat_id(to)
    if chat_id is None:
        return frozenset()

    cmd = [
        _imsg_path(),
        "history",
        "--chat-id", str(chat_id),
        "--limit", "20",
        "--json",
    ]
    cutoff = sent_at - 5.0  # clock-skew buffer
    found: set = set()

    # Poll repeatedly: outbound row is usually in chat.db within ~100ms,
    # but the self-loopback row can lag a few seconds because it goes
    # through iMessage delivery before being inserted. We accumulate
    # GUIDs across a 4-second window so a slow loopback still gets
    # captured.
    poll_deadline = time.time() + 4.0
    while time.time() < poll_deadline:
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        except subprocess.TimeoutExpired:
            return frozenset(found)
        if result.returncode != 0:
            return frozenset(found)
        for line in result.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get("text") != body:
                continue
            ts = _parse_msg_timestamp(
                msg.get("created_at") or msg.get("createdAt") or msg.get("date")
            )
            # Reject messages that predate this send (stale prior runs).
            if ts is None or ts < cutoff:
                continue
            guid = msg.get("guid")
            if guid:
                found.add(guid)
        time.sleep(0.2)
    return frozenset(found)


def send(to: str, body: str, sender: Optional[str] = None) -> SendResult:
    """Send an iMessage.

    Args:
        to: recipient phone number or email (E.164 preferred, e.g. +15551234567)
        body: message text. Passed via subprocess args — no shell escaping
              needed, multi-line and punctuation-heavy bodies are safe.
        sender: ignored on iMessage. Sender is always your logged-in
                Apple ID; iMessage does not permit sender spoofing.
                Accepted for API parity with the (unused) Twilio path.

    Returns:
        SendResult(timestamp, guid). `timestamp` is the unix epoch at
        which the send was issued; pass to `poll_replies` as
        `after_timestamp`. `guid` is the GUID of the outbound message
        (looked up from history immediately after send) or None if the
        lookup couldn't confirm it; pass to `poll_replies(skip_guids=...)`
        to suppress self-send loopbacks.

    Raises:
        MessengerError on send failure (with FDA hint if relevant).
    """
    # sender is intentionally unused; documented above.
    del sender

    to = _normalize_phone(to)
    sent_at = time.time()

    cmd = [
        _imsg_path(),
        "send",
        "--to", to,
        "--text", body,
        "--service", "imessage",
        "--json",
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        raise MessengerError("imsg send timed out after 30s")

    if result.returncode != 0:
        stderr = (result.stderr or result.stdout or "").strip()
        if "permissionDenied" in stderr or "authorization denied" in stderr:
            raise MessengerError(_FDA_ERROR_HINT + f"\nUnderlying: {stderr}")
        raise MessengerError(f"imsg send failed (exit {result.returncode}): {stderr}")

    skip_guids = _lookup_send_related_guids(to, body, sent_at)
    return SendResult(timestamp=sent_at, skip_guids=skip_guids)


def poll_replies(
    from_number: str,
    after_timestamp: Optional[float] = None,
    timeout_seconds: int = 300,
    skip_guids: Optional[Iterable[str]] = None,
) -> Optional[str]:
    """Wait for the next inbound iMessage from `from_number`.

    Spawns `imsg watch --participants <phone> --json` as a streaming
    subprocess and reads its stdout line by line until either:
    - an inbound (not-from-me) message with non-empty text and a
      timestamp >= after_timestamp arrives → return its text
    - timeout_seconds elapses → return None
    The watch subprocess is always terminated before this function
    returns or raises (try/finally).

    Args:
        from_number: phone number / email to wait for a reply from
        after_timestamp: epoch float; only messages at or after this time
                         qualify. Defaults to the current time.
        timeout_seconds: max wall-clock seconds to wait
        skip_guids: optional iterable of message GUIDs to ignore. Used
                    to suppress self-send loopbacks: when sending to one
                    of your own Apple-ID numbers, iMessage emits two
                    watch entries — one with is_from_me=true and a
                    loopback with is_from_me=false (same GUID set, but
                    the loopback variant has its own GUID and would
                    otherwise be misread as a reply). The smoke test
                    captures both via send() + a small post-send window.

    Returns:
        Reply text as a string, or None on timeout.

    Raises:
        MessengerError if `imsg watch` fails to start or hits a
        permission error.
    """
    from_number = _normalize_phone(from_number)
    if after_timestamp is None:
        after_timestamp = time.time()
    skip_set = set(skip_guids) if skip_guids else set()

    cmd = [
        _imsg_path(),
        "watch",
        "--participants", from_number,
        "--json",
    ]

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,  # line-buffered
    )

    deadline = time.time() + timeout_seconds
    try:
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                return None

            # select on stdout fd with a small per-iteration timeout so we
            # can re-check the deadline and detect early subprocess death
            rlist, _, _ = select.select(
                [proc.stdout], [], [], min(remaining, 1.0)
            )

            if not rlist:
                if proc.poll() is not None:
                    # Subprocess exited before we got data
                    stderr = (proc.stderr.read() if proc.stderr else "") or ""
                    if "permissionDenied" in stderr or "authorization denied" in stderr:
                        raise MessengerError(_FDA_ERROR_HINT + f"\nUnderlying: {stderr}")
                    raise MessengerError(
                        f"imsg watch exited unexpectedly (code {proc.returncode}): {stderr.strip()}"
                    )
                continue

            line = proc.stdout.readline()
            if not line:
                if proc.poll() is not None:
                    return None
                continue

            line = line.strip()
            if not line:
                continue

            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                # Not a JSON message line — could be a status banner or
                # log line. Skip and keep reading.
                continue

            # Defensively try multiple field name variants (snake_case
            # per the README, camelCase as a fallback if the schema
            # changes in a future imsg release).
            is_from_me = msg.get("is_from_me")
            if is_from_me is None:
                is_from_me = msg.get("isFromMe")
            if is_from_me:
                continue

            guid = msg.get("guid")
            if guid and guid in skip_set:
                # Self-loopback or any other pre-known GUID we want to ignore.
                continue

            ts = _parse_msg_timestamp(
                msg.get("created_at")
                or msg.get("createdAt")
                or msg.get("date")
            )
            if ts is not None and ts < after_timestamp:
                continue

            text = msg.get("text")
            if not text:
                # Reactions, attachments-only, edits, etc.
                continue

            return text
    finally:
        # Always tear down the watch subprocess on every exit path.
        try:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)
        except Exception:
            pass


__all__ = ["send", "poll_replies", "MessengerError", "SendResult"]
