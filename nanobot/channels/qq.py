"""QQ channel implementation using botpy SDK."""

import asyncio
import base64
from collections import deque
from pathlib import Path
from ssl import SSLContext
from urllib.parse import urlparse
from typing import TYPE_CHECKING, Any, Literal

import aiohttp
from loguru import logger

from nanobot.bus.events import OutboundMessage
from nanobot.bus.queue import MessageBus
from nanobot.channels.base import BaseChannel
from nanobot.config.paths import get_media_dir
from nanobot.config.schema import Base
from pydantic import Field

try:
    import botpy
    from botpy.http import Route
    from botpy.message import C2CMessage, GroupMessage

    QQ_AVAILABLE = True
except ImportError:
    QQ_AVAILABLE = False
    botpy = None
    Route = None
    C2CMessage = None
    GroupMessage = None

if TYPE_CHECKING:
    from botpy.message import C2CMessage, GroupMessage


def _make_bot_class(channel: "QQChannel") -> "type[botpy.Client]":
    """Create a botpy Client subclass bound to the given channel."""
    intents = botpy.Intents(public_messages=True, direct_message=True)

    class _Bot(botpy.Client):
        def __init__(self):
            # Disable botpy's file log — nanobot uses loguru; default "botpy.log" fails on read-only fs
            super().__init__(intents=intents, ext_handlers=False)

        async def on_ready(self):
            logger.info("QQ bot ready: {}", self.robot.name)

        async def on_c2c_message_create(self, message: "C2CMessage"):
            await channel._on_message(message, is_group=False)

        async def on_group_at_message_create(self, message: "GroupMessage"):
            await channel._on_message(message, is_group=True)

        async def on_direct_message_create(self, message):
            await channel._on_message(message, is_group=False)

    return _Bot


class QQConfig(Base):
    """QQ channel configuration using botpy SDK."""

    enabled: bool = False
    app_id: str = ""
    secret: str = ""
    allow_from: list[str] = Field(default_factory=list)
    msg_format: Literal["plain", "markdown"] = "plain"


class QQChannel(BaseChannel):
    """QQ channel using botpy SDK with WebSocket connection."""

    name = "qq"
    display_name = "QQ"

    @classmethod
    def default_config(cls) -> dict[str, Any]:
        return QQConfig().model_dump(by_alias=True)

    def __init__(self, config: Any, bus: MessageBus):
        if isinstance(config, dict):
            config = QQConfig.model_validate(config)
        super().__init__(config, bus)
        self.config: QQConfig = config
        self._client: "botpy.Client | None" = None
        self._download_session: aiohttp.ClientSession | None = None
        self._processed_ids: deque = deque(maxlen=1000)
        self._msg_seq: int = 1  # 消息序列号，避免被 QQ API 去重
        self._chat_type_cache: dict[str, str] = {}

    async def start(self) -> None:
        """Start the QQ bot."""
        if not QQ_AVAILABLE:
            logger.error("QQ SDK not installed. Run: pip install qq-botpy")
            return

        if not self.config.app_id or not self.config.secret:
            logger.error("QQ app_id and secret not configured")
            return

        self._running = True
        self._download_session = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(ssl=SSLContext(), force_close=True),
            timeout=aiohttp.ClientTimeout(total=30),
        )
        BotClass = _make_bot_class(self)
        self._client = BotClass()
        logger.info("QQ bot started (C2C & Group supported)")
        await self._run_bot()

    async def _run_bot(self) -> None:
        """Run the bot connection with auto-reconnect."""
        while self._running:
            try:
                await self._client.start(appid=self.config.app_id, secret=self.config.secret)
            except Exception as e:
                logger.warning("QQ bot error: {}", e)
            if self._running:
                logger.info("Reconnecting QQ bot in 5 seconds...")
                await asyncio.sleep(5)

    async def stop(self) -> None:
        """Stop the QQ bot."""
        self._running = False
        if self._client:
            try:
                await self._client.close()
            except Exception:
                pass
        if self._download_session and not self._download_session.closed:
            await self._download_session.close()
            self._download_session = None
        logger.info("QQ bot stopped")

    async def send(self, msg: OutboundMessage) -> None:
        """Send a message through QQ."""
        if not self._client:
            logger.warning("QQ client not initialized")
            return

        msg_id = msg.metadata.get("message_id")
        chat_type = self._chat_type_cache.get(msg.chat_id, "c2c")

        try:
            for media_path in msg.media or []:
                file_info = await self._upload_media_for_send(msg.chat_id, chat_type, media_path)
                if not file_info:
                    continue
                await self._send_media_message(
                    chat_id=msg.chat_id,
                    chat_type=chat_type,
                    file_info=file_info,
                    msg_id=msg_id,
                )
        except Exception as e:
            logger.error("Error sending QQ media: {}", e)

        if msg.content and msg.content.strip():
            try:
                await self._send_text_message(
                    chat_id=msg.chat_id,
                    chat_type=chat_type,
                    content=msg.content,
                    msg_id=msg_id,
                )
            except Exception as e:
                logger.error("Error sending QQ text message: {}", e)

    def _next_msg_seq(self) -> int:
        """Return the next QQ message sequence number."""
        self._msg_seq += 1
        return self._msg_seq

    async def _send_text_message(
        self, *, chat_id: str, chat_type: str, content: str, msg_id: str | None
    ) -> None:
        """Send a plain-text or markdown QQ message."""
        use_markdown = self.config.msg_format == "markdown"
        payload: dict[str, Any] = {
            "msg_type": 2 if use_markdown else 0,
            "msg_id": msg_id,
            "msg_seq": self._next_msg_seq(),
        }
        if use_markdown:
            payload["markdown"] = {"content": content}
        else:
            payload["content"] = content
        await self._post_message(chat_id=chat_id, chat_type=chat_type, payload=payload)

    async def _send_media_message(
        self, *, chat_id: str, chat_type: str, file_info: str, msg_id: str | None
    ) -> None:
        """Send a QQ rich-media message referencing a previously uploaded file."""
        payload = {
            "msg_type": 7,
            "msg_id": msg_id,
            "msg_seq": self._next_msg_seq(),
            "content": "",
            "media": {"file_info": file_info},
        }
        await self._post_message(chat_id=chat_id, chat_type=chat_type, payload=payload)

    async def _post_message(self, *, chat_id: str, chat_type: str, payload: dict[str, Any]) -> None:
        """Dispatch a message payload to QQ group or C2C APIs."""
        if not self._client:
            return
        if chat_type == "group":
            await self._client.api.post_group_message(group_openid=chat_id, **payload)
        else:
            await self._client.api.post_c2c_message(openid=chat_id, **payload)

    async def _upload_outbound_media(
        self, chat_id: str, chat_type: str, file_path: str
    ) -> dict[str, Any] | None:
        """Upload a local image or file to QQ and return the file_info wrapper."""
        if not self._client:
            return None
        path = Path(file_path)
        if not path.is_file():
            logger.warning("QQ media file not found, skipping: {}", file_path)
            return None

        if self._is_image_file(path):
            return await self._upload_image(chat_id, chat_type, path)
        return await self._upload_file(chat_id, chat_type, path)

    async def _upload_media_for_send(
        self, chat_id: str, chat_type: str, file_path: str
    ) -> str | None:
        """Upload one local file and return its QQ file_info for sending."""
        upload = await self._upload_outbound_media(chat_id, chat_type, file_path)
        if not upload:
            return None

        file_info = upload.get("file_info")
        if not isinstance(file_info, str) or not file_info:
            logger.warning("QQ media upload returned no file_info for {}", file_path)
            return None
        return file_info

    async def _upload_image(
        self, chat_id: str, chat_type: str, path: Path
    ) -> dict[str, Any] | None:
        """Upload an outbound image to QQ rich-media storage."""
        return await self._upload_media_payload(chat_id, chat_type, path, file_type=1)

    async def _upload_file(
        self, chat_id: str, chat_type: str, path: Path
    ) -> dict[str, Any] | None:
        """Upload an outbound non-image file to QQ rich-media storage."""
        return await self._upload_media_payload(chat_id, chat_type, path, file_type=self._qq_file_type(path))

    async def _upload_media_payload(
        self, chat_id: str, chat_type: str, path: Path, *, file_type: int
    ) -> dict[str, Any] | None:
        """Upload a local file to QQ and return the file_info wrapper."""
        if not self._client or not Route:
            return None
        payload = {
            "file_type": file_type,
            "srv_send_msg": False,
            "file_data": base64.b64encode(path.read_bytes()).decode("ascii"),
        }

        api = self._client.api
        try:
            if http := getattr(api, "_http", None):
                if chat_type == "group":
                    route = Route("POST", "/v2/groups/{group_openid}/files", group_openid=chat_id)
                    return await http.request(route, json=payload)
                route = Route("POST", "/v2/users/{openid}/files", openid=chat_id)
                return await http.request(route, json=payload)

            # Test/fake clients may not expose botpy's internal _http transport.
            if chat_type == "group" and hasattr(api, "post_group_file"):
                return await api.post_group_file(group_openid=chat_id, **payload)
            if chat_type != "group" and hasattr(api, "post_c2c_file"):
                return await api.post_c2c_file(openid=chat_id, **payload)
        except Exception as e:
            logger.error("QQ media upload failed for {}: {}", path.name, e)
            return None

        logger.warning("QQ media upload API unavailable for {}", chat_type)
        return None

    @staticmethod
    def _qq_file_type(path: Path) -> int:
        """Map a local file path to QQ rich-media file_type."""
        ext = path.suffix.lower()
        if ext in {".png", ".jpg", ".jpeg", ".gif"}:
            return 1
        if ext == ".mp4":
            return 2
        if ext in {".silk", ".wav", ".mp3", ".flac"}:
            return 3
        return 4

    @staticmethod
    def _is_image_file(path: Path) -> bool:
        """Return True when a path is a QQ-supported image."""
        return path.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif"}

    async def _download_attachments(self, attachments: list[Any]) -> tuple[list[str], list[str], list[dict[str, Any]]]:
        """Download inbound QQ attachments and build content markers + metadata."""
        media_paths: list[str] = []
        content_parts: list[str] = []
        attachment_meta: list[dict[str, Any]] = []

        for attachment in attachments:
            file_path, meta = await self._download_attachment(attachment)
            if file_path and meta:
                media_paths.append(file_path)
                attachment_meta.append(meta)
                content_parts.append(f"[{meta['type']}: {file_path}]")
            elif meta:
                label = meta.get("filename") or meta.get("type", "attachment")
                content_parts.append(f"[attachment: {label} - download failed]")

        return media_paths, content_parts, attachment_meta

    async def _download_attachment(self, attachment: Any) -> tuple[str | None, dict[str, Any] | None]:
        """Download a QQ attachment to the channel media directory."""
        url = getattr(attachment, "url", None)
        if not isinstance(url, str) or not url:
            return None, None

        filename = getattr(attachment, "filename", None) or "attachment"
        content_type = getattr(attachment, "content_type", None)
        attachment_id = getattr(attachment, "id", None)
        safe_name = self._safe_attachment_filename(filename, attachment_id)
        media_dir = get_media_dir("qq")
        file_path = media_dir / safe_name
        host = urlparse(url).netloc or "unknown-host"

        try:
            session = await self._get_download_session()
            async with session.get(url) as response:
                response.raise_for_status()
                file_path.write_bytes(await response.read())
        except aiohttp.ClientResponseError as e:
            logger.warning(
                "Failed to download QQ attachment {} (mime={}, host={}, url={}): HTTP {}",
                safe_name,
                content_type or "unknown",
                host,
                url,
                e.status,
            )
            return None, self._failed_attachment_meta(content_type, safe_name, url)
        except Exception as e:
            logger.warning(
                "Failed to download QQ attachment {} (mime={}, host={}, url={}): {}: {} | cause={}",
                safe_name,
                content_type or "unknown",
                host,
                url,
                type(e).__name__,
                e,
                repr(e.__cause__),
            )
            return None, self._failed_attachment_meta(content_type, safe_name, url)

        meta = {
            "type": self._attachment_kind(content_type, safe_name),
            "mime": content_type,
            "filename": safe_name,
            "url": url,
            "path": str(file_path),
            "size_bytes": getattr(attachment, "size", None),
            "width": getattr(attachment, "width", None),
            "height": getattr(attachment, "height", None),
        }
        return str(file_path), meta

    async def _get_download_session(self) -> aiohttp.ClientSession:
        """Return a lazily-created aiohttp session for QQ attachment downloads."""
        if self._download_session and not self._download_session.closed:
            return self._download_session

        self._download_session = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(ssl=SSLContext(), force_close=True),
            timeout=aiohttp.ClientTimeout(total=30),
        )
        return self._download_session

    def _failed_attachment_meta(
        self, content_type: str | None, safe_name: str, url: str
    ) -> dict[str, Any]:
        """Build metadata for an attachment that could not be downloaded."""
        return {
            "type": self._attachment_kind(content_type, safe_name),
            "mime": content_type,
            "filename": safe_name,
            "url": url,
        }

    @staticmethod
    def _safe_attachment_filename(filename: str, attachment_id: str | None) -> str:
        """Return a collision-resistant local filename for one QQ attachment."""
        safe_name = filename.replace("/", "_").replace("\\", "_")
        prefix = str(attachment_id or "").strip()[:24]
        return f"{prefix}_{safe_name}" if prefix else safe_name

    @staticmethod
    def _attachment_kind(content_type: str | None, filename: str) -> str:
        """Map a QQ attachment MIME or filename to a compact attachment kind."""
        mime = (content_type or "").lower()
        if mime.startswith("image/"):
            return "image"
        if mime.startswith("video/"):
            return "video"
        if mime.startswith("audio/") or mime == "voice":
            return "audio"
        return "file"

    async def _on_message(self, data: "C2CMessage | GroupMessage", is_group: bool = False) -> None:
        """Handle incoming message from QQ."""
        try:
            # Dedup by message ID
            if data.id in self._processed_ids:
                return
            self._processed_ids.append(data.id)

            content = (data.content or "").strip()
            attachments = list(getattr(data, "attachments", None) or [])

            if is_group:
                chat_id = data.group_openid
                user_id = data.author.member_openid
                self._chat_type_cache[chat_id] = "group"
            else:
                chat_id = str(getattr(data.author, "id", None) or getattr(data.author, "user_openid", "unknown"))
                user_id = chat_id
                self._chat_type_cache[chat_id] = "c2c"

            media_paths, attachment_parts, attachment_meta = await self._download_attachments(attachments)
            content_parts = [content] if content else []
            content_parts.extend(attachment_parts)
            final_content = "\n".join(part for part in content_parts if part)
            if not final_content and not media_paths:
                return

            await self._handle_message(
                sender_id=user_id,
                chat_id=chat_id,
                content=final_content or "[empty message]",
                media=media_paths,
                metadata={"message_id": data.id, "attachments": attachment_meta},
            )
        except Exception:
            logger.exception("Error handling QQ message")
