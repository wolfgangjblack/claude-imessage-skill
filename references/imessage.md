# iMessage transport reference

Implementation of the messenger skill for macOS. The transport module
lives at `messenger_transport.py` (in the repo root) and wraps Peter
Steinberger's [`imsg`](https://github.com/steipete/imsg) Swift CLI
(installed via Homebrew).

## Why this approach

`imsg` exposes exactly the primitives we need:
- `imsg send --to ... --text ... --service imessage --json` — send
- `imsg watch --participants ... --json` — line-delimited JSON stream
  of new chat.db events; perfect for `poll_replies`
- `imsg history --json`, `imsg chats --json` — for future read APIs

It is **not** the same tool as the third-party
[`wolfiesch/imessage-mcp`](https://github.com/wolfiesch/imessage-mcp)
gateway. They're independent projects that happen to do similar things.
The wrapper module has a clean seam: if you ever want to swap to a
different gateway, only `messenger_transport.py` needs editing.

## Safety properties of the wrapper

- **No network I/O.** Grep the module: no `urllib`, `requests`,
  `socket`, `http`, or any networking import. The only outbound is
  spawning the local `imsg` binary as a subprocess.
- **Stdlib only.** No pip installs. Audit surface = the module itself +
  `imsg` (MIT-licensed Swift, public source on GitHub).
- **No shell injection.** All subprocess args are passed as lists, never
  as shell strings. Message bodies with quotes / newlines / special
  characters are safe.
- **No persistence.** Nothing is logged or cached. The module returns
  values to the caller and that's it.
- **No background daemons.** `poll_replies` spawns one `imsg watch` per
  call and tears it down via `try/finally` on every exit path.
- **No sender spoofing.** The `sender` arg in the skill spec is a
  documented no-op on iMessage. iMessage sends always come from your
  logged-in Apple ID — the protocol does not permit spoofing.

## Prerequisites

### 1. Install imsg

```
brew install steipete/tap/imsg
```

### 2. Grant Full Disk Access to your terminal

`imsg` reads `~/Library/Messages/chat.db` to stream messages. macOS
gates this behind Full Disk Access (FDA).

1. Open System Settings → Privacy & Security → Full Disk Access
2. Click `+` and add the terminal application you launch `claude` from
   (Terminal.app, iTerm2, Warp, Ghostty, etc.)
3. **Quit and re-launch the terminal** — FDA only takes effect on a
   fresh launch. Without this you'll see:
   ```
   permissionDenied(path: ".../chat.db", underlying: authorization denied (code: 23))
   ```

### 3. Grant Automation permission for sending

Sending uses Messages.app under the hood. macOS gates app-to-app
control behind Automation permissions.

1. System Settings → Privacy & Security → Automation
2. Find your terminal application in the list
3. Toggle on `Messages` (or `Messages.app`)

If this entry doesn't exist yet, the first send attempt will trigger
the system prompt automatically — accept it.

## Quick smoke test

After granting both permissions:

```
python3 test_messenger_transport.py +15551234567
```

Replace `+15551234567` with your own phone (E.164). The script sends a
test message and waits up to 5 minutes for a reply. Reply from your
phone — the script should print `GOT REPLY: '...'` and exit 0.

## API

```python
from messenger_transport import send, poll_replies, MessengerError

# Send. Returns a SendResult dataclass with .timestamp and .skip_guids.
result = send(
    to="+15551234567",     # E.164 preferred
    body="Hello from Claude",
    sender=None,           # ignored on iMessage; accepted for API parity
)

# Wait for a reply. Returns the reply text, or None on timeout.
reply = poll_replies(
    from_number="+15551234567",
    after_timestamp=result.timestamp,    # only consider messages at/after this
    timeout_seconds=300,
    skip_guids=result.skip_guids,        # filters self-send loopbacks
)
if reply:
    print(f"User replied: {reply}")
else:
    print("No reply within timeout")
```

## How `poll_replies` works

It runs `imsg watch --participants <phone> --json` as a streaming
subprocess and reads stdout line by line. For each JSON line:

1. Skip if `is_from_me` is true (those are our own sends echoing back)
2. Skip if `guid` is in `skip_guids` (suppresses self-send loopbacks
   when sending to one of your own Apple-ID numbers — see "Self-send
   loopback" below)
3. Skip if `created_at` predates `after_timestamp` (stale message)
4. Skip if `text` is empty (reactions / attachment-only / edits)
5. Otherwise return `text` as the reply

If `timeout_seconds` elapses with no qualifying message, returns `None`
and cleanly terminates the watch subprocess.

## Self-send loopback

When you send to one of the Mac's own Apple-ID phone numbers (testing
the round-trip with your own phone, or any setup where the player and
the Mac share an iCloud account), iMessage emits TWO entries in
`imsg watch` for each send:

1. The outbound copy with `is_from_me: true`
2. A loopback copy with `is_from_me: false` and a `tel:`-prefixed
   `destination_caller_id`, arriving ~50ms after the outbound, with its
   own distinct GUID

The loopback would otherwise be misread as a "reply" and short-circuit
`poll_replies`. To handle this, `send()` polls `imsg history` for ~4
seconds after each send and captures the GUIDs of every message in that
chat with matching `text` and a fresh-enough timestamp. Those GUIDs end
up in `SendResult.skip_guids`, which you pass to
`poll_replies(skip_guids=...)` to filter the loopback out.

For sends to other people (the normal case), only one GUID gets
captured and the dedup is a no-op.

## Schema assumed by the wrapper

Per the steipete/imsg README, each `imsg watch --json` line is one JSON
object with fields:

- `id`, `chat_id`, `guid`, `reply_to_guid`, `destination_caller_id`
- `sender` — phone/email of the sender
- `is_from_me` — boolean, true for outbound
- `text` — body (may be empty for reactions/attachments-only)
- `created_at` — timestamp (numeric epoch or ISO8601 string)
- `attachments` — array of metadata
- `reactions`

The wrapper tries `is_from_me`/`isFromMe` and
`created_at`/`createdAt`/`date` defensively in case future imsg
releases change casing.

## Twilio?

The skill SKILL.md still documents the Twilio path for completeness,
but no Twilio code ships in this implementation, no Twilio creds are
read, and no Twilio package is imported. iMessage only.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `imsg not found on PATH` | `brew install steipete/tap/imsg` |
| `permissionDenied ... code: 23` | Grant FDA, then **fully quit and re-launch** the terminal |
| `imsg watch` exits immediately | Run `imsg chats --json` as a permission canary; if that fails, FDA is missing |
| Send succeeds but reply never arrives | Make sure you're replying via iMessage (not SMS). The send uses `--service imessage` so SMS replies won't flow back through the same chat |
| Multi-line / quote-heavy body fails | Shouldn't happen — args are passed as a list, no shell. If it does, file a bug. |
| `not authorized to send Apple events` | Grant Automation permission for terminal → Messages.app |
| Smoke test returns the OUTBOUND body instead of the user's reply | Self-send loopback wasn't filtered — verify `result.skip_guids` is non-empty and is being passed to `poll_replies` |

## What this transport does NOT do

- It does not list your contacts
- It does not enumerate your chats
- It does not export message history
- It does not write anything to disk
- It does not contact any network endpoint
- It does not pretend to be anyone other than your logged-in Apple ID

If you want any of those features, they belong in a separate module —
deliberately kept out of the transport layer.
