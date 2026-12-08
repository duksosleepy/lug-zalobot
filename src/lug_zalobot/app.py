"""MicroPie ASGI application exposing the Zalo webhook and third-party send API."""

from __future__ import annotations

import hmac
from typing import Any, Optional, Tuple

from micropie import App
from zalo_bot import Bot

from .bot_service import (
    BotDeliveryError,
    BotNotConfiguredError,
    InvalidPhoneError,
    UserNotFoundError,
    ZaloBotService,
)
from .config import Settings
from .db import UserRepository

JsonResponse = Tuple[int, dict[str, Any]]


def _safe_equals(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


class ZaloBotApp(App):
    """MicroPie ASGI application for Zalo Bot webhook and third-party trigger API."""

    def __init__(
        self,
        *,
        settings: Optional[Settings] = None,
        repository: Optional[UserRepository] = None,
        bot: Optional[Bot] = None,
        service: Optional[ZaloBotService] = None,
    ) -> None:
        super().__init__()
        self.settings = settings or Settings.from_env()
        if service is not None:
            self.service = service
            self.repository = service.repository
        else:
            self.repository = repository or UserRepository(self.settings.db_path)
            self.service = ZaloBotService(
                settings=self.settings,
                repository=self.repository,
                bot=bot,
            )

        self.startup_handlers.append(self.service.startup)
        self.shutdown_handlers.append(self.service.shutdown)

    def _require_method(self, *allowed: str) -> Optional[JsonResponse]:
        if self.request.method not in allowed:
            return (
                405,
                {
                    "ok": False,
                    "error": f"Method {self.request.method} not allowed; expected {', '.join(allowed)}",
                },
            )
        return None

    def _check_api_key(self) -> Optional[JsonResponse]:
        expected = self.settings.api_key
        if not expected:
            return None

        provided = self.request.headers.get("x-api-key", "").strip()
        if not provided:
            auth = self.request.headers.get("authorization", "").strip()
            if auth.lower().startswith("bearer "):
                provided = auth[7:].strip()

        if not provided or not _safe_equals(provided, expected):
            return (401, {"ok": False, "error": "Unauthorized: invalid API key"})
        return None

    def _check_webhook_secret(self) -> Optional[JsonResponse]:
        expected = self.settings.webhook_secret
        if not expected:
            return None

        provided = self.request.headers.get("x-bot-api-secret-token", "").strip()
        if not provided or not _safe_equals(provided, expected):
            return (403, {"ok": False, "error": "Forbidden: invalid webhook secret token"})
        return None

    async def index(self) -> JsonResponse:
        """Basic service overview endpoint."""
        return await self.health()

    async def health(self) -> JsonResponse:
        """Health check endpoint."""
        if err := self._require_method("GET", "HEAD"):
            return err
        return (
            200,
            {
                "ok": True,
                "service": "lug-zalobot",
                "domain": self.settings.domain,
                "webhook_url": self.settings.webhook_url,
                "bot_configured": self.service.bot is not None,
                "endpoints": {
                    "webhook": "POST /webhook",
                    "send": "POST /send",
                    "users": "GET /users",
                    "health": "GET /health",
                },
            },
        )

    async def webhook(self) -> JsonResponse:
        """Receive Zalo Bot webhook events, capture user ID/phone, and store via APSW."""
        if err := self._require_method("POST"):
            return err
        if err := self._check_webhook_secret():
            return err

        payload = self.request.json()
        if not isinstance(payload, dict) or not payload:
            return (400, {"ok": False, "error": "Expected a non-empty JSON object payload"})

        result = await self.service.handle_webhook_event(payload)
        return (200, result.to_dict())

    async def send(self) -> JsonResponse:
        """Third-party API endpoint to trigger a Zalo message by user phone number."""
        if err := self._require_method("POST"):
            return err
        if err := self._check_api_key():
            return err

        raw_json = self.request.json()
        body = raw_json if isinstance(raw_json, dict) else {}

        phone = (
            body.get("phone")
            or body.get("phone_number")
            or self.request.form("phone")
            or self.request.form("phone_number")
        )
        message = (
            body.get("message")
            or body.get("text")
            or self.request.form("message")
            or self.request.form("text")
        )
        parse_mode = body.get("parse_mode") or self.request.form("parse_mode")
        reply_to_message_id = body.get("reply_to_message_id") or self.request.form(
            "reply_to_message_id"
        )

        if not isinstance(phone, str) or not phone.strip():
            return (400, {"ok": False, "error": "Missing required field 'phone'"})
        if not isinstance(message, str) or not message.strip():
            return (400, {"ok": False, "error": "Missing required field 'message'"})

        try:
            result = await self.service.send_message_by_phone(
                phone_number=phone,
                text=message,
                parse_mode=str(parse_mode) if parse_mode else None,
                reply_to_message_id=(
                    str(reply_to_message_id) if reply_to_message_id else None
                ),
            )
        except InvalidPhoneError as exc:
            return (400, {"ok": False, "error": str(exc)})
        except UserNotFoundError as exc:
            return (404, {"ok": False, "error": str(exc)})
        except BotNotConfiguredError as exc:
            return (503, {"ok": False, "error": str(exc)})
        except BotDeliveryError as exc:
            return (502, {"ok": False, "error": str(exc)})

        return (200, result.to_dict())

    async def send_message(self) -> JsonResponse:
        """Alias for ``POST /send``."""
        return await self.send()

    async def users(self, phone: Optional[str] = None) -> JsonResponse:
        """Inspect registered users (or look up a single user by phone number)."""
        if err := self._require_method("GET"):
            return err
        if err := self._check_api_key():
            return err

        lookup_phone = phone or self.request.query("phone")
        if lookup_phone:
            record = self.repository.get_by_phone(lookup_phone)
            if record is None:
                return (
                    404,
                    {"ok": False, "error": f"No user found for phone {lookup_phone!r}"},
                )
            return (200, {"ok": True, "user": record.to_dict()})

        limit_raw = self.request.query("limit", "100")
        offset_raw = self.request.query("offset", "0")
        try:
            limit = max(1, min(500, int(limit_raw or "100")))
            offset = max(0, int(offset_raw or "0"))
        except ValueError:
            return (400, {"ok": False, "error": "Invalid pagination parameters"})

        records = self.repository.list_users(limit=limit, offset=offset)
        return (
            200,
            {
                "ok": True,
                "count": len(records),
                "users": [r.to_dict() for r in records],
            },
        )

    async def api(self, *path_parts: str) -> JsonResponse:
        """Expose ``/api/*`` aliases (``/api/webhook``, ``/api/send``, ``/api/users``, ``/api/health``)."""
        if not path_parts:
            return await self.health()

        action = path_parts[0]
        rest = path_parts[1:]
        if action == "health" and not rest:
            return await self.health()
        if action == "webhook" and not rest:
            return await self.webhook()
        if action in {"send", "send_message"} and not rest:
            return await self.send()
        if action == "users":
            if len(rest) == 0:
                return await self.users()
            if len(rest) == 1:
                return await self.users(rest[0])
        return (404, {"ok": False, "error": "404 Not Found"})


def create_app(
    *,
    settings: Optional[Settings] = None,
    repository: Optional[UserRepository] = None,
    bot: Optional[Bot] = None,
) -> ZaloBotApp:
    """Factory for creating a configured MicroPie :class:`ZaloBotApp`."""
    return ZaloBotApp(settings=settings, repository=repository, bot=bot)
