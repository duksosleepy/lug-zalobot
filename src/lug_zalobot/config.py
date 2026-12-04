"""Application configuration loaded from ``.env`` files and environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Union

from zalo_bot.constants import BASE_URL

DEFAULT_DB_PATH = "~/mise-data/lug-zalobot/zalobot.db"
DEFAULT_DOMAIN = "bot.lug.info.vn"
DEFAULT_REQUEST_PHONE_PROMPT = (
    "Vui lòng gửi số điện thoại của bạn (ví dụ: 0912345678) để hoàn tất liên kết tài khoản."
)
DEFAULT_PHONE_SAVED_REPLY = (
    "Đã lưu số điện thoại {phone} thành công. Bạn đã sẵn sàng nhận thông báo từ hệ thống."
)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _unquote_env_value(raw: str) -> str:
    value = raw.strip()
    if value and value[0] in {"'", '"'}:
        quote = value[0]
        chars: list[str] = []
        escaped = False
        for ch in value[1:]:
            if quote == '"' and escaped:
                escape_map = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\"}
                chars.append(escape_map.get(ch, f"\\{ch}"))
                escaped = False
                continue
            if quote == '"' and ch == "\\":
                escaped = True
                continue
            if ch == quote:
                return "".join(chars)
            chars.append(ch)
        return value
    for idx, ch in enumerate(value):
        if ch == "#" and (idx == 0 or value[idx - 1].isspace()):
            return value[:idx].rstrip()
    return value


def load_dotenv(
    env_file: Optional[Union[str, Path]] = None,
    *,
    override: bool = False,
) -> Optional[Path]:
    """Load environment variables from a ``.env`` file into ``os.environ``.

    Search order when ``env_file`` is ``None``:
    1. ``ENV_FILE`` environment variable (if set)
    2. ``.env`` in the current working directory
    3. ``.env`` in the project root (two levels above this package)

    Existing environment variables are preserved unless ``override=True``.
    Returns the loaded :class:`Path`, or ``None`` if no file was found.
    """
    candidates: list[Path] = []
    if env_file is not None:
        candidates.append(Path(env_file))
    else:
        env_override = os.getenv("ENV_FILE", "").strip()
        if env_override:
            candidates.append(Path(env_override))
        candidates.append(Path.cwd() / ".env")
        candidates.append(Path(__file__).resolve().parents[2] / ".env")

    target: Optional[Path] = None
    for candidate in candidates:
        if candidate.is_file():
            target = candidate
            break
    if target is None:
        return None

    for raw_line in target.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        key, raw_val = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        value = _unquote_env_value(raw_val)
        if override or key not in os.environ:
            os.environ[key] = value

    return target


@dataclass(frozen=True, slots=True)
class Settings:
    """Runtime settings for the Zalo Bot MicroPie service."""

    bot_token: str = ""
    zalo_base_url: str = BASE_URL
    webhook_secret: str = ""
    api_key: str = ""
    db_path: str = DEFAULT_DB_PATH
    domain: str = DEFAULT_DOMAIN
    webhook_url: str = f"https://{DEFAULT_DOMAIN}/webhook"
    host: str = "0.0.0.0"
    port: int = 8000
    auto_reply: bool = True
    request_phone_prompt: str = DEFAULT_REQUEST_PHONE_PROMPT
    phone_saved_reply: str = DEFAULT_PHONE_SAVED_REPLY

    @classmethod
    def from_env(
        cls,
        env_file: Optional[Union[str, Path]] = None,
        *,
        load_env_file: bool = True,
    ) -> "Settings":
        """Build settings from ``.env`` (if present) and environment variables."""
        if load_env_file:
            load_dotenv(env_file)

        port_raw = os.getenv("PORT", "8000").strip()
        try:
            port = int(port_raw)
        except ValueError as exc:
            raise ValueError(f"Invalid PORT value: {port_raw!r}") from exc

        raw_db_path = (
            os.getenv("DB_PATH", DEFAULT_DB_PATH).strip() or DEFAULT_DB_PATH
        )
        db_path = (
            ":memory:"
            if raw_db_path == ":memory:"
            else str(Path(raw_db_path).expanduser())
        )

        domain = os.getenv("DOMAIN", DEFAULT_DOMAIN).strip() or DEFAULT_DOMAIN
        webhook_url = (
            os.getenv("WEBHOOK_URL", "").strip() or f"https://{domain}/webhook"
        )

        return cls(
            bot_token=os.getenv("ZALO_BOT_TOKEN", "").strip(),
            zalo_base_url=os.getenv("ZALO_BASE_URL", BASE_URL).strip() or BASE_URL,
            webhook_secret=os.getenv("ZALO_WEBHOOK_SECRET", "").strip(),
            api_key=os.getenv("API_KEY", "").strip(),
            db_path=db_path,
            domain=domain,
            webhook_url=webhook_url,
            host=os.getenv("HOST", "0.0.0.0").strip() or "0.0.0.0",
            port=port,
            auto_reply=_env_bool("AUTO_REPLY", True),
            request_phone_prompt=os.getenv(
                "REQUEST_PHONE_PROMPT",
                DEFAULT_REQUEST_PHONE_PROMPT,
            ),
            phone_saved_reply=os.getenv(
                "PHONE_SAVED_REPLY",
                DEFAULT_PHONE_SAVED_REPLY,
            ),
        )
