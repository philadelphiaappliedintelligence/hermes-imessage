"""
iMessage platform adapter.

Uses the `imsg` CLI tool (brew install steipete/tap/imsg) to send and
receive iMessages on macOS.  Inbound messages arrive via `imsg rpc`
JSON-RPC 2.0 over stdin/stdout (watch.subscribe).  Outbound messages,
typing indicators, and tapback reactions use the same RPC channel or
direct CLI invocations.

Requires:
  - macOS with Messages.app signed in
  - `imsg` CLI installed (>= 0.5.0)
  - Full Disk Access + Automation permissions for the terminal
  - IMESSAGE_ENABLED=true in environment

Optional:
  - IMESSAGE_ALLOWED_USERS: comma-separated phone/email handles
  - IMESSAGE_HOME_CHANNEL: default chat handle for cron delivery
  - IMESSAGE_CLI_PATH: override path to imsg binary (default: imsg)
  - IMESSAGE_DB_PATH: override Messages chat.db path
  - IMESSAGE_SERVICE: imessage | sms | auto (default: auto)
  - IMESSAGE_GROUP_ALLOWED: comma-separated chat IDs or * for all
"""

import asyncio
import json
import logging
import os
import re
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Any

from gateway.config import Platform, PlatformConfig
from gateway.platforms.base import (
    BasePlatformAdapter,
    MessageEvent,
    MessageType,
    SendResult,
    cache_image_from_bytes,
)

logger = logging.getLogger(__name__)

MAX_MESSAGE_LENGTH = 20000  # iMessage practical limit
ECHO_WINDOW_SECS = 5.0  # Suppress echo detection window
DEBOUNCE_MS = 250  # Default watch debounce


def _redact_handle(handle: str) -> str:
    """Redact a phone/email for logging."""
    if not handle:
        return "<none>"
    if "@" in handle:
        local, domain = handle.split("@", 1)
        return f"{local[:2]}***@{domain}"
    if len(handle) > 8:
        return handle[:4] + "****" + handle[-4:]
    return "****"


def _parse_comma_list(value: str) -> List[str]:
    return [v.strip() for v in value.split(",") if v.strip()]


def _guess_mime(path: str) -> str:
    ext = Path(path).suffix.lower()
    return {
        ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
        ".gif": "image/gif", ".webp": "image/webp", ".heic": "image/heic",
        ".mp4": "video/mp4", ".mov": "video/quicktime",
        ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".ogg": "audio/ogg",
        ".pdf": "application/pdf",
    }.get(ext, "application/octet-stream")


def check_imessage_requirements() -> bool:
    """Check if imsg CLI is available and we're on macOS."""
    import platform as _platform
    if _platform.system() != "Darwin":
        return False
    cli_path = os.getenv("IMESSAGE_CLI_PATH", "imsg")
    return shutil.which(cli_path) is not None


class IMessageAdapter(BasePlatformAdapter):
    """iMessage adapter using the imsg CLI over JSON-RPC."""

    def __init__(self, config: PlatformConfig):
        super().__init__(config, Platform.IMESSAGE)

        extra = config.extra or {}
        self._plus_cli = extra.get("plus_cli_path", os.getenv(
            "IMESSAGE_PLUS_CLI_PATH", "/usr/local/bin/imsg-plus",
        ))
        self._cli_path = extra.get("cli_path", os.getenv("IMESSAGE_CLI_PATH", "imsg"))
        self._db_path = extra.get("db_path", os.getenv(
            "IMESSAGE_DB_PATH",
            str(Path.home() / "Library" / "Messages" / "chat.db"),
        ))
        self._service = extra.get("service", os.getenv("IMESSAGE_SERVICE", "auto"))
        self._region = extra.get("region", "US")

        # Allowlists
        group_allowed_str = os.getenv("IMESSAGE_GROUP_ALLOWED", extra.get("group_allowed", ""))
        self._group_allow = set(_parse_comma_list(group_allowed_str)) if group_allowed_str else set()

        # RPC subprocess
        self._rpc_proc: Optional[asyncio.subprocess.Process] = None
        self._rpc_id = 0
        self._rpc_pending: Dict[int, asyncio.Future] = {}
        self._reader_task: Optional[asyncio.Task] = None
        self._running = False

        # Echo suppression: track recently sent messages
        self._sent_echo_cache: Dict[str, float] = {}  # text -> timestamp

        logger.info(
            "iMessage adapter initialized: cli=%s db=%s service=%s",
            self._cli_path, self._db_path, self._service,
        )

        if shutil.which(self._plus_cli):
            logger.info("iMessage: imsg-plus available at %s (typing + read receipts enabled)", self._plus_cli)
        else:
            logger.warning("iMessage: imsg-plus not found at %s — typing indicators and read receipts disabled", self._plus_cli)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def connect(self) -> bool:
        """Spawn imsg rpc subprocess and subscribe to incoming messages."""
        if not check_imessage_requirements():
            logger.error("iMessage: imsg CLI not found or not on macOS")
            return False

        try:
            cmd = [self._cli_path, "rpc"]
            if self._db_path:
                cmd.extend(["--db", self._db_path])

            self._rpc_proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )

            self._running = True
            self._reader_task = asyncio.create_task(self._read_rpc_stdout())

            # Give the process a moment to start
            await asyncio.sleep(0.5)

            if self._rpc_proc.returncode is not None:
                stderr = ""
                if self._rpc_proc.stderr:
                    stderr = (await self._rpc_proc.stderr.read()).decode(errors="replace")
                logger.error("iMessage: imsg rpc exited immediately: %s", stderr[:500])
                self._running = False
                return False

            # Subscribe to incoming messages
            result = await self._rpc_call("watch.subscribe", {"attachments": True})
            if result is None:
                logger.error("iMessage: watch.subscribe failed")
                self._running = False
                return False

            logger.info("iMessage: connected, watching for messages")
            return True

        except Exception as e:
            logger.error("iMessage: failed to connect: %s", e, exc_info=True)
            self._running = False
            return False

    async def disconnect(self) -> None:
        """Shut down the RPC subprocess."""
        self._running = False

        if self._reader_task:
            self._reader_task.cancel()
            try:
                await self._reader_task
            except asyncio.CancelledError:
                pass

        if self._rpc_proc:
            try:
                self._rpc_proc.terminate()
                await asyncio.wait_for(self._rpc_proc.wait(), timeout=5.0)
            except (asyncio.TimeoutError, ProcessLookupError):
                try:
                    self._rpc_proc.kill()
                except ProcessLookupError:
                    pass
            self._rpc_proc = None

        # Cancel pending RPC futures
        for fut in self._rpc_pending.values():
            if not fut.done():
                fut.set_exception(ConnectionError("Disconnected"))
        self._rpc_pending.clear()

        logger.info("iMessage: disconnected")

    # ------------------------------------------------------------------
    # JSON-RPC Communication
    # ------------------------------------------------------------------

    async def _rpc_call(self, method: str, params: dict, timeout: float = 10.0) -> Any:
        """Send a JSON-RPC 2.0 request and wait for the response."""
        if not self._rpc_proc or not self._rpc_proc.stdin:
            return None

        self._rpc_id += 1
        rpc_id = self._rpc_id

        request = {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "method": method,
            "params": params,
        }

        future: asyncio.Future = asyncio.get_event_loop().create_future()
        self._rpc_pending[rpc_id] = future

        try:
            line = json.dumps(request) + "\n"
            self._rpc_proc.stdin.write(line.encode())
            await self._rpc_proc.stdin.drain()
        except Exception as e:
            self._rpc_pending.pop(rpc_id, None)
            logger.warning("iMessage RPC write failed: %s", e)
            return None

        try:
            result = await asyncio.wait_for(future, timeout=timeout)
            return result
        except asyncio.TimeoutError:
            self._rpc_pending.pop(rpc_id, None)
            logger.warning("iMessage RPC timeout for %s", method)
            return None

    async def _read_rpc_stdout(self) -> None:
        """Read JSON-RPC responses and notifications from the subprocess."""
        try:
            while self._running and self._rpc_proc and self._rpc_proc.stdout:
                line = await self._rpc_proc.stdout.readline()
                if not line:
                    if self._running:
                        logger.warning("iMessage: RPC subprocess stdout closed")
                        # Attempt reconnect
                        asyncio.create_task(self._reconnect())
                    break

                line_str = line.decode(errors="replace").strip()
                if not line_str:
                    continue

                try:
                    data = json.loads(line_str)
                except json.JSONDecodeError:
                    logger.debug("iMessage RPC: non-JSON line: %s", line_str[:100])
                    continue

                # Is this a response to a pending request?
                if "id" in data and data["id"] in self._rpc_pending:
                    future = self._rpc_pending.pop(data["id"])
                    if not future.done():
                        if "error" in data:
                            future.set_result(None)
                        else:
                            future.set_result(data.get("result"))
                    continue

                # Is this a notification (incoming message)?
                method = data.get("method")
                if method == "message":
                    params = data.get("params", {})
                    msg = params.get("message", params)
                    asyncio.create_task(self._handle_incoming(msg))
                elif method == "error":
                    logger.warning("iMessage RPC error notification: %s", data.get("params"))

        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("iMessage: RPC reader crashed")
            if self._running:
                asyncio.create_task(self._reconnect())

    async def _reconnect(self) -> None:
        """Attempt to reconnect after RPC subprocess dies."""
        logger.info("iMessage: attempting reconnect in 3s...")
        await asyncio.sleep(3)
        if not self._running:
            return
        await self.disconnect()
        self._running = True  # Re-enable before connect
        success = await self.connect()
        if not success:
            logger.error("iMessage: reconnect failed, will retry in 10s")
            await asyncio.sleep(10)
            if self._running:
                asyncio.create_task(self._reconnect())

    # ------------------------------------------------------------------
    # Incoming Message Handling
    # ------------------------------------------------------------------

    async def _handle_incoming(self, msg: dict) -> None:
        """Process an incoming iMessage from the watch subscription."""
        # Skip own messages
        if msg.get("is_from_me"):
            return

        sender = msg.get("sender", "")
        text = msg.get("text", "") or ""
        is_group = msg.get("is_group", False)
        chat_id_raw = msg.get("chat_id")

        # Use chat_identifier or construct a chat_id
        if is_group and chat_id_raw is not None:
            chat_id = f"chat_id:{chat_id_raw}"
        elif sender:
            chat_id = sender
        else:
            logger.debug("iMessage: ignoring message with no sender or chat_id")
            return

        # Group filtering
        if is_group:
            if not self._group_allow:
                logger.debug("iMessage: ignoring group message (no IMESSAGE_GROUP_ALLOWED)")
                return
            if "*" not in self._group_allow and str(chat_id_raw) not in self._group_allow:
                logger.debug("iMessage: group %s not in allowlist", chat_id_raw)
                return

        # Echo suppression
        echo_key = f"{chat_id}:{text}"
        now = time.time()
        if echo_key in self._sent_echo_cache:
            if now - self._sent_echo_cache[echo_key] < ECHO_WINDOW_SECS:
                logger.debug("iMessage: suppressing echo")
                return
            del self._sent_echo_cache[echo_key]

        # Clean up old echo cache entries
        self._sent_echo_cache = {
            k: v for k, v in self._sent_echo_cache.items()
            if now - v < ECHO_WINDOW_SECS * 2
        }

        # Process attachments
        media_urls = []
        media_types = []
        attachments = msg.get("attachments") or []
        for att in attachments:
            att_path = att.get("original_path", "")
            if att_path and not att.get("missing", False) and Path(att_path).exists():
                mime = att.get("mime_type") or _guess_mime(att_path)
                media_urls.append(att_path)
                media_types.append(mime)

        # Determine message type
        msg_type = MessageType.TEXT
        if media_types:
            if any(mt.startswith("image/") for mt in media_types):
                msg_type = MessageType.PHOTO
            elif any(mt.startswith("audio/") for mt in media_types):
                msg_type = MessageType.VOICE
            elif any(mt.startswith("video/") for mt in media_types):
                msg_type = MessageType.VIDEO

        # Build reply context
        reply_to_id = None
        reply_text = msg.get("reply_to_text")
        if msg.get("reply_to_id"):
            reply_to_id = str(msg["reply_to_id"])

        # Parse timestamp
        ts_str = msg.get("created_at")
        if ts_str:
            try:
                timestamp = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
            except (ValueError, AttributeError):
                timestamp = datetime.now(tz=timezone.utc)
        else:
            timestamp = datetime.now(tz=timezone.utc)

        # Build source
        chat_type = "group" if is_group else "dm"
        chat_name = msg.get("chat_name") if is_group else sender
        source = self.build_source(
            chat_id=chat_id,
            chat_name=chat_name,
            chat_type=chat_type,
            user_id=sender,
            user_name=sender,
        )

        event = MessageEvent(
            text=text,
            message_type=msg_type,
            source=source,
            raw_message=msg,
            message_id=str(msg.get("id", "")),
            media_urls=media_urls,
            media_types=media_types,
            reply_to_message_id=reply_to_id,
            timestamp=timestamp,
        )

        logger.debug(
            "iMessage: from %s in %s: %s",
            _redact_handle(sender), chat_id[:20], text[:50],
        )

        # Mark messages as read immediately
        asyncio.create_task(self._mark_read(chat_id))

        await self.handle_message(event)

    # ------------------------------------------------------------------
    # Sending
    # ------------------------------------------------------------------

    async def send(
        self,
        chat_id: str,
        content: str,
        reply_to: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> SendResult:
        """Send a text message via imsg CLI (not RPC — more reliable after Messages.app restarts)."""
        # Stop typing indicator before sending
        await self._stop_typing(chat_id)

        # Build CLI args
        args = [self._cli_path, "send", "--text", content, "--service", self._service]

        if chat_id.startswith("chat_id:"):
            args.extend(["--chat-id", chat_id[8:]])
        elif chat_id.startswith("chat_guid:"):
            args.extend(["--chat-guid", chat_id[10:]])
        elif chat_id.startswith("chat_identifier:"):
            args.extend(["--chat-identifier", chat_id[16:]])
        else:
            args.extend(["--to", chat_id])

        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=30.0)
            if proc.returncode == 0:
                # Cache for echo suppression
                echo_key = f"{chat_id}:{content}"
                self._sent_echo_cache[echo_key] = time.time()
                return SendResult(success=True)
            else:
                error = stderr.decode(errors="replace").strip()
                logger.warning("iMessage send failed: %s", error[:200])
                return SendResult(success=False, error=error or "imsg send failed")
        except asyncio.TimeoutError:
            logger.warning("iMessage send timed out")
            return SendResult(success=False, error="imsg send timed out")
        except Exception as e:
            return SendResult(success=False, error=str(e))

    async def _keep_typing(self, chat_id: str, interval: float = 4.0, metadata=None) -> None:
        """Override base: iMessage typing doesn't auto-expire, so we must stop on cancel."""
        try:
            await self.send_typing(chat_id, metadata=metadata)
            while True:
                await asyncio.sleep(interval)
                # No need to re-send — iMessage typing stays on until explicitly stopped
        except asyncio.CancelledError:
            # Critical: turn off typing when the agent is done
            await self._stop_typing(chat_id)

    async def send_typing(self, chat_id: str, metadata=None) -> None:
        """Send typing indicator via imsg-plus (requires dylib injection)."""
        try:
            # Resolve handle from chat_id
            handle = chat_id
            if chat_id.startswith("chat_id:") or chat_id.startswith("chat_guid:") or chat_id.startswith("chat_identifier:"):
                # For non-handle chat IDs, we need the raw handle
                # Most DMs use the phone/email directly as chat_id
                logger.debug("iMessage: typing indicators not supported for group chats (%s)", chat_id[:20])
                return
            proc = await asyncio.create_subprocess_exec(
                self._plus_cli, "typing",
                "--handle", handle,
                "--state", "on",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(proc.wait(), timeout=5.0)
        except Exception:
            pass  # Typing indicators are best-effort

    async def _stop_typing(self, chat_id: str) -> None:
        """Stop typing indicator via imsg-plus."""
        try:
            handle = chat_id
            if chat_id.startswith("chat_id:") or chat_id.startswith("chat_guid:") or chat_id.startswith("chat_identifier:"):
                return
            proc = await asyncio.create_subprocess_exec(
                self._plus_cli, "typing",
                "--handle", handle,
                "--state", "off",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(proc.wait(), timeout=5.0)
        except Exception:
            pass

    async def _mark_read(self, chat_id: str) -> None:
        """Mark messages as read via imsg-plus (requires dylib injection)."""
        try:
            handle = chat_id
            if chat_id.startswith("chat_id:") or chat_id.startswith("chat_guid:") or chat_id.startswith("chat_identifier:"):
                logger.debug("iMessage: read receipts not supported for group chats (%s)", chat_id[:20])
                return
            proc = await asyncio.create_subprocess_exec(
                self._plus_cli, "read",
                "--handle", handle,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(proc.wait(), timeout=5.0)
        except Exception:
            pass

    async def send_image(
        self,
        chat_id: str,
        image_url: str,
        caption: Optional[str] = None,
        reply_to: Optional[str] = None,
        **kwargs,
    ) -> SendResult:
        """Send an image. Downloads URL to cache first if needed."""
        if image_url.startswith(("http://", "https://")):
            try:
                from gateway.platforms.base import cache_image_from_url
                local_path = await cache_image_from_url(image_url)
            except Exception as e:
                logger.warning("iMessage: failed to download image: %s", e)
                return SendResult(success=False, error=str(e))
        else:
            local_path = image_url

        return await self._send_with_attachment(chat_id, local_path, caption)

    async def send_image_file(
        self,
        chat_id: str,
        image_path: str,
        caption: Optional[str] = None,
        reply_to: Optional[str] = None,
        **kwargs,
    ) -> SendResult:
        """Send a local image file."""
        return await self._send_with_attachment(chat_id, image_path, caption)

    async def send_voice(
        self,
        chat_id: str,
        audio_path: str,
        caption: Optional[str] = None,
        reply_to: Optional[str] = None,
        **kwargs,
    ) -> SendResult:
        """Send an audio file as an attachment."""
        return await self._send_with_attachment(chat_id, audio_path, caption)

    async def send_video(
        self,
        chat_id: str,
        video_path: str,
        caption: Optional[str] = None,
        reply_to: Optional[str] = None,
        **kwargs,
    ) -> SendResult:
        """Send a video file as an attachment."""
        return await self._send_with_attachment(chat_id, video_path, caption)

    async def send_document(
        self,
        chat_id: str,
        file_path: str,
        caption: Optional[str] = None,
        file_name: Optional[str] = None,
        reply_to: Optional[str] = None,
        **kwargs,
    ) -> SendResult:
        """Send a document as an attachment."""
        return await self._send_with_attachment(chat_id, file_path, caption)

    async def _send_with_attachment(
        self,
        chat_id: str,
        file_path: str,
        caption: Optional[str] = None,
    ) -> SendResult:
        """Send a message with a file attachment via imsg CLI."""
        if not Path(file_path).exists():
            return SendResult(success=False, error=f"File not found: {file_path}")

        # Build target args based on chat_id format
        if chat_id.startswith("chat_id:"):
            target_args = ["--chat-id", chat_id[8:]]
        elif chat_id.startswith("chat_guid:"):
            target_args = ["--chat-guid", chat_id[10:]]
        elif chat_id.startswith("chat_identifier:"):
            target_args = ["--chat-identifier", chat_id[16:]]
        else:
            target_args = ["--to", chat_id]

        args = [
            self._cli_path, "send",
            *target_args,
            "--file", file_path,
        ]
        if caption:
            args.extend(["--text", caption])
        args.extend(["--service", self._service])

        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=30.0)
            if proc.returncode == 0:
                return SendResult(success=True)
            else:
                error = stderr.decode(errors="replace").strip()
                return SendResult(success=False, error=error or "imsg send failed")
        except asyncio.TimeoutError:
            return SendResult(success=False, error="imsg send timed out")
        except Exception as e:
            return SendResult(success=False, error=str(e))

    # ------------------------------------------------------------------
    # Tapback Reactions (bonus — imsg react)
    # ------------------------------------------------------------------

    async def send_reaction(self, chat_id: str, reaction: str = "love") -> bool:
        """Send a tapback reaction to the most recent message in a chat.

        reaction: love | like | dislike | laugh | emphasis | question
        """
        # Resolve numeric chat_id
        raw_id = chat_id
        if chat_id.startswith("chat_id:"):
            raw_id = chat_id[8:]

        try:
            proc = await asyncio.create_subprocess_exec(
                self._cli_path, "react",
                "--chat-id", raw_id,
                "--reaction", reaction,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=10.0)
            if proc.returncode != 0:
                logger.warning("iMessage react failed: %s", stderr.decode(errors="replace")[:200])
                return False
            return True
        except Exception as e:
            logger.warning("iMessage react error: %s", e)
            return False

    # ------------------------------------------------------------------
    # Chat Info
    # ------------------------------------------------------------------

    async def get_chat_info(self, chat_id: str) -> Dict[str, Any]:
        """Get basic chat information."""
        is_group = chat_id.startswith("chat_id:") or chat_id.startswith("chat_guid:")
        return {
            "name": chat_id,
            "type": "group" if is_group else "dm",
            "chat_id": chat_id,
        }

    # ------------------------------------------------------------------
    # Formatting
    # ------------------------------------------------------------------

    def format_message(self, content: str) -> str:
        """iMessage doesn't support markdown — strip formatting."""
        # Strip bold/italic markers but keep the text
        content = re.sub(r'\*\*(.+?)\*\*', r'\1', content)
        content = re.sub(r'__(.+?)__', r'\1', content)
        content = re.sub(r'\*(.+?)\*', r'\1', content)
        content = re.sub(r'_(.+?)_', r'\1', content)
        return content

    def truncate_message(self, content: str, max_length: int = MAX_MESSAGE_LENGTH) -> List[str]:
        """Split long messages for iMessage."""
        return super().truncate_message(content, max_length)
