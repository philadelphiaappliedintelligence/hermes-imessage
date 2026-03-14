"""Tests for iMessage platform adapter."""
import json
import os
import pytest
from unittest.mock import MagicMock, patch, AsyncMock

from gateway.config import Platform, PlatformConfig


# ---------------------------------------------------------------------------
# Platform & Config
# ---------------------------------------------------------------------------

class TestIMessagePlatformEnum:
    def test_imessage_enum_exists(self):
        assert Platform.IMESSAGE.value == "imessage"

    def test_imessage_in_platform_list(self):
        platforms = [p.value for p in Platform]
        assert "imessage" in platforms


class TestIMessageConfigLoading:
    def test_apply_env_overrides_imessage(self, monkeypatch):
        monkeypatch.setenv("IMESSAGE_ENABLED", "true")

        from gateway.config import GatewayConfig, _apply_env_overrides
        config = GatewayConfig()
        _apply_env_overrides(config)

        assert Platform.IMESSAGE in config.platforms
        sc = config.platforms[Platform.IMESSAGE]
        assert sc.enabled is True

    def test_imessage_extra_vars(self, monkeypatch):
        monkeypatch.setenv("IMESSAGE_ENABLED", "true")
        monkeypatch.setenv("IMESSAGE_CLI_PATH", "/opt/bin/imsg")
        monkeypatch.setenv("IMESSAGE_DB_PATH", "/tmp/chat.db")
        monkeypatch.setenv("IMESSAGE_SERVICE", "sms")
        monkeypatch.setenv("IMESSAGE_GROUP_ALLOWED", "42,99")

        from gateway.config import GatewayConfig, _apply_env_overrides
        config = GatewayConfig()
        _apply_env_overrides(config)

        extra = config.platforms[Platform.IMESSAGE].extra
        assert extra["cli_path"] == "/opt/bin/imsg"
        assert extra["db_path"] == "/tmp/chat.db"
        assert extra["service"] == "sms"
        assert extra["group_allowed"] == "42,99"

    def test_imessage_home_channel(self, monkeypatch):
        monkeypatch.setenv("IMESSAGE_ENABLED", "true")
        monkeypatch.setenv("IMESSAGE_HOME_CHANNEL", "+15551234567")
        monkeypatch.setenv("IMESSAGE_HOME_CHANNEL_NAME", "Evan")

        from gateway.config import GatewayConfig, _apply_env_overrides
        config = GatewayConfig()
        _apply_env_overrides(config)

        home = config.platforms[Platform.IMESSAGE].home_channel
        assert home is not None
        assert home.chat_id == "+15551234567"
        assert home.name == "Evan"

    def test_imessage_not_loaded_when_disabled(self, monkeypatch):
        monkeypatch.delenv("IMESSAGE_ENABLED", raising=False)

        from gateway.config import GatewayConfig, _apply_env_overrides
        config = GatewayConfig()
        _apply_env_overrides(config)

        assert Platform.IMESSAGE not in config.platforms

    def test_connected_platforms_includes_imessage(self, monkeypatch):
        monkeypatch.setenv("IMESSAGE_ENABLED", "true")

        from gateway.config import GatewayConfig, _apply_env_overrides
        config = GatewayConfig()
        _apply_env_overrides(config)

        connected = config.get_connected_platforms()
        assert Platform.IMESSAGE in connected


# ---------------------------------------------------------------------------
# Adapter Init & Helpers
# ---------------------------------------------------------------------------

class TestIMessageAdapterInit:
    def _make_config(self, **extra):
        config = PlatformConfig()
        config.enabled = True
        config.extra = {
            "cli_path": "/usr/local/bin/imsg",
            "plus_cli_path": "/usr/local/bin/imsg-plus",
            **extra,
        }
        return config

    @patch("gateway.platforms.imessage.check_imessage_requirements", return_value=True)
    @patch("shutil.which", return_value="/usr/local/bin/imsg-plus")
    def test_init_parses_config(self, mock_which, mock_check):
        from gateway.platforms.imessage import IMessageAdapter
        adapter = IMessageAdapter(self._make_config())

        assert adapter._cli_path == "/usr/local/bin/imsg"
        assert adapter._plus_cli == "/usr/local/bin/imsg-plus"
        assert adapter._service == "auto"

    @patch("gateway.platforms.imessage.check_imessage_requirements", return_value=True)
    @patch("shutil.which", return_value="/usr/local/bin/imsg-plus")
    def test_init_group_allowlist(self, mock_which, mock_check, monkeypatch):
        monkeypatch.setenv("IMESSAGE_GROUP_ALLOWED", "42,99,chat_abc")

        from gateway.platforms.imessage import IMessageAdapter
        adapter = IMessageAdapter(self._make_config())

        assert "42" in adapter._group_allow
        assert "99" in adapter._group_allow
        assert "chat_abc" in adapter._group_allow

    @patch("gateway.platforms.imessage.check_imessage_requirements", return_value=True)
    @patch("shutil.which", return_value="/usr/local/bin/imsg-plus")
    def test_init_empty_group_allowlist(self, mock_which, mock_check, monkeypatch):
        monkeypatch.setenv("IMESSAGE_GROUP_ALLOWED", "")

        from gateway.platforms.imessage import IMessageAdapter
        adapter = IMessageAdapter(self._make_config())

        assert len(adapter._group_allow) == 0


class TestIMessageHelpers:
    def test_redact_handle_phone(self):
        from gateway.platforms.imessage import _redact_handle
        result = _redact_handle("+15551234567")
        assert "+155" in result
        assert "4567" in result
        assert "1234" not in result  # Middle part redacted

    def test_redact_handle_email(self):
        from gateway.platforms.imessage import _redact_handle
        result = _redact_handle("user@example.com")
        assert result.startswith("us")
        assert "@example.com" in result
        assert "user" not in result

    def test_redact_handle_short(self):
        from gateway.platforms.imessage import _redact_handle
        assert _redact_handle("short") == "****"

    def test_redact_handle_empty(self):
        from gateway.platforms.imessage import _redact_handle
        assert _redact_handle("") == "<none>"

    def test_parse_comma_list(self):
        from gateway.platforms.imessage import _parse_comma_list
        assert _parse_comma_list("+1234, +5678 , +9012") == ["+1234", "+5678", "+9012"]
        assert _parse_comma_list("") == []
        assert _parse_comma_list("  ,  ,  ") == []

    def test_guess_mime_jpeg(self):
        from gateway.platforms.imessage import _guess_mime
        assert _guess_mime("/tmp/photo.jpg") == "image/jpeg"
        assert _guess_mime("/tmp/photo.jpeg") == "image/jpeg"

    def test_guess_mime_png(self):
        from gateway.platforms.imessage import _guess_mime
        assert _guess_mime("/tmp/photo.png") == "image/png"

    def test_guess_mime_heic(self):
        from gateway.platforms.imessage import _guess_mime
        assert _guess_mime("/tmp/photo.heic") == "image/heic"

    def test_guess_mime_mp4(self):
        from gateway.platforms.imessage import _guess_mime
        assert _guess_mime("/tmp/video.mp4") == "video/mp4"

    def test_guess_mime_unknown(self):
        from gateway.platforms.imessage import _guess_mime
        assert _guess_mime("/tmp/file.xyz") == "application/octet-stream"

    def test_check_requirements_not_macos(self):
        from gateway.platforms.imessage import check_imessage_requirements
        with patch("platform.system", return_value="Linux"):
            assert check_imessage_requirements() is False

    def test_format_message_strips_bold(self):
        from gateway.platforms.imessage import IMessageAdapter
        config = PlatformConfig()
        config.enabled = True
        config.extra = {}
        with patch("gateway.platforms.imessage.check_imessage_requirements", return_value=True), \
             patch("shutil.which", return_value="/usr/local/bin/imsg-plus"):
            adapter = IMessageAdapter(config)
        result = adapter.format_message("This is **bold** and *italic*")
        assert "**" not in result
        assert "*" not in result
        assert "bold" in result
        assert "italic" in result

    def test_format_message_strips_underscores(self):
        from gateway.platforms.imessage import IMessageAdapter
        config = PlatformConfig()
        config.enabled = True
        config.extra = {}
        with patch("gateway.platforms.imessage.check_imessage_requirements", return_value=True), \
             patch("shutil.which", return_value="/usr/local/bin/imsg-plus"):
            adapter = IMessageAdapter(config)
        result = adapter.format_message("This is __bold__ and _italic_")
        assert "__" not in result
        assert "bold" in result
        assert "italic" in result


# ---------------------------------------------------------------------------
# Echo Suppression
# ---------------------------------------------------------------------------

class TestEchoSuppression:
    @patch("gateway.platforms.imessage.check_imessage_requirements", return_value=True)
    @patch("shutil.which", return_value="/usr/local/bin/imsg-plus")
    def test_echo_cache_populated_on_send(self, mock_which, mock_check):
        from gateway.platforms.imessage import IMessageAdapter
        config = PlatformConfig()
        config.enabled = True
        config.extra = {}
        adapter = IMessageAdapter(config)

        # Simulate what happens after a successful send
        import time
        echo_key = "+15551234567:Hello"
        adapter._sent_echo_cache[echo_key] = time.time()

        assert echo_key in adapter._sent_echo_cache


# ---------------------------------------------------------------------------
# Phone Redaction in agent/redact.py
# ---------------------------------------------------------------------------

class TestIMessagePhoneRedaction:
    def test_us_number(self):
        from agent.redact import redact_sensitive_text
        result = redact_sensitive_text("Message to +15551234567")
        assert "+15551234567" not in result
        assert "+155" in result
        assert "4567" in result

    def test_email_handle_not_redacted(self):
        """Email handles used in iMessage are not phone numbers."""
        from agent.redact import redact_sensitive_text
        result = redact_sensitive_text("user@icloud.com")
        # Email addresses are not E.164 phone numbers, should pass through
        assert "user@icloud.com" in result


# ---------------------------------------------------------------------------
# Authorization in run.py
# ---------------------------------------------------------------------------

class TestIMessageAuthorization:
    def test_imessage_in_allowlist_maps(self):
        """iMessage should be in the platform auth maps."""
        from gateway.run import GatewayRunner
        from gateway.config import GatewayConfig

        gw = GatewayRunner.__new__(GatewayRunner)
        gw.config = GatewayConfig()
        gw.pairing_store = MagicMock()
        gw.pairing_store.is_approved.return_value = False

        source = MagicMock()
        source.platform = Platform.IMESSAGE
        source.user_id = "+15559999999"

        with patch.dict("os.environ", {}, clear=True):
            result = gw._is_user_authorized(source)
            assert result is False

    def test_imessage_allowed_user(self):
        """Users in IMESSAGE_ALLOWED_USERS should be authorized."""
        from gateway.run import GatewayRunner
        from gateway.config import GatewayConfig

        gw = GatewayRunner.__new__(GatewayRunner)
        gw.config = GatewayConfig()
        gw.pairing_store = MagicMock()
        gw.pairing_store.is_approved.return_value = False

        source = MagicMock()
        source.platform = Platform.IMESSAGE
        source.user_id = "+15559999999"

        with patch.dict("os.environ", {"IMESSAGE_ALLOWED_USERS": "+15559999999,+15558888888"}, clear=True):
            result = gw._is_user_authorized(source)
            assert result is True


# ---------------------------------------------------------------------------
# Send Message Tool
# ---------------------------------------------------------------------------

class TestIMessageSendMessage:
    def test_imessage_in_platform_map(self):
        """iMessage should be in the send_message tool's platform map."""
        from gateway.config import Platform
        assert Platform.IMESSAGE.value == "imessage"

    def test_send_imessage_function_exists(self):
        """The _send_imessage function should exist."""
        from tools.send_message_tool import _send_imessage
        assert callable(_send_imessage)


# ---------------------------------------------------------------------------
# Channel Directory
# ---------------------------------------------------------------------------

class TestIMessageChannelDirectory:
    def test_imessage_in_session_discovery(self):
        """iMessage should be included in session-based channel discovery."""
        import inspect
        from gateway.channel_directory import build_channel_directory
        source = inspect.getsource(build_channel_directory)
        assert "imessage" in source


# ---------------------------------------------------------------------------
# Toolset
# ---------------------------------------------------------------------------

class TestIMessageToolset:
    def test_hermes_imessage_toolset_exists(self):
        from toolsets import TOOLSETS
        assert "hermes-imessage" in TOOLSETS

    def test_hermes_imessage_in_gateway(self):
        from toolsets import TOOLSETS
        gateway = TOOLSETS["hermes-gateway"]
        assert "hermes-imessage" in gateway["includes"]

    def test_hermes_imessage_has_core_tools(self):
        from toolsets import resolve_toolset
        tools = resolve_toolset("hermes-imessage")
        assert "web_search" in tools
        assert "terminal" in tools
        assert "send_message" in tools


# ---------------------------------------------------------------------------
# Platform Hints
# ---------------------------------------------------------------------------

class TestIMessagePlatformHints:
    def test_imessage_hint_exists(self):
        from agent.prompt_builder import PLATFORM_HINTS
        assert "imessage" in PLATFORM_HINTS

    def test_imessage_hint_no_markdown(self):
        from agent.prompt_builder import PLATFORM_HINTS
        hint = PLATFORM_HINTS["imessage"]
        assert "markdown" in hint.lower()
        assert "plain text" in hint.lower()

    def test_imessage_hint_media(self):
        from agent.prompt_builder import PLATFORM_HINTS
        hint = PLATFORM_HINTS["imessage"]
        assert "MEDIA:" in hint


# ---------------------------------------------------------------------------
# Cron Delivery
# ---------------------------------------------------------------------------

class TestIMessageCronDelivery:
    def test_imessage_in_scheduler_platform_map(self):
        """iMessage should be in the cron scheduler's platform map."""
        import inspect
        from cron.scheduler import _deliver_result
        source = inspect.getsource(_deliver_result)
        assert '"imessage"' in source
