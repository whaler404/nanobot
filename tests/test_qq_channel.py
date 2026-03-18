from types import SimpleNamespace

import pytest

from nanobot.bus.events import OutboundMessage
from nanobot.bus.queue import MessageBus
from nanobot.channels.qq import QQChannel
from nanobot.channels.qq import QQConfig


class _FakeApi:
    def __init__(self) -> None:
        self.c2c_calls: list[dict] = []
        self.group_calls: list[dict] = []
        self.c2c_file_calls: list[dict] = []
        self.group_file_calls: list[dict] = []

    async def post_c2c_message(self, **kwargs) -> None:
        self.c2c_calls.append(kwargs)

    async def post_group_message(self, **kwargs) -> None:
        self.group_calls.append(kwargs)

    async def post_c2c_file(self, **kwargs) -> dict:
        self.c2c_file_calls.append(kwargs)
        return {"file_info": "c2c-file-info"}

    async def post_group_file(self, **kwargs) -> dict:
        self.group_file_calls.append(kwargs)
        return {"file_info": "group-file-info"}


class _FakeClient:
    def __init__(self) -> None:
        self.api = _FakeApi()


@pytest.mark.anyio
async def test_on_group_message_routes_to_group_chat_id() -> None:
    channel = QQChannel(QQConfig(app_id="app", secret="secret", allow_from=["user1"]), MessageBus())

    data = SimpleNamespace(
        id="msg1",
        content="hello",
        group_openid="group123",
        author=SimpleNamespace(member_openid="user1"),
    )

    await channel._on_message(data, is_group=True)

    msg = await channel.bus.consume_inbound()
    assert msg.sender_id == "user1"
    assert msg.chat_id == "group123"


@pytest.mark.anyio
async def test_on_group_message_downloads_attachments_and_sets_media(monkeypatch, tmp_path) -> None:
    channel = QQChannel(QQConfig(app_id="app", secret="secret", allow_from=["user1"]), MessageBus())

    async def fake_download(attachment):
        target = tmp_path / attachment.filename
        target.write_text("stub", encoding="utf-8")
        kind = "image" if attachment.content_type.startswith("image/") else "file"
        return str(target), {
            "type": kind,
            "mime": attachment.content_type,
            "filename": attachment.filename,
            "path": str(target),
        }

    monkeypatch.setattr(channel, "_download_attachment", fake_download)

    data = SimpleNamespace(
        id="msg2",
        content="",
        group_openid="group123",
        author=SimpleNamespace(member_openid="user1"),
        attachments=[
            SimpleNamespace(
                content_type="image/png",
                filename="photo.png",
                url="https://example.com/photo.png",
                size=12,
                width=100,
                height=80,
            ),
            SimpleNamespace(
                content_type="application/pdf",
                filename="doc.pdf",
                url="https://example.com/doc.pdf",
                size=34,
                width=None,
                height=None,
            ),
        ],
    )

    await channel._on_message(data, is_group=True)

    msg = await channel.bus.consume_inbound()
    assert msg.chat_id == "group123"
    assert msg.media == [str(tmp_path / "photo.png"), str(tmp_path / "doc.pdf")]
    assert "[image: " in msg.content
    assert "[file: " in msg.content
    assert msg.metadata["attachments"][0]["type"] == "image"
    assert msg.metadata["attachments"][1]["type"] == "file"


@pytest.mark.anyio
async def test_send_group_message_uses_plain_text_group_api_with_msg_seq() -> None:
    channel = QQChannel(QQConfig(app_id="app", secret="secret", allow_from=["*"]), MessageBus())
    channel._client = _FakeClient()
    channel._chat_type_cache["group123"] = "group"

    await channel.send(
        OutboundMessage(
            channel="qq",
            chat_id="group123",
            content="hello",
            metadata={"message_id": "msg1"},
        )
    )

    assert len(channel._client.api.group_calls) == 1
    call = channel._client.api.group_calls[0]
    assert call == {
        "group_openid": "group123",
        "msg_type": 0,
        "content": "hello",
        "msg_id": "msg1",
        "msg_seq": 2,
    }
    assert not channel._client.api.c2c_calls


@pytest.mark.anyio
async def test_send_c2c_message_uses_plain_text_c2c_api_with_msg_seq() -> None:
    channel = QQChannel(QQConfig(app_id="app", secret="secret", allow_from=["*"]), MessageBus())
    channel._client = _FakeClient()

    await channel.send(
        OutboundMessage(
            channel="qq",
            chat_id="user123",
            content="hello",
            metadata={"message_id": "msg1"},
        )
    )

    assert len(channel._client.api.c2c_calls) == 1
    call = channel._client.api.c2c_calls[0]
    assert call == {
        "openid": "user123",
        "msg_type": 0,
        "content": "hello",
        "msg_id": "msg1",
        "msg_seq": 2,
    }
    assert not channel._client.api.group_calls


@pytest.mark.anyio
async def test_send_group_message_uses_markdown_when_configured() -> None:
    channel = QQChannel(
        QQConfig(app_id="app", secret="secret", allow_from=["*"], msg_format="markdown"),
        MessageBus(),
    )
    channel._client = _FakeClient()
    channel._chat_type_cache["group123"] = "group"

    await channel.send(
        OutboundMessage(
            channel="qq",
            chat_id="group123",
            content="**hello**",
            metadata={"message_id": "msg1"},
        )
    )

    assert len(channel._client.api.group_calls) == 1
    call = channel._client.api.group_calls[0]
    assert call == {
        "group_openid": "group123",
        "msg_type": 2,
        "markdown": {"content": "**hello**"},
        "msg_id": "msg1",
        "msg_seq": 2,
    }


@pytest.mark.anyio
async def test_send_group_message_uploads_image_then_sends_media_and_text(tmp_path) -> None:
    image_path = tmp_path / "photo.png"
    image_path.write_bytes(b"png")

    channel = QQChannel(QQConfig(app_id="app", secret="secret", allow_from=["*"]), MessageBus())
    channel._client = _FakeClient()
    channel._chat_type_cache["group123"] = "group"

    await channel.send(
        OutboundMessage(
            channel="qq",
            chat_id="group123",
            content="hello",
            media=[str(image_path)],
            metadata={"message_id": "msg1"},
        )
    )

    assert channel._client.api.group_file_calls == [{
        "group_openid": "group123",
        "file_type": 1,
        "srv_send_msg": False,
        "file_data": "cG5n",
    }]
    assert channel._client.api.group_calls == [
        {
            "group_openid": "group123",
            "msg_type": 7,
            "msg_id": "msg1",
            "msg_seq": 2,
            "content": "",
            "media": {"file_info": "group-file-info"},
        },
        {
            "group_openid": "group123",
            "msg_type": 0,
            "msg_id": "msg1",
            "msg_seq": 3,
            "content": "hello",
        },
    ]


@pytest.mark.anyio
async def test_send_c2c_message_uploads_pdf_as_file(tmp_path) -> None:
    pdf_path = tmp_path / "report.pdf"
    pdf_path.write_bytes(b"%PDF")

    channel = QQChannel(QQConfig(app_id="app", secret="secret", allow_from=["*"]), MessageBus())
    channel._client = _FakeClient()

    await channel.send(
        OutboundMessage(
            channel="qq",
            chat_id="user123",
            content="",
            media=[str(pdf_path)],
            metadata={"message_id": "msg1"},
        )
    )

    assert channel._client.api.c2c_file_calls == [{
        "openid": "user123",
        "file_type": 4,
        "srv_send_msg": False,
        "file_data": "JVBERg==",
    }]
    assert channel._client.api.c2c_calls == [{
        "openid": "user123",
        "msg_type": 7,
        "msg_id": "msg1",
        "msg_seq": 2,
        "content": "",
        "media": {"file_info": "c2c-file-info"},
    }]
