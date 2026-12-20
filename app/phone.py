"""Finding a phone number back, however it was typed.

Stored numbers are international ("+32470123456"). phone_core() reduces any notation to the
part they all share: 0470/12.34.56, +32 (0)470 12 34 56, 0032470123456 and 470123456 → 470123456.
"""
import re

from sqlalchemy import func, or_

from app.models import Advertisement, Profile

MIN_DIGITS = 4        # fewer matches half the database
FULL_LENGTH = 8       # from here on it is a whole number, also worth looking for in texts
# Neighbours, countries profiles come from; the longest first so 352 wins from 35…
COUNTRY_CODES = ("351", "352", "353", "355", "359", "370", "371", "373", "380", "385", "420", "421",
                 "30", "31", "32", "33", "34", "36", "39", "40", "41", "43", "44", "45", "46", "47", "48", "49",
                 "55", "57", "58", "66", "90")


def phone_core(raw: str | None) -> str:
    raw = re.sub(r"\(\s*0\s*\)", "", raw or "")          # +32 (0)470 → +32 470
    digits = re.sub(r"[^0-9]", "", raw)
    international = bool(re.match(r"[^0-9]*\+", raw))
    if digits.startswith("00"):
        digits, international = digits[2:], True
    elif digits.startswith("0") and not international:
        return digits[1:]
    if international or len(digits) >= 11:
        for code in COUNTRY_CODES:
            rest = digits[len(code):].lstrip("0")
            if digits.startswith(code) and len(rest) >= MIN_DIGITS:
                return rest
    return digits


def looks_like_phone(text: str | None) -> bool:
    """Only digits and phone punctuation, at least 6 digits (so "25" or "170" stays a text search)."""
    text = re.sub(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069]", "", text or "").strip()   # pasted from WhatsApp
    return bool(re.fullmatch(r"[0-9\s+()./\-\u2010-\u2015]+", text)) and len(re.sub(r"[^0-9]", "", text)) >= 6


def phone_matches(core: str):
    """SQL condition: the profile's own phone or WhatsApp number contains `core`."""
    return or_(
        Profile.phone.like(f"%{core}%"),
        func.json_extract(Profile.extra_data, "$.whatsapp").like(f"%{core}%"),
    )


def text_matches(core: str):
    """SQL condition: a description (profile or advertisement) mentions the number, in any notation."""
    def squeezed(column):
        for ch in (" ", ".", "/", "-", "(", ")", "\u00a0"):
            column = func.replace(column, ch, "")
        return column

    return or_(
        squeezed(Profile.bio).like(f"%{core}%"),
        Profile.advertisements.any(squeezed(Advertisement.description).like(f"%{core}%")),
    )
