#!/bin/bash
#
# hermes-imessage installer
#
# Usage:
#   curl -sL https://raw.githubusercontent.com/evnkm/hermes-imessage/main/install.sh | bash
#   curl -sL https://raw.githubusercontent.com/evnkm/hermes-imessage/main/install.sh | bash -s -- ~/hermes-agent
#

set -euo pipefail

REPO="philadelphiaappliedintelligence/hermes-imessage"
BRANCH="main"
RAW="https://raw.githubusercontent.com/$REPO/$BRANCH"
HERMES_DIR="${1:-$HOME/hermes-agent}"

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
CYAN='\033[0;36m'
DIM='\033[2m'
NC='\033[0m'

info()  { echo -e "${CYAN}ℹ${NC}  $*"; }
ok()    { echo -e "${GREEN}✓${NC}  $*"; }
warn()  { echo -e "${YELLOW}⚠${NC}  $*"; }
fail()  { echo -e "${RED}✗${NC}  $*"; exit 1; }
step()  { echo -e "\n${CYAN}──${NC} $* ${CYAN}──${NC}"; }

echo
echo -e "${CYAN}┌────────────────────────────────────────────┐${NC}"
echo -e "${CYAN}│  hermes-imessage installer                  │${NC}"
echo -e "${CYAN}│  iMessage adapter for Hermes Agent          │${NC}"
echo -e "${CYAN}└────────────────────────────────────────────┘${NC}"

# ── Validate ──────────────────────────────────────────────

step "Checking prerequisites"

[ "$(uname)" = "Darwin" ] || fail "macOS required (detected: $(uname))"

[ -d "$HERMES_DIR" ] || fail "Hermes not found at $HERMES_DIR — pass your install path: curl ... | bash -s -- /path/to/hermes"
[ -f "$HERMES_DIR/gateway/platforms/base.py" ] || fail "$HERMES_DIR doesn't look like a Hermes install (missing gateway/platforms/base.py)"

ok "Hermes found: $HERMES_DIR"

if command -v imsg &>/dev/null; then
    ok "imsg CLI: $(which imsg)"
else
    warn "imsg not found — install: brew install steipete/tap/imsg"
fi

if command -v imsg-plus &>/dev/null; then
    ok "imsg-plus: $(which imsg-plus)"
else
    info "imsg-plus not found (optional — typing indicators and read receipts won't work)"
fi

# ── Download adapter + tests ─────────────────────────────

step "Downloading adapter"

curl -sfL "$RAW/gateway/platforms/imessage.py" -o "$HERMES_DIR/gateway/platforms/imessage.py" \
    || fail "Failed to download imessage.py"
ok "gateway/platforms/imessage.py"

curl -sfL "$RAW/tests/gateway/test_imessage.py" -o "$HERMES_DIR/tests/gateway/test_imessage.py" \
    || fail "Failed to download test_imessage.py"
ok "tests/gateway/test_imessage.py"

# ── Apply integration edits ──────────────────────────────

step "Wiring into Hermes"

cd "$HERMES_DIR"
CHANGES=0
SKIPPED=0

apply() {
    # apply <file> <marker> <description> <sed_command_or_function>
    local file="$1" marker="$2" desc="$3"
    shift 3
    if grep -q "$marker" "$file" 2>/dev/null; then
        echo -e "  ${DIM}skip${NC}  $desc (already present)"
        ((SKIPPED++)) || true
        return
    fi
    "$@"
    if grep -q "$marker" "$file" 2>/dev/null; then
        ok "$desc"
        ((CHANGES++)) || true
    else
        warn "$desc — edit may not have applied, check manually"
    fi
}

# 1. Platform hint (prompt_builder.py)
_add_prompt_hint() {
    python3 -c "
import re
path = 'agent/prompt_builder.py'
with open(path) as f: src = f.read()
hint = '''    \"imessage\": (
        \"You are on iMessage (Apple Messages). \"
        \"Do not use markdown — iMessage does not render bold, italic, \"
        \"code blocks, or headers. Keep messages plain text. \"
        \"You can send media files natively: include MEDIA:/absolute/path/to/file \"
        \"in your response. Images (.jpg, .png, .heic) appear as photos, \"
        \"videos (.mp4, .mov) play inline, and other files arrive as attachments.\"
    ),'''
src = src.replace('    \"email\": (', hint + '\n    \"email\": (')
with open(path, 'w') as f: f.write(src)
"
}
apply agent/prompt_builder.py '"imessage"' "Platform hint (prompt_builder.py)" _add_prompt_hint

# 2. Toolset (toolsets.py)
_add_toolset() {
    python3 -c "
path = 'toolsets.py'
with open(path) as f: src = f.read()
toolset = '''
    \"hermes-imessage\": {
        \"description\": \"iMessage bot toolset - Apple Messages integration (macOS only)\",
        \"tools\": _HERMES_CORE_TOOLS,
        \"includes\": []
    },
'''
src = src.replace('    \"hermes-gateway\":', toolset + '\n    \"hermes-gateway\":')
src = src.replace(
    '\"hermes-homeassistant\", \"hermes-email\"]',
    '\"hermes-homeassistant\", \"hermes-email\", \"hermes-imessage\"]'
)
with open(path, 'w') as f: f.write(src)
"
}
apply toolsets.py '"hermes-imessage"' "Toolset (toolsets.py)" _add_toolset

# 3. Cron delivery (cron/scheduler.py)
_add_cron() {
    sed -i '' 's/"email": Platform.EMAIL,/"email": Platform.EMAIL,\n        "imessage": Platform.IMESSAGE,/' cron/scheduler.py
}
apply cron/scheduler.py '"imessage": Platform.IMESSAGE' "Cron delivery (cron/scheduler.py)" _add_cron

# 4. Send message tool (tools/send_message_tool.py)
_add_send_tool() {
    python3 -c "
import os
path = 'tools/send_message_tool.py'
with open(path) as f: src = f.read()

# Add to platform_map in _handle_send
src = src.replace(
    '\"email\": Platform.EMAIL,\n    }\n    platform = platform_map.get(platform_name)',
    '\"email\": Platform.EMAIL,\n        \"imessage\": Platform.IMESSAGE,\n    }\n    platform = platform_map.get(platform_name)'
)

# Add routing in _send_to_platform
src = src.replace(
    'return await _send_email(pconfig.extra, chat_id, message)\n    return {\"error\"',
    'return await _send_email(pconfig.extra, chat_id, message)\n    elif platform == Platform.IMESSAGE:\n        return await _send_imessage(pconfig.extra, chat_id, message)\n    return {\"error\"'
)

# Add imessage example to schema description
src = src.replace(
    \"signal:+15551234567'\",
    \"signal:+15551234567', 'imessage:+15551234567'\"
)

# Add _send_imessage function before _check_send_message
func = '''
async def _send_imessage(extra, chat_id, message):
    \"\"\"Send via imsg CLI (one-shot, no persistent connection needed).\"\"\"
    import asyncio
    import shutil

    cli_path = extra.get(\"cli_path\", os.getenv(\"IMESSAGE_CLI_PATH\", \"imsg\"))
    if not shutil.which(cli_path):
        return {\"error\": f\"imsg CLI not found at '{cli_path}'. Install: brew install steipete/tap/imsg\"}

    service = extra.get(\"service\", os.getenv(\"IMESSAGE_SERVICE\", \"auto\"))
    args = [cli_path, \"send\", \"--text\", message, \"--service\", service]

    if chat_id.startswith(\"chat_id:\"):
        args.extend([\"--chat-id\", chat_id[8:]])
    elif chat_id.startswith(\"chat_guid:\"):
        args.extend([\"--chat-guid\", chat_id[10:]])
    elif chat_id.startswith(\"chat_identifier:\"):
        args.extend([\"--chat-identifier\", chat_id[16:]])
    else:
        args.extend([\"--to\", chat_id])

    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=30.0)
        if proc.returncode == 0:
            return {\"success\": True, \"platform\": \"imessage\", \"chat_id\": chat_id}
        else:
            error = stderr.decode(errors=\"replace\").strip()
            return {\"error\": f\"imsg send failed: {error or 'unknown error'}\"}
    except asyncio.TimeoutError:
        return {\"error\": \"imsg send timed out (30s)\"}
    except Exception as e:
        return {\"error\": f\"iMessage send failed: {e}\"}

'''
src = src.replace('\ndef _check_send_message', func + '\ndef _check_send_message')

with open(path, 'w') as f: f.write(src)
"
}
apply tools/send_message_tool.py '_send_imessage' "Send message tool (tools/send_message_tool.py)" _add_send_tool

# 5. Channel directory (gateway/channel_directory.py)
_add_channel_dir() {
    sed -i '' 's/"telegram", "whatsapp", "signal", "email"/"telegram", "whatsapp", "signal", "email", "imessage"/' gateway/channel_directory.py
}
apply gateway/channel_directory.py '"imessage"' "Channel directory (gateway/channel_directory.py)" _add_channel_dir

# 6. Status display (hermes_cli/status.py)
_add_status() {
    sed -i '' 's/"Email": ("EMAIL_ADDRESS", "EMAIL_HOME_ADDRESS"),/"Email": ("EMAIL_ADDRESS", "EMAIL_HOME_ADDRESS"),\n        "iMessage": ("IMESSAGE_ENABLED", "IMESSAGE_HOME_CHANNEL"),/' hermes_cli/status.py
}
apply hermes_cli/status.py '"iMessage"' "Status display (hermes_cli/status.py)" _add_status

# 7. Gateway setup wizard (hermes_cli/gateway.py)
_add_gateway_setup() {
    python3 -c "
path = 'hermes_cli/gateway.py'
with open(path) as f: src = f.read()

entry = '''    {
        \"key\": \"imessage\",
        \"label\": \"iMessage\",
        \"emoji\": \"\U0001f4ac\",
        \"token_var\": \"IMESSAGE_ENABLED\",
        \"setup_instructions\": [
            \"1. Requires macOS with Messages.app signed in to an Apple ID\",
            \"2. Install the imsg CLI: brew install steipete/tap/imsg\",
            \"3. Grant Full Disk Access to your terminal (System Settings → Privacy → Full Disk Access)\",
            \"4. Grant Automation permission when prompted (terminal → Messages.app)\",
            \"5. Optional: install imsg-plus for typing indicators and read receipts\",
        ],
        \"vars\": [
            {\"name\": \"IMESSAGE_ENABLED\", \"prompt\": \"Enable iMessage? (true/false)\", \"password\": False,
             \"help\": \"Set to 'true' to enable the iMessage adapter.\"},
            {\"name\": \"IMESSAGE_ALLOWED_USERS\", \"prompt\": \"Allowed phone/email handles (comma-separated)\", \"password\": False,
             \"is_allowlist\": True,
             \"help\": \"Phone numbers or Apple IDs that can interact with the bot.\"},
            {\"name\": \"IMESSAGE_HOME_CHANNEL\", \"prompt\": \"Home channel (phone/email for cron delivery, or empty)\", \"password\": False,
             \"help\": \"The phone number or email to use as the default delivery target.\"},
        ],
    },
'''
# Insert before the closing bracket of _PLATFORMS
src = src.replace('\n]\n\n\ndef _platform_status', '\n' + entry + ']\n\n\ndef _platform_status')

# Add imessage status check
status_check = '''    if platform.get(\"key\") == \"imessage\":
        if val and val.lower() in (\"true\", \"1\", \"yes\"):
            import shutil
            if shutil.which(os.getenv(\"IMESSAGE_CLI_PATH\", \"imsg\")):
                return \"configured + imsg found\"
            return \"enabled, imsg CLI not found\"
        return \"not configured\"
'''
src = src.replace('    if val:\n        return \"configured\"', status_check + '    if val:\n        return \"configured\"')

with open(path, 'w') as f: f.write(src)
"
}
apply hermes_cli/gateway.py '"imessage"' "Gateway setup wizard (hermes_cli/gateway.py)" _add_gateway_setup

# 8. Cronjob tools (tools/cronjob_tools.py)
_add_cronjob() {
    sed -i '' "s/'signal', or 'platform:chat_id'/'signal', 'imessage', or 'platform:chat_id'/" tools/cronjob_tools.py
    sed -i '' 's/"signal": Send to Signal home channel/"signal": Send to Signal home channel\n                 - "imessage": Send to iMessage home channel/' tools/cronjob_tools.py
}
apply tools/cronjob_tools.py '"imessage"' "Cronjob tools (tools/cronjob_tools.py)" _add_cronjob

# ── Summary ──────────────────────────────────────────────

step "Done"

if [ "$CHANGES" -gt 0 ] || [ "$SKIPPED" -gt 0 ]; then
    echo -e "  ${GREEN}$CHANGES${NC} integration points applied, ${DIM}$SKIPPED${NC} already present"
fi

echo
echo -e "  ${CYAN}Next steps:${NC}"
echo
echo "  1. Add to ~/.hermes/.env:"
echo -e "     ${GREEN}IMESSAGE_ENABLED=true${NC}"
echo -e "     ${GREEN}IMESSAGE_ALLOWED_USERS=+15551234567${NC}"
echo
echo "  2. Restart the gateway:"
echo -e "     ${GREEN}hermes gateway restart${NC}"
echo
echo "  3. Text your Mac — Hermes will respond."
echo
echo -e "  ${DIM}Docs: https://github.com/$REPO${NC}"
echo
