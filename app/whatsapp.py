"""WhatsApp click-to-chat links (wa.me) with a prefilled, still editable message."""
import re
from urllib.parse import quote

DEFAULT_TEMPLATES = {
    "nl": "Hallo {naam}, ik zag je advertentie op Redlights. Wanneer ben je beschikbaar?",
    "en": "Hi {naam}, I saw your ad on Redlights. When are you available?",
}
DUTCH_COUNTRIES = {"België", "Nederland"}   # values of extra_data.nationality
MAX_TEMPLATE_LENGTH = 1000


def wa_number(raw: str | None) -> str:
    """International digits as wa.me wants them (no +, no leading zeros); "" if unusable."""
    raw = (raw or "").strip()
    digits = re.sub(r"\D", "", raw)
    if digits.startswith("00"):
        digits = digits[2:]
    elif digits.startswith("0") and not raw.startswith("+"):
        digits = "32" + digits[1:]   # Belgian national notation
    return digits if 8 <= len(digits) <= 15 else ""


def wa_language(extra: dict) -> str:
    """"nl" if the profile speaks Dutch or comes from Belgium/the Netherlands, else "en"."""
    languages = extra.get("languages") or ""
    if isinstance(languages, str):
        languages = languages.split(",")
    if "Nederlands" in {str(item).strip() for item in languages}:
        return "nl"
    return "nl" if str(extra.get("nationality") or "").strip() in DUTCH_COUNTRIES else "en"


def wa_message(template: str | None, name: str | None, lang: str = "nl") -> str:
    text = (template or "").strip() or DEFAULT_TEMPLATES[lang]
    name = (name or "").strip()
    if not name:
        text = re.sub(r"\s*\{naam\}", "", text)
    return text.replace("{naam}", name).strip()


def wa_link(number: str | None, template: str | None, name: str | None, lang: str = "nl") -> str:
    digits = wa_number(number)
    if not digits:
        return ""
    return f"https://wa.me/{digits}?text={quote(wa_message(template, name, lang), safe='')}"
