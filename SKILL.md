---
name: messenger
description: Send and receive messages to/from the user via iMessage or WhatsApp so Claude Code can notify the user, ask questions, and get responses mid-task without requiring terminal presence. Use this skill when the user wants to be texted, messaged, or notified during long tasks, when Claude needs user input and the user isn't at their computer, when building NPC or game character messaging (like an in-game character sending real-world messages), or when the user says anything like "text me", "message me", "send me a WhatsApp", "let me know when done", "I want to reply by text", or "have the NPC message me". Also use for the MazeWorld/Gastown NPC messenger extension.
---

# Messenger Skill

Send and receive messages between Claude Code and the user (or game NPCs) via iMessage or WhatsApp.

## Transport Options

| Transport | Cost | Setup | Two-way | Best for |
|---|---|---|---|---|
| iMessage (AppleScript) | Free | None | Yes (DB poll) | Mac users, personal use |
| Twilio SMS | ~$0.01/msg | Account + number | Yes (webhook) | Reliable, cross-platform |
| Twilio WhatsApp | Free sandbox | Account | Yes (webhook) | WhatsApp preference |

**Recommendation**: Start with iMessage if on macOS. Graduate to Twilio if you need reliability, WhatsApp, or non-Mac.

→ See `references/imessage.md` for iMessage setup
→ See `references/twilio.md` for Twilio/WhatsApp setup

---

## Core API (transport-agnostic)

Whichever transport you configure, the interface Claude Code uses is the same:

```python
# messenger.py — drop in project root or ~/.claude/scripts/

from messenger_transport import send, poll_replies

# Send a message
send(
    to="+1XXXXXXXXXX",           # recipient phone number
    body="Build finished. 3 errors found. Want me to fix them?",
    sender="Claude Code"         # display name (iMessage) or Twilio from-number
)

# Poll for a reply (blocking, with timeout)
reply = poll_replies(
    from_number="+1XXXXXXXXXX",
    after_timestamp=<send_time>,
    timeout_seconds=300          # wait up to 5 min for response
)

if reply:
    print(f"User replied: {reply}")
else:
    print("No reply received, proceeding with defaults")
```

---

## NPC Messenger Extension (MazeWorld / Gastown)

NPCs send real messages by passing a `sender` identity. The mayor, merchants, or any character can appear to text you directly.

```python
# In your MazeWorld NPC system
from messenger_transport import send, poll_replies

class NPCMessenger:
    def __init__(self, npc_name: str, npc_number: str = None):
        self.npc_name = npc_name
        # If using Twilio: buy a number per NPC, or use one number with sender name in body
        # If using iMessage: sender name shows as contact alias
        self.npc_number = npc_number or TWILIO_FROM_NUMBER

    def send_mail(self, to: str, message: str):
        """Forward NPC mail to player's real phone."""
        body = f"[{self.npc_name}]: {message}"
        send(to=to, body=body, sender=self.npc_number)

    def await_reply(self, from_player: str, timeout: int = 600) -> str | None:
        """Wait for player response and return it."""
        return poll_replies(from_number=from_player, timeout_seconds=timeout)


# Usage in game logic
mayor = NPCMessenger("Mayor of Gastown")
mayor.send_mail(
    to=PLAYER_PHONE,
    message="The eastern gate has been breached. Do you want us to evacuate or hold position?"
)
response = mayor.await_reply(from_player=PLAYER_PHONE, timeout=300)
# Feed `response` back into NPC dialogue/decision tree
```

### Routing player replies back to the correct NPC

If multiple NPCs are active simultaneously, prefix their identity so you can route:

```python
# Option A: Parse NPC name from reply (player writes "@Mayor yes")
# Option B: Use a different Twilio number per major NPC (buy 2-3 numbers)
# Option C: Use a simple state machine — only one NPC awaits reply at a time
```

---

## Claude Code Usage Pattern

During a long agentic task, Claude Code can pause and text you:

```python
# Example: Claude pauses mid-refactor to ask a question
send(PLAYER_PHONE, "I found 2 approaches to fix the registry bug. "
     "Reply '1' for safe refactor (2h) or '2' for full rewrite (5h).")
choice = poll_replies(PLAYER_PHONE, timeout_seconds=600)

if choice and "2" in choice:
    run_full_rewrite()
else:
    run_safe_refactor()  # default if no reply
```

---

## Full Implementation

Read the relevant reference file for your transport:

- **iMessage on macOS**: `references/imessage.md`
- **Twilio SMS or WhatsApp**: `references/twilio.md`
