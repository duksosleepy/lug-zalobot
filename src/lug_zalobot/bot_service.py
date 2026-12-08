"""Zalo Bot service coordinating webhook handling and outbound messages."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from zalo_bot import Bot, Update
from zalo_bot.error import ZaloError

from .config import Settings
from .db import UserRecord, UserRepository
from .phone import extract_phone_from_text, normalize_phone

logger = logging.getLogger(__name__)


class ServiceError(Exception):
    """Base domain error for the Zalo Bot service."""


class InvalidPhoneError(ServiceError):
    """Raised when a provided phone number cannot be normalized."""


class UserNotFoundError(ServiceError):
    """Raised when no registered user matches the requested phone number."""


class BotNotConfiguredError(ServiceError):
    """Raised when ZALO_BOT_TOKEN / Bot is not configured for outbound calls."""


class BotDeliveryError(ServiceError):
    """Raised when Zalo Bot API rejects or fails to deliver a message."""


@dataclass(frozen=True, slots=True)
class WebhookResult:
    """Outcome of handling an incoming Zalo webhook payload."""

    handled: bool
    event_name: Optional[str]
    user: Optional[UserRecord]
    phone_captured: bool = False
    replied: bool = False
    reason: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": True,
            "handled": self.handled,
            "event_name": self.event_name,
            "phone_captured": self.phone_captured,
            "replied": self.replied,
            "reason": self.reason,
            "user": self.user.to_dict() if self.user else None,
        }


@dataclass(frozen=True, slots=True)
class SendResult:
    """Outcome of sending a message to a user looked up by phone number."""

    user: UserRecord
    message_id: Optional[str]
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": True,
            "user_id": self.user.user_id,
            "chat_id": self.user.chat_id,
            "phone_number": self.user.phone_number,
            "message_id": self.message_id,
            "text": self.text,
        }


def _extract_nested_phone(payload: Mapping[str, Any]) -> Optional[str]:
    """Check structured fields where a phone number may appear in webhook payloads."""
    message = payload.get("message") if isinstance(payload.get("message"), Mapping) else {}
    from_obj = message.get("from") if isinstance(message.get("from"), Mapping) else {}
    sender_obj = payload.get("sender") if isinstance(payload.get("sender"), Mapping) else {}
    user_obj = payload.get("user") if isinstance(payload.get("user"), Mapping) else {}
    shared_info = (
        payload.get("shared_info")
        if isinstance(payload.get("shared_info"), Mapping)
        else {}
    )
    contact_obj = (
        message.get("contact") if isinstance(message.get("contact"), Mapping) else {}
    )

    candidates = (
        from_obj.get("phone_number"),
        from_obj.get("phone"),
        sender_obj.get("phone_number"),
        sender_obj.get("phone"),
        user_obj.get("phone_number"),
        user_obj.get("phone"),
        shared_info.get("phone"),
        shared_info.get("phone_number"),
        contact_obj.get("phone_number"),
        contact_obj.get("phone"),
        message.get("phone_number"),
        message.get("phone"),
        payload.get("phone_number"),
        payload.get("phone"),
    )
    for raw in candidates:
        if isinstance(raw, (str, int)):
            normalized = normalize_phone(str(raw))
            if normalized is not None:
                return normalized
    return None


class ZaloBotService:
    """Handles incoming Zalo webhook events and outbound message delivery."""

    def __init__(
        self,
        *,
        settings: Settings,
        repository: UserRepository,
        bot: Optional[Bot] = None,
    ) -> None:
        self.settings = settings
        self.repository = repository
        if bot is not None:
            self.bot: Optional[Bot] = bot
        elif settings.bot_token:
            self.bot = Bot(token=settings.bot_token, base_url=settings.zalo_base_url)
        else:
            self.bot = None

    async def startup(self) -> None:
        """Initialize the underlying Zalo Bot HTTP client when a token is configured."""
        if self.bot is None:
            logger.warning(
                "ZALO_BOT_TOKEN is not configured; webhook storage works, "
                "but outbound Bot API calls will fail until configured."
            )
            return
        try:
            await self.bot.initialize()
        except Exception as exc:
            logger.warning("Bot.initialize() could not verify getMe on startup: %s", exc)

    async def shutdown(self) -> None:
        """Close the underlying Zalo Bot HTTP client and APSW repository."""
        if self.bot is not None:
            try:
                if getattr(self.bot, "_initialized", False):
                    await self.bot.shutdown()
                elif hasattr(self.bot, "_request"):
                    for req in self.bot._request:
                        await req.shutdown()
            except Exception as exc:
                logger.warning("Error while shutting down Zalo Bot client: %s", exc)
        self.repository.close()

    def _parse_update(
        self, payload: Mapping[str, Any]
    ) -> tuple[
        Optional[str],
        Optional[str],
        Optional[str],
        Optional[str],
        Optional[str],
        Optional[str],
        bool,
    ]:
        """Extract ``(event_name, user_id, chat_id, display_name, account_name, text, is_bot)``."""
        if isinstance(payload.get("result"), Mapping) and "message" not in payload:
            payload = payload["result"]

        event_name = payload.get("event_name")
        update: Optional[Update] = None
        try:
            update = Update.de_json(dict(payload), self.bot)
        except Exception as exc:
            logger.debug("Update.de_json fallback on payload: %s", exc)

        if update is not None and update.message is not None:
            msg = update.message
            user = update.effective_user
            user_id = str(user.id) if user and user.id is not None else None
            chat_id = str(msg.chat.id) if msg.chat and msg.chat.id is not None else user_id
            display_name = user.display_name if user else None
            account_name = user.account_name if user else None
            is_bot = bool(user.is_bot) if user and user.is_bot is not None else False
            return (
                update.event_name or event_name,
                user_id,
                chat_id,
                display_name,
                account_name,
                msg.text or msg.caption,
                is_bot,
            )

        msg_raw = payload.get("message") if isinstance(payload.get("message"), Mapping) else {}
        from_raw = msg_raw.get("from") if isinstance(msg_raw.get("from"), Mapping) else {}
        if not from_raw and isinstance(payload.get("sender"), Mapping):
            from_raw = payload["sender"]
        chat_raw = msg_raw.get("chat") if isinstance(msg_raw.get("chat"), Mapping) else {}

        raw_uid = from_raw.get("id") or payload.get("user_id")
        raw_cid = chat_raw.get("id") or msg_raw.get("chat_id") or raw_uid
        user_id = str(raw_uid) if raw_uid is not None else None
        chat_id = str(raw_cid) if raw_cid is not None else None
        display_name = from_raw.get("display_name")
        account_name = from_raw.get("account_name")
        text = msg_raw.get("text") or msg_raw.get("caption")
        is_bot = bool(from_raw.get("is_bot", False))
        return event_name, user_id, chat_id, display_name, account_name, text, is_bot

    async def handle_webhook_event(self, payload: Mapping[str, Any]) -> WebhookResult:
        """Process a parsed JSON webhook payload from Zalo Bot Platform."""
        (
            event_name,
            user_id,
            chat_id,
            display_name,
            account_name,
            text,
            is_bot,
        ) = self._parse_update(payload)

        if is_bot:
            return WebhookResult(
                handled=False,
                event_name=event_name,
                user=None,
                reason="ignored_bot_message",
            )

        if not user_id or not chat_id:
            return WebhookResult(
                handled=False,
                event_name=event_name,
                user=None,
                reason="no_sender_in_event",
            )

        phone_number = _extract_nested_phone(payload)
        if phone_number is None and isinstance(text, str):
            phone_number = extract_phone_from_text(text)

        record = self.repository.upsert_user(
            user_id=user_id,
            chat_id=chat_id,
            phone_number=phone_number,
            display_name=display_name,
            account_name=account_name,
        )
        phone_captured = phone_number is not None

        replied = False
        if self.settings.auto_reply and self.bot is not None:
            reply_text: Optional[str] = None
            if phone_captured and record.phone_number:
                reply_text = self.settings.phone_saved_reply.format(
                    phone=record.phone_number
                )
            elif record.phone_number is None:
                reply_text = self.settings.request_phone_prompt

            if reply_text:
                try:
                    await self.bot.send_message(chat_id=record.chat_id, text=reply_text)
                    replied = True
                except ZaloError as exc:
                    logger.warning(
                        "Failed to send auto-reply to chat_id=%s: %s",
                        record.chat_id,
                        exc,
                    )
                except Exception as exc:
                    logger.exception(
                        "Unexpected error sending auto-reply to chat_id=%s: %s",
                        record.chat_id,
                        exc,
                    )

        logger.info(
            "Processed webhook event=%s user_id=%s phone_captured=%s replied=%s",
            event_name,
            user_id,
            phone_captured,
            replied,
        )

        return WebhookResult(
            handled=True,
            event_name=event_name,
            user=record,
            phone_captured=phone_captured,
            replied=replied,
        )

    async def send_message_by_phone(
        self,
        *,
        phone_number: str,
        text: str,
        parse_mode: Optional[str] = None,
        reply_to_message_id: Optional[str] = None,
    ) -> SendResult:
        """Look up a user by phone number and send them a Zalo message via the bot."""
        normalized = normalize_phone(phone_number)
        if normalized is None:
            raise InvalidPhoneError(f"Invalid phone number: {phone_number!r}")

        user = self.repository.get_by_phone(normalized)
        if user is None:
            raise UserNotFoundError(
                f"No user found in database for phone number {normalized}"
            )

        if self.bot is None:
            raise BotNotConfiguredError(
                "ZALO_BOT_TOKEN is not configured; cannot send Zalo messages."
            )

        try:
            sent = await self.bot.send_message(
                chat_id=user.chat_id,
                text=text,
                parse_mode=parse_mode,
                reply_to_message_id=reply_to_message_id,
            )
        except ZaloError as exc:
            raise BotDeliveryError(f"Zalo Bot API error: {exc}") from exc

        message_id = getattr(sent, "message_id", None) if sent is not None else None
        return SendResult(user=user, message_id=message_id, text=text)
