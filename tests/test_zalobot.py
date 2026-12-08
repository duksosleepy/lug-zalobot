"""Unit and end-to-end integration tests for lug_zalobot."""

from __future__ import annotations

import asyncio
import datetime
import json
import os
import socket
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import AsyncMock, patch

import httpx
from zalo_bot import Chat, Message
from zalo_bot.error import NetworkError

from lug_zalobot.app import create_app
from lug_zalobot.config import Settings, load_dotenv
from lug_zalobot.db import UserRepository
from lug_zalobot.phone import extract_phone_from_text, normalize_phone
from lug_zalobot.server import _handle_connection, _LifespanManager


async def call_asgi(
    app: Any,
    method: str,
    path: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    json_body: Any = None,
    raw_body: Optional[bytes] = None,
    query_string: str = "",
) -> Tuple[int, Dict[str, str], bytes]:
    """Invoke a MicroPie ASGI app directly in-memory without opening sockets."""
    hdrs: List[Tuple[bytes, bytes]] = []
    if headers:
        for k, v in headers.items():
            hdrs.append((k.lower().encode("latin-1"), v.encode("latin-1")))

    body = raw_body or b""
    if json_body is not None:
        body = json.dumps(json_body).encode("utf-8")
        if not any(k == b"content-type" for k, _ in hdrs):
            hdrs.append((b"content-type", b"application/json"))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "query_string": query_string.encode("latin-1"),
        "headers": hdrs,
    }

    sent_body = False

    async def receive() -> Dict[str, Any]:
        nonlocal sent_body
        if not sent_body:
            sent_body = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    status_code = 500
    resp_headers: Dict[str, str] = {}
    resp_chunks: List[bytes] = []

    async def send(message: Dict[str, Any]) -> None:
        nonlocal status_code
        if message["type"] == "http.response.start":
            status_code = message["status"]
            for k, v in message.get("headers", []):
                resp_headers[k.decode("latin-1").lower()] = v.decode("latin-1")
        elif message["type"] == "http.response.body":
            resp_chunks.append(message.get("body", b""))

    await app(scope, receive, send)
    return status_code, resp_headers, b"".join(resp_chunks)


def _make_fake_bot() -> Any:
    bot = AsyncMock()
    bot._initialized = True

    async def fake_send_message(
        chat_id: str,
        text: str,
        *,
        parse_mode: Optional[str] = None,
        text_styles: Any = None,
        reply_to_message_id: Optional[str] = None,
    ) -> Message:
        return Message(
            message_id="msg-out-123",
            date=datetime.datetime.now(datetime.timezone.utc),
            chat=Chat(id=chat_id, chat_type="PRIVATE"),
            text=text,
        )

    bot.send_message.side_effect = fake_send_message
    return bot


class PhoneTests(unittest.TestCase):
    def test_normalize_vietnam_variants(self) -> None:
        self.assertEqual(normalize_phone("0949662951"), "+84949662951")
        self.assertEqual(normalize_phone("0949 662 951"), "+84949662951")
        self.assertEqual(normalize_phone("0949.662.951"), "+84949662951")
        self.assertEqual(normalize_phone("(094) 966-2951"), "+84949662951")
        self.assertEqual(normalize_phone("0912345678"), "+84912345678")
        self.assertEqual(normalize_phone("0912 345 678"), "+84912345678")
        self.assertEqual(normalize_phone("84912345678"), "+84912345678")
        self.assertEqual(normalize_phone("+84 912-345-678"), "+84912345678")
        self.assertEqual(normalize_phone("0084912345678"), "+84912345678")
        self.assertEqual(normalize_phone("\u200e0949\u200b662951"), "+84949662951")

    def test_normalize_international_and_invalid(self) -> None:
        self.assertEqual(normalize_phone("+1 415 555 0123"), "+14155550123")
        self.assertEqual(normalize_phone("14155550123"), "+14155550123")
        self.assertIsNone(normalize_phone(""))
        self.assertIsNone(normalize_phone("12345"))
        self.assertIsNone(normalize_phone("1234567890"))
        self.assertIsNone(normalize_phone("not-a-phone"))

    def test_extract_from_text(self) -> None:
        self.assertEqual(extract_phone_from_text("0949662951"), "+84949662951")
        self.assertEqual(
            extract_phone_from_text("Số điện thoại của mình là 0987 654 321 nhé"),
            "+84987654321",
        )
        self.assertEqual(
            extract_phone_from_text("sdt: 0949.662.951"),
            "+84949662951",
        )
        self.assertEqual(
            extract_phone_from_text("sdt0949662951"),
            "+84949662951",
        )
        self.assertEqual(
            extract_phone_from_text("/register +84987654321"),
            "+84987654321",
        )
        self.assertIsNone(extract_phone_from_text("Đơn hàng 1234567890"))
        self.assertIsNone(extract_phone_from_text("Xin chào bot!"))


class ConfigDotenvTests(unittest.TestCase):
    def test_load_dotenv_parses_values_and_respects_existing_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text(
                "\n".join(
                    [
                        "# Comment line",
                        "ZALO_BOT_TOKEN='123:ABC'",
                        'ZALO_WEBHOOK_SECRET="secret-xyz" # inline comment',
                        "export API_KEY=my-api-key",
                        "PORT=9100",
                        "AUTO_REPLY=false",
                        'REQUEST_PHONE_PROMPT="Line1\\nLine2"',
                    ]
                ),
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                {"PORT": "9200", "HOME": tmpdir},
                clear=True,
            ):
                loaded = load_dotenv(env_path)
                self.assertEqual(loaded, env_path)
                settings = Settings.from_env(load_env_file=False)
                self.assertEqual(settings.bot_token, "123:ABC")
                self.assertEqual(settings.webhook_secret, "secret-xyz")
                self.assertEqual(settings.api_key, "my-api-key")
                self.assertEqual(settings.port, 9200)
                self.assertFalse(settings.auto_reply)
                self.assertEqual(settings.request_phone_prompt, "Line1\nLine2")
                self.assertIsInstance(settings.phone_saved_reply, str)
                self.assertIn("{phone}", settings.phone_saved_reply)
                self.assertEqual(settings.domain, "bot.lug.info.vn")
                self.assertEqual(settings.webhook_url, "https://bot.lug.info.vn/webhook")
                self.assertEqual(
                    settings.db_path,
                    str(Path(tmpdir) / "mise-data" / "lug-zalobot" / "zalobot.db"),
                )


class RepositoryTests(unittest.TestCase):
    def test_upsert_and_lookup_with_apsw(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.db")
            repo = UserRepository(db_path)
            try:
                u1 = repo.upsert_user(
                    user_id="zalo-u-1",
                    chat_id="chat-1",
                    display_name="Nguyen Van A",
                )
                self.assertIsNone(u1.phone_number)

                u2 = repo.upsert_user(
                    user_id="zalo-u-1",
                    chat_id="chat-1",
                    phone_number="0912345678",
                )
                self.assertEqual(u2.phone_number, "+84912345678")

                u3 = repo.upsert_user(
                    user_id="zalo-u-1",
                    chat_id="chat-1",
                    phone_number=None,
                )
                self.assertEqual(u3.phone_number, "+84912345678")

                self.assertEqual(repo.get_by_phone("0912345678"), u3)
                self.assertEqual(repo.get_by_phone("84912345678"), u3)
                self.assertEqual(repo.get_by_phone("+84912345678"), u3)

                u4 = repo.upsert_user(
                    user_id="zalo-u-2",
                    chat_id="chat-2",
                    phone_number="0912345678",
                )
                self.assertEqual(repo.get_by_phone("0912345678"), u4)
                prev = repo.get_by_user_id("zalo-u-1")
                self.assertIsNotNone(prev)
                assert prev is not None
                self.assertIsNone(prev.phone_number)
            finally:
                repo.close()


class AppIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmpdir.name) / "app.db")
        self.settings = Settings(
            bot_token="123456:TEST_TOKEN",
            webhook_secret="my-secret-token",
            api_key="third-party-key",
            db_path=self.db_path,
            auto_reply=True,
        )
        self.fake_bot = _make_fake_bot()
        self.app = create_app(
            settings=self.settings,
            bot=self.fake_bot,
        )

    async def asyncTearDown(self) -> None:
        self.app.repository.close()
        self.tmpdir.cleanup()

    async def test_webhook_stores_user_and_phone_then_third_party_sends(self) -> None:
        status, _, _ = await call_asgi(
            self.app,
            "POST",
            "/webhook",
            headers={"x-bot-api-secret-token": "wrong"},
            json_body={"event_name": "message.text.received"},
        )
        self.assertEqual(status, 403)

        payload_hello = {
            "event_name": "message.text.received",
            "message": {
                "message_id": "m-1",
                "date": 1749632637199,
                "message_type": "CHAT_TEXT",
                "from": {
                    "id": "user-100",
                    "display_name": "Tran Thi B",
                    "is_bot": False,
                },
                "chat": {"id": "chat-100", "chat_type": "PRIVATE"},
                "text": "Chào bot",
            },
        }
        status, _, raw = await call_asgi(
            self.app,
            "POST",
            "/webhook",
            headers={"x-bot-api-secret-token": "my-secret-token"},
            json_body=payload_hello,
        )
        self.assertEqual(status, 200)
        data = json.loads(raw)
        self.assertTrue(data["handled"])
        self.assertFalse(data["phone_captured"])
        self.assertTrue(data["replied"])
        self.assertEqual(data["user"]["user_id"], "user-100")
        self.assertIsNone(data["user"]["phone_number"])

        payload_phone = {
            "event_name": "message.text.received",
            "message": {
                "message_id": "m-2",
                "date": 1749632647199,
                "message_type": "CHAT_TEXT",
                "from": {
                    "id": "user-100",
                    "display_name": "Tran Thi B",
                    "is_bot": False,
                },
                "chat": {"id": "chat-100", "chat_type": "PRIVATE"},
                "text": "SĐT của mình là 0912345678",
            },
        }
        status, _, raw = await call_asgi(
            self.app,
            "POST",
            "/webhook",
            headers={"x-bot-api-secret-token": "my-secret-token"},
            json_body=payload_phone,
        )
        self.assertEqual(status, 200)
        data = json.loads(raw)
        self.assertTrue(data["phone_captured"])
        self.assertEqual(data["user"]["phone_number"], "+84912345678")

        status, _, _ = await call_asgi(
            self.app,
            "POST",
            "/send",
            json_body={"phone": "0912345678", "message": "Hi"},
        )
        self.assertEqual(status, 401)

        self.fake_bot.send_message.reset_mock()
        status, _, raw = await call_asgi(
            self.app,
            "POST",
            "/api/send",
            headers={"Authorization": "Bearer third-party-key"},
            json_body={
                "phone": "84912345678",
                "message": "Đơn hàng #99 đã được xác nhận!",
            },
        )
        self.assertEqual(status, 200)
        send_data = json.loads(raw)
        self.assertTrue(send_data["ok"])
        self.assertEqual(send_data["user_id"], "user-100")
        self.assertEqual(send_data["chat_id"], "chat-100")
        self.assertEqual(send_data["phone_number"], "+84912345678")
        self.assertEqual(send_data["message_id"], "msg-out-123")
        self.fake_bot.send_message.assert_awaited_once_with(
            chat_id="chat-100",
            text="Đơn hàng #99 đã được xác nhận!",
            parse_mode=None,
            reply_to_message_id=None,
        )

        status, _, raw = await call_asgi(
            self.app,
            "GET",
            "/users",
            headers={"X-API-Key": "third-party-key"},
            query_string="phone=0912345678",
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["user"]["user_id"], "user-100")

        status, _, raw = await call_asgi(
            self.app,
            "GET",
            "/api/users/0912345678",
            headers={"X-API-Key": "third-party-key"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["user"]["user_id"], "user-100")

    async def test_webhook_ignores_bot_and_accepts_structured_phone(self) -> None:
        headers = {"x-bot-api-secret-token": "my-secret-token"}

        status, _, raw = await call_asgi(
            self.app,
            "POST",
            "/webhook",
            headers=headers,
            json_body={
                "event_name": "message.text.received",
                "message": {
                    "message_id": "m-bot",
                    "date": 1749632637199,
                    "from": {"id": "bot-1", "is_bot": True},
                    "chat": {"id": "chat-1", "chat_type": "PRIVATE"},
                    "text": "0912345678",
                },
            },
        )
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(raw)["handled"])

        status, _, raw = await call_asgi(
            self.app,
            "POST",
            "/webhook",
            headers=headers,
            json_body={
                "event_name": "user_shared_info",
                "sender": {"id": "user-struct-1"},
                "shared_info": {"phone": "84909111222"},
            },
        )
        self.assertEqual(status, 200)
        data = json.loads(raw)
        self.assertTrue(data["handled"])
        self.assertTrue(data["phone_captured"])
        self.assertEqual(data["user"]["user_id"], "user-struct-1")
        self.assertEqual(data["user"]["phone_number"], "+84909111222")

        status, _, raw = await call_asgi(
            self.app,
            "POST",
            "/webhook",
            headers=headers,
            json_body={
                "ok": True,
                "result": {
                    "event_name": "message.text.received",
                    "message": {
                        "message_id": "m-wrap-1",
                        "date": 1749632637199,
                        "from": {"id": "user-vn-1", "display_name": "VN User", "is_bot": False},
                        "chat": {"id": "chat-vn-1", "chat_type": "PRIVATE"},
                        "text": "0949662951",
                    },
                },
            },
        )
        self.assertEqual(status, 200)
        wrapped = json.loads(raw)
        self.assertTrue(wrapped["handled"])
        self.assertTrue(wrapped["phone_captured"])
        self.assertEqual(wrapped["user"]["phone_number"], "+84949662951")

    async def test_send_error_cases(self) -> None:
        headers = {"X-API-Key": "third-party-key"}

        status, _, _ = await call_asgi(
            self.app,
            "POST",
            "/send",
            headers=headers,
            json_body={"phone": "0999888777", "message": "Hello"},
        )
        self.assertEqual(status, 404)

        status, _, _ = await call_asgi(
            self.app,
            "POST",
            "/send",
            headers=headers,
            json_body={"phone": "abc", "message": "Hello"},
        )
        self.assertEqual(status, 400)

        self.app.repository.upsert_user(
            user_id="u-err",
            chat_id="c-err",
            phone_number="0901112233",
        )
        self.fake_bot.send_message.side_effect = NetworkError("timeout")
        status, _, _ = await call_asgi(
            self.app,
            "POST",
            "/send",
            headers=headers,
            json_body={"phone": "0901112233", "message": "Hello"},
        )
        self.assertEqual(status, 502)

    async def test_real_tcp_server_keepalive(self) -> None:
        """Verify the built-in h11+asyncio server handles real HTTP requests & keep-alive."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()

        lifespan = _LifespanManager(self.app)
        await lifespan.startup()
        server = await asyncio.start_server(
            lambda r, w: _handle_connection(self.app, r, w),
            host="127.0.0.1",
            port=port,
        )
        try:
            async with httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{port}",
                trust_env=False,
            ) as client:
                r1 = await client.get("/health")
                self.assertEqual(r1.status_code, 200)
                health_json = r1.json()
                self.assertTrue(health_json["ok"])
                self.assertEqual(health_json["domain"], "bot.lug.info.vn")
                self.assertEqual(
                    health_json["webhook_url"], "https://bot.lug.info.vn/webhook"
                )

                r2 = await client.post(
                    "/webhook",
                    headers={"X-Bot-Api-Secret-Token": "my-secret-token"},
                    json={
                        "event_name": "message.text.received",
                        "message": {
                            "message_id": "m-tcp-1",
                            "date": 1749632637199,
                            "from": {"id": "u-tcp", "display_name": "TCP User", "is_bot": False},
                            "chat": {"id": "c-tcp", "chat_type": "PRIVATE"},
                            "text": "0933445566",
                        },
                    },
                )
                self.assertEqual(r2.status_code, 200)
                self.assertEqual(r2.json()["user"]["phone_number"], "+84933445566")

                r3 = await client.post(
                    "/send",
                    headers={"X-API-Key": "third-party-key"},
                    json={"phone": "0933445566", "message": "Ping via TCP"},
                )
                self.assertEqual(r3.status_code, 200)
                self.assertEqual(r3.json()["chat_id"], "c-tcp")

                r4 = await client.head("/does-not-exist")
                self.assertEqual(r4.status_code, 404)
                self.assertEqual(r4.content, b"")

                r5 = await client.head("/health")
                self.assertEqual(r5.status_code, 200)
                self.assertEqual(r5.content, b"")

                r6 = await client.get("/health")
                self.assertEqual(r6.status_code, 200)
                self.assertTrue(r6.json()["ok"])
        finally:
            server.close()
            await server.wait_closed()
            await lifespan.shutdown()


if __name__ == "__main__":
    unittest.main()
