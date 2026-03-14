# hermes-imessage

iMessage platform adapter for [Hermes Agent](https://github.com/NousResearch/hermes-agent). Talk to Hermes through Apple Messages on macOS, with optional typing indicators and read receipts via imsg-plus.

Tested with Hermes Agent v0.2.0.

---

## Features

- Full Hermes Agent over iMessage: tools, skills, memory, cron jobs
- Typing indicators while Hermes is thinking (requires imsg-plus)
- Read receipts on incoming messages (requires imsg-plus)
- Send and receive images, videos, audio, documents
- Tapback reactions (love, like, laugh, etc.)
- Allowlist-based group chat support with proper chat_id routing
- Echo suppression to prevent reply loops from Messages.app sync
- Automatic RPC reconnection with backoff
- Markdown stripping so agent output reads naturally in iMessage

### Core vs Plus

| Feature | `imsg` (core) | `imsg-plus` |
|---------|:---:|:---:|
| Send/receive messages | Yes | |
| Attachments | Yes | |
| Tapback reactions | Yes | |
| Group chats | Yes | |
| Typing indicators | | Yes |
| Read receipts | | Yes |

`imsg` is a public Homebrew formula. `imsg-plus` requires SIP disabled and dylib injection into Messages.app; it's optional and everything works without it.

---

## Prerequisites

- **macOS** with Messages.app signed in to an Apple ID
- **Hermes Agent** v0.2.0+ installed at `~/hermes-agent`
- **imsg CLI**: `brew install steipete/tap/imsg`
- **Terminal permissions**:
  - Full Disk Access (System Settings > Privacy & Security > Full Disk Access > add your terminal)
  - Automation permission for Messages.app (granted on first use)

### Optional: imsg-plus

For typing indicators and read receipts, you need imsg-plus. It injects a dylib into Messages.app to access private APIs.

**Requirements:**
- SIP disabled (`csrutil disable` from Recovery Mode)
- Build imsg-plus from source (not publicly distributed)

If imsg-plus is not installed, everything else works. The adapter logs a warning at startup and silently skips typing/read receipt calls.

---

## Installation

### 1. Install imsg

```bash
brew install steipete/tap/imsg

# Verify it works
imsg chats --limit 5
```

If you get a permission error, grant Full Disk Access to your terminal app.

### 2. Install the adapter

```bash
curl -sL https://raw.githubusercontent.com/philadelphiaappliedintelligence/hermes-imessage/main/install.sh | bash
```

If Hermes is not at `~/hermes-agent`, pass the path:

```bash
curl -sL https://raw.githubusercontent.com/philadelphiaappliedintelligence/hermes-imessage/main/install.sh | bash -s -- /path/to/hermes
```

The installer downloads the adapter and test files from this repo, then wires iMessage into 8 Hermes integration points (toolsets, cron, send_message, CLI status, etc.) using inline edits. It's idempotent and safe to re-run after updating Hermes.

### 3. Configure environment

Add to `~/.hermes/.env`:

```bash
# Required
IMESSAGE_ENABLED=true

# Recommended: restrict who can talk to your agent
IMESSAGE_ALLOWED_USERS=+15551234567,user@icloud.com

# Optional: default delivery target for cron jobs
IMESSAGE_HOME_CHANNEL=+15551234567

# Optional: override CLI paths
# IMESSAGE_CLI_PATH=/usr/local/bin/imsg
# IMESSAGE_PLUS_CLI_PATH=/usr/local/bin/imsg-plus

# Optional: override Messages database path
# IMESSAGE_DB_PATH=~/Library/Messages/chat.db

# Optional: iMessage service (imessage | sms | auto, default: auto)
# IMESSAGE_SERVICE=auto

# Optional: allow group chats (comma-separated chat IDs, or * for all)
# IMESSAGE_GROUP_ALLOWED=*
```

Or use the interactive setup:

```bash
hermes gateway setup
# Select "iMessage" from the menu
```

### 4. Start the gateway

```bash
hermes gateway
```

You should see:

```
iMessage adapter initialized: cli=imsg db=~/Library/Messages/chat.db service=auto
iMessage: imsg-plus available at /usr/local/bin/imsg-plus (typing + read receipts enabled)
iMessage: connected, watching for messages
```

Text your Mac's phone number or Apple ID email and Hermes will respond.

---

## Updating Hermes

After updating Hermes Agent, re-run the installer:

```bash
curl -sL https://raw.githubusercontent.com/philadelphiaappliedintelligence/hermes-imessage/main/install.sh | bash
```

The installer skips integration points that are already present and only applies missing ones.

---

## Feature Details

### Attachments

Send files to Hermes and it can see and process them. Hermes can send files back by including `MEDIA:/path/to/file` in its output.

Supported formats: `.jpg`, `.png`, `.heic`, `.gif`, `.webp`, `.mp4`, `.mov`, `.mp3`, `.m4a`, `.ogg`, `.pdf`

### Typing Indicators (imsg-plus)

When Hermes is processing your message, the other person sees the typing bubble. The adapter overrides the base `_keep_typing` method because iMessage typing indicators persist until explicitly stopped (unlike Telegram/Discord where they auto-expire). It sends one "typing on" at the start, then "typing off" when the response is ready.

Only works for DMs since imsg-plus uses per-handle targeting.

### Read Receipts (imsg-plus)

Incoming messages are marked as read immediately when received. Also DM-only.

### Tapback Reactions

The adapter exposes `send_reaction(chat_id, reaction)` for programmatic tapback reactions. Available reactions: `love`, `like`, `dislike`, `laugh`, `emphasis`, `question`.

### Cron Job Delivery

Schedule messages to be delivered via iMessage:

```
Schedule a daily weather briefing at 8am, deliver to imessage
```

Or target a specific contact:

```
Schedule a reminder, deliver to imessage:+15551234567
```

### Cross-Platform Messaging

From any platform (Telegram, Discord, CLI), send to iMessage:

```
Send "dinner at 7?" to imessage:+15551234567
```

### Group Chats

Group chats are disabled by default. Enable with:

```bash
# Allow specific groups
IMESSAGE_GROUP_ALLOWED=42,99

# Allow all groups
IMESSAGE_GROUP_ALLOWED=*
```

Group chat IDs are numeric. Check the gateway logs to find yours.

---

## Environment Variables Reference

| Variable | Required | Default | Description |
|----------|:---:|---------|-------------|
| `IMESSAGE_ENABLED` | Yes | `false` | Enable the iMessage adapter |
| `IMESSAGE_ALLOWED_USERS` | No | (deny all) | Comma-separated phone/email handles allowed to interact |
| `IMESSAGE_ALLOW_ALL_USERS` | No | `false` | Allow all users (bypasses allowlist) |
| `IMESSAGE_HOME_CHANNEL` | No | | Default phone/email for cron delivery |
| `IMESSAGE_HOME_CHANNEL_NAME` | No | `Home` | Display name for the home channel |
| `IMESSAGE_CLI_PATH` | No | `imsg` | Path to imsg binary |
| `IMESSAGE_PLUS_CLI_PATH` | No | `/usr/local/bin/imsg-plus` | Path to imsg-plus binary |
| `IMESSAGE_DB_PATH` | No | `~/Library/Messages/chat.db` | Path to Messages database |
| `IMESSAGE_SERVICE` | No | `auto` | Service type: `imessage`, `sms`, or `auto` |
| `IMESSAGE_GROUP_ALLOWED` | No | (none) | Comma-separated group chat IDs, or `*` for all |

---

## Troubleshooting

| Problem | Solution |
|---------|----------|
| **"imsg CLI not found"** | Run `brew install steipete/tap/imsg` and verify with `which imsg` |
| **"Full Disk Access required"** | System Settings > Privacy & Security > Full Disk Access > add your terminal |
| **No messages received** | Check that `IMESSAGE_ALLOWED_USERS` includes the sender's phone/email |
| **Gateway crash loop after reboot** | Stale PID lock file. Delete `~/.hermes/gateway.pid` and restart. |
| **Typing indicators not working** | Verify imsg-plus is installed: `which imsg-plus`. Only works for DMs. |
| **Group messages ignored** | Set `IMESSAGE_GROUP_ALLOWED=*` or list specific group IDs |
| **"Automation permission" dialog** | Click Allow. macOS needs permission for terminal to control Messages.app. |
| **Attachments fail in groups** | Fixed in this version. Make sure you're using the latest `imessage.py`. |

---

## Manual Integration

If the installer's inline edits fail against a newer Hermes version, you can add the integration points by hand. Each one is small; grep for `signal` or `email` in each file to see the pattern.

<details>
<summary>Click to expand manual integration guide</summary>

### 1. `agent/prompt_builder.py`

Add to `PLATFORM_HINTS` dict:

```python
"imessage": (
    "You are on iMessage (Apple Messages). "
    "Do not use markdown — iMessage does not render bold, italic, "
    "code blocks, or headers. Keep messages plain text. "
    "You can send media files natively: include MEDIA:/absolute/path/to/file "
    "in your response. Images (.jpg, .png, .heic) appear as photos, "
    "videos (.mp4, .mov) play inline, and other files arrive as attachments."
),
```

### 2. `toolsets.py`

Add toolset and include it in gateway:

```python
"hermes-imessage": {
    "description": "iMessage bot toolset - Apple Messages integration (macOS only)",
    "tools": _HERMES_CORE_TOOLS,
    "includes": []
},
```

Add `"hermes-imessage"` to `"hermes-gateway"` includes list.

### 3. `cron/scheduler.py`

Add to `platform_map` in `_deliver_result()`:

```python
"imessage": Platform.IMESSAGE,
```

### 4. `tools/send_message_tool.py`

Add to `platform_map` in `_handle_send()`:

```python
"imessage": Platform.IMESSAGE,
```

Add routing in `_send_to_platform()`:

```python
elif platform == Platform.IMESSAGE:
    return await _send_imessage(pconfig.extra, chat_id, message)
```

Add the `_send_imessage()` function (see the adapter source for the full implementation).

### 5. `gateway/channel_directory.py`

Add `"imessage"` to the session-based discovery loop:

```python
for plat_name in ("telegram", "whatsapp", "signal", "email", "imessage"):
```

### 6. `hermes_cli/status.py`

Add to the platforms dict:

```python
"iMessage": ("IMESSAGE_ENABLED", "IMESSAGE_HOME_CHANNEL"),
```

### 7. `hermes_cli/gateway.py`

Add iMessage entry to `_PLATFORMS` list and `_platform_status()`.

### 8. `tools/cronjob_tools.py`

Add `'imessage'` to the deliver parameter description.

</details>

---

## Running Tests

```bash
cd ~/hermes-agent
python -m pytest tests/gateway/test_imessage.py -v
```

38 tests covering platform enum, config loading, adapter init, helper functions, echo suppression, phone redaction, authorization, send message routing, channel directory, toolset registration, platform hints, and cron delivery.

---

## How It Works

The adapter relies on two CLI tools:

- **`imsg`** (public, Homebrew) handles core messaging via JSON-RPC 2.0. Inbound messages arrive via `imsg rpc` over stdin/stdout streaming. Outbound messages use `imsg send`. Reactions use `imsg react`.

- **`imsg-plus`** (optional, requires SIP disabled) injects a dylib into Messages.app to access private `IMDaemonProtocol` APIs for typing indicators (`IMChat.setLocalTypingIndicatorShowing`) and read receipts (`IMChat.markAllMessagesAsRead`).

The adapter spawns `imsg rpc` as a subprocess, subscribes to `watch.subscribe`, and processes JSON-RPC notifications for incoming messages. It handles echo suppression to prevent reply loops from Messages.app sync, redacts phone numbers and emails in logs, and reconnects automatically with backoff.

---

## Security

- **Deny by default**: without `IMESSAGE_ALLOWED_USERS` or `IMESSAGE_ALLOW_ALL_USERS=true`, all messages are rejected
- **Phone/email redaction**: handles are masked in all log output (e.g., `+155****4567`)
- **No credentials stored**: authentication is handled by Messages.app's Apple ID session
- **Group chats disabled by default**: must be explicitly allowed via `IMESSAGE_GROUP_ALLOWED`
- **imsg-plus requires SIP disabled**: understand the security implications before disabling SIP on a production machine

---

## License

MIT, same as Hermes Agent.
