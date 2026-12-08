"""Phone number normalization and extraction helpers powered by ``phonenumbers``."""

from __future__ import annotations

import re
import unicodedata
from typing import Optional

import phonenumbers
from phonenumbers import Leniency, NumberParseException, PhoneNumberFormat, PhoneNumberMatcher

DEFAULT_REGION = "VN"
_LOOSE_CANDIDATE_RE = re.compile(r"\+?\d[\d\s.\-()]{7,18}\d")
_HAS_ALPHA_RE = re.compile(r"[^\W\d_]", re.UNICODE)


def _strip_invisible_chars(text: str) -> str:
    """Remove invisible Unicode format characters (e.g. bidi marks, zero-width spaces)."""
    return "".join(ch for ch in text if unicodedata.category(ch) != "Cf")


def _resolve_region(
    default_country_code: str = "84",
    default_region: Optional[str] = None,
) -> str:
    if default_region:
        return default_region.strip().upper()
    code_str = (default_country_code or "").strip().lstrip("+")
    if code_str.isdigit():
        region = phonenumbers.region_code_for_country_code(int(code_str))
        if region and region != "ZZ":
            return region
    return DEFAULT_REGION


def _parse_and_format(raw: str, region: Optional[str]) -> Optional[str]:
    try:
        parsed = phonenumbers.parse(raw, region)
    except NumberParseException:
        return None
    if not phonenumbers.is_valid_number(parsed):
        return None
    return phonenumbers.format_number(parsed, PhoneNumberFormat.E164)


def normalize_phone(
    raw: str,
    default_country_code: str = "84",
    *,
    default_region: Optional[str] = None,
) -> Optional[str]:
    """Normalize a phone number to canonical E.164 format (e.g. ``+84949662951``).

    Uses ``phonenumbers`` (Google's libphonenumber) with Vietnam (``VN``) as the
    default region. Returns ``None`` if the input is not a valid phone number.
    """
    if not raw or not isinstance(raw, str):
        return None

    cleaned = _strip_invisible_chars(raw).strip()
    if not cleaned or _HAS_ALPHA_RE.search(cleaned):
        return None

    region = _resolve_region(default_country_code, default_region)
    formatted = _parse_and_format(cleaned, region)
    if formatted is not None:
        return formatted

    digits_only = re.sub(r"[\s.\-()]+", "", cleaned)
    if digits_only.isdigit() and not digits_only.startswith("0") and 8 <= len(digits_only) <= 15:
        return _parse_and_format(f"+{digits_only}", None)

    return None


def extract_phone_from_text(
    text: str,
    default_country_code: str = "84",
    *,
    default_region: Optional[str] = None,
) -> Optional[str]:
    """Extract and normalize the first valid phone number found in a chat message."""
    if not text or not isinstance(text, str):
        return None

    cleaned = _strip_invisible_chars(text).strip()
    if not cleaned:
        return None

    region = _resolve_region(default_country_code, default_region)

    direct = normalize_phone(
        cleaned,
        default_country_code=default_country_code,
        default_region=region,
    )
    if direct is not None:
        return direct

    for match in PhoneNumberMatcher(cleaned, region, leniency=Leniency.VALID):
        if phonenumbers.is_valid_number(match.number):
            return phonenumbers.format_number(match.number, PhoneNumberFormat.E164)

    for regex_match in _LOOSE_CANDIDATE_RE.finditer(cleaned):
        normalized = normalize_phone(
            regex_match.group(0),
            default_country_code=default_country_code,
            default_region=region,
        )
        if normalized is not None:
            return normalized

    return None
