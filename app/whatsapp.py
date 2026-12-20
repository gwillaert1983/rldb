"""WhatsApp click-to-chat links (wa.me) with a prefilled, still editable message."""
import re
from urllib.parse import quote

DEFAULT_TEMPLATE = "Hallo {naam}, ik zag je advertentie op Redlights. Wanneer ben je beschikbaar?"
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


def wa_message(template: str | None, name: str | None) -> str:
    text = (template or "").strip() or DEFAULT_TEMPLATE
    name = (name or "").strip()
    if not name:
        text = re.sub(r"\s*\{naam\}", "", text)
    return text.replace("{naam}", name).strip()


def wa_link(number: str | None, template: str | None, name: str | None) -> str:
    digits = wa_number(number)
    if not digits:
        return ""
    return f"https://wa.me/{digits}?text={quote(wa_message(template, name), safe='')}"
