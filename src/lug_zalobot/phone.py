"""Phone number normalization and extraction helpers."""

from __future__ import annotations

import re
from typing import Optional

_PHONE_CANDIDATE_RE = re.compile(
    r"(?<!\w)(\+?\d[\d\s.\-()]{7,18}\d)(?!\w)"
)


def normalize_phone(raw: str, default_country_code: str = "84") -> Optional[str]:
    """Normalize a phone number to canonical E.164 format (e.g. ``+84912345678``).

    Returns ``None`` if the input cannot be parsed as a valid phone number.
    """
    if not raw or not isinstance(raw, str):
        return None

    stripped = raw.strip()
    if not stripped:
        return None

    cleaned = re.sub(r"[\s.\-()]+", "", stripped)
    if cleaned.startswith("00") and len(cleaned) > 4:
        cleaned = "+" + cleaned[2:]

    if cleaned.startswith("+"):
        digits = cleaned[1:]
        if not digits.isdigit() or not (8 <= len(digits) <= 15):
            return None
        if digits.startswith("0"):
            return None
        return f"+{digits}"

    if not cleaned.isdigit():
        return None

    if cleaned.startswith("0"):
        national = cleaned[1:]
        if not (8 <= len(national) <= 10) or national.startswith("0"):
            return None
        return f"+{default_country_code}{national}"

    if cleaned.startswith(default_country_code) and 10 <= len(cleaned) <= 12:
        national = cleaned[len(default_country_code) :]
        if national.startswith("0"):
            national = national[1:]
        if 8 <= len(national) <= 10:
            return f"+{default_country_code}{national}"

    if 8 <= len(cleaned) <= 15:
        return f"+{cleaned}"

    return None


def extract_phone_from_text(text: str, default_country_code: str = "84") -> Optional[str]:
    """Extract and normalize the first valid phone number found in a message."""
    if not text:
        return None

    for match in _PHONE_CANDIDATE_RE.finditer(text):
        candidate = match.group(1)
        normalized = normalize_phone(candidate, default_country_code=default_country_code)
        if normalized is not None:
            return normalized
    return None
