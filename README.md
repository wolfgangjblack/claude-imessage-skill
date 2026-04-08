# claude-imessage-skill

A [Claude Code](https://claude.com/claude-code) skill that lets Claude
send and receive iMessages on macOS, so an agent can notify you, ask
questions, and act on your replies while you're away from the terminal.

Built on top of Peter Steinberger's [`imsg`](https://github.com/steipete/imsg)
CLI. Stdlib only, zero network I/O, zero persistence.

## What's in here

| File | Purpose |
|---|---|
| `messenger_transport.py` | The transport — `send()` and `poll_replies()` |
| `test_messenger_transport.py` | End-to-end smoke test (sends a real message, waits for your real reply) |
| `SKILL.md` | The Claude Code skill manifest (transport-agnostic API) |
| `references/imessage.md` | Full setup, safety notes, schema, troubleshooting |

## Quick start

```sh
# 1. Install imsg
brew install steipete/tap/imsg

# 2. Grant Full Disk Access to your terminal
#    (System Settings → Privacy & Security → Full Disk Access → +)
#    Then quit and relaunch the terminal — FDA only takes effect on relaunch.

# 3. Smoke test (sends to your own phone, waits for your reply)
python3 test_messenger_transport.py +15551234567
```

When the test ping arrives on your phone, reply with anything. The
script should print `GOT REPLY: '...'` and exit 0.

See `references/imessage.md` for the full prerequisites, the Automation
permission step, and troubleshooting.

## Wiring it up to Claude Code

This skill is designed to be installed at user scope so it follows you
into every project. The recommended layout is to clone this repo and
symlink the relevant files into `~/.claude/`:

```sh
git clone https://github.com/wolfgangjblack/claude-imessage-skill.git ~/Documents/projects/claude-imessage-skill
cd ~/Documents/projects/claude-imessage-skill

# Skill manifest + reference docs
mkdir -p ~/.claude/skills/messenger
ln -s "$PWD/SKILL.md"    ~/.claude/skills/messenger/SKILL.md
ln -s "$PWD/references"  ~/.claude/skills/messenger/references

# Transport module + smoke test
mkdir -p ~/.claude/scripts
ln -s "$PWD/messenger_transport.py"      ~/.claude/scripts/messenger_transport.py
ln -s "$PWD/test_messenger_transport.py" ~/.claude/scripts/test_messenger_transport.py
```

One source of truth — edit in the repo, Claude Code sees changes
immediately.

## Public API

```python
from messenger_transport import send, poll_replies, MessengerError

result = send(
    to="+15551234567",
    body="Build finished. Want me to deploy?",
)

reply = poll_replies(
    from_number="+15551234567",
    after_timestamp=result.timestamp,
    timeout_seconds=600,
    skip_guids=result.skip_guids,   # filters self-send loopbacks
)

if reply and "yes" in reply.lower():
    deploy()
```

`send()` returns a `SendResult(timestamp, skip_guids)`. The
`skip_guids` field is required when sending to one of your own
Apple-ID phone numbers — it suppresses the iMessage self-loopback that
would otherwise be misread as your reply. For sends to other people,
it's a no-op. See `references/imessage.md` for details.

## Caveats

- **macOS only.** `imsg` reads `~/Library/Messages/chat.db`, which only
  exists on macOS.
- **The Mac must be awake** to receive iCloud-synced replies. Lid
  closed / sleep means no replies until it wakes.
- **The Claude Code session must stay alive** for `poll_replies` to
  catch the response. Use tmux/screen if you need it to survive a
  disconnect.
- **One reply per `poll_replies` call.** For multi-turn dialogue,
  call it again after each reply.
- **No sender spoofing.** iMessage sends always come from your
  logged-in Apple ID; the `sender` arg is a documented no-op.

## License

MIT — see [LICENSE](LICENSE).
