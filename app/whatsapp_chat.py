"""Reading a WhatsApp chat export ("Exporteer chat"), as zip, as .txt or as pasted text.

iPhone : [20/12/2026, 14:03:22] Naam: tekst        (zip with _chat.txt)
Android: 20/12/2026 14:03 - Naam: tekst            (.txt, or zip with it)

Only the text is kept; photos and voice messages in the zip are never stored.
"""
import io
import re
import zipfile
from collections import Counter
from datetime import datetime

from app.phone import looks_like_phone, phone_core

MAX_UPLOAD = 60 * 1024 * 1024
MAX_TEXT = 10 * 1024 * 1024

_DATE = r"(\d{1,4})[/.\-](\d{1,2})[/.\-](\d{1,4}),?"
_TIME = r"(\d{1,2})[:.](\d{2})(?:[:.](\d{2}))?(?:\s?([AaPp])\.?\s?[Mm]\.?)?"
_IOS = re.compile(rf"^\[{_DATE}\s+{_TIME}\]\s(.*)$")
_ANDROID = re.compile(rf"^{_DATE}\s+{_TIME}\s-\s(.*)$")
_INVISIBLE = re.compile(r"[\u200b\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
_FILE_NAME = re.compile(r"^whatsapp[ -]chat(?: - | met | with )(.+?)(?:\s*\(\d+\))?\.(?:zip|txt)$", re.I)
_NOTICE = re.compile(r"end-to-end|eind-tot-eind", re.I)


class ChatError(ValueError):
    """Message is shown to the user."""


def read_export(data: bytes, filename: str = "") -> str:
    """The chat text out of an uploaded .zip or .txt."""
    if data[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                names = [i for i in z.infolist() if i.filename.lower().endswith(".txt") and not i.filename.startswith("__MACOSX")]
                names.sort(key=lambda i: not i.filename.lower().endswith("_chat.txt"))
                if not names:
                    raise ChatError("In deze zip zit geen WhatsApp-gesprek.")
                with z.open(names[0]) as f:      # read at most MAX_TEXT, whatever the header claims
                    data = f.read(MAX_TEXT + 1)
        except (zipfile.BadZipFile, NotImplementedError, RuntimeError):
            raise ChatError("Deze zip is beschadigd of beveiligd.")
    if len(data) > MAX_TEXT:
        raise ChatError("Dit gesprek is te groot.")
    return data.decode("utf-8", errors="replace")


def parse_chat(text: str) -> list[tuple[datetime, str, str]]:
    """[(time, sender, text)], in the order of the export. System lines have no sender and are dropped."""
    rows: list[list] = []      # [date parts, time, sender, text]
    current = None
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = _INVISIBLE.sub("", line).replace("\u202f", " ").replace("\u00a0", " ")
        m = _IOS.match(line) or _ANDROID.match(line)
        if not m:
            if current is not None:
                current[3] += "\n" + line
            continue
        a, b, c, hour, minute, second, half, rest = m.groups()
        sender, sep, body = rest.partition(": ")
        if not sep and rest.endswith(":"):
            sender, sep, body = rest[:-1], ":", ""
        hour = int(hour)
        if half:
            hour = hour % 12 + (12 if half.lower() == "p" else 0)
        # A line without a sender ("X is toegevoegd") also ends the previous message
        current = [(a, b, c), (hour, int(minute), int(second or 0)), sender.strip() if sep else "", body]
        if sep and not (len(rows) < 3 and _NOTICE.search(body)):
            rows.append(current)

    # Day first, unless the dates prove otherwise (US phones)
    month_first = any(len(a) <= 2 and int(b) > 12 for (a, b, _), *_ in rows)
    out = []
    for (a, b, c), time, sender, body in rows:
        if len(a) == 4:
            year, month, day = a, b, c
        elif month_first:
            month, day, year = a, b, c
        else:
            day, month, year = a, b, c
        year = int(year) + (2000 if len(year) <= 2 else 0)
        try:
            out.append((datetime(year, int(month), int(day), *time), sender, body.strip()))
        except ValueError:
            continue
    return out


def contact_from_filename(filename: str) -> str:
    m = _FILE_NAME.match(_INVISIBLE.sub("", filename or "").strip())
    return m.group(1).strip() if m else ""


def find_other(senders: list[str], filename: str, phones: set[str], own_names: set[str]) -> str | None:
    """Which sender is the contact ("" = only own messages)? None if it can't be told.
    `phones` are cores (phone_core)."""
    if len(senders) == 1 and senders[0] in own_names:
        return ""
    for s in senders:
        if looks_like_phone(s) and phone_core(s) in phones:
            return s
    contact = contact_from_filename(filename)
    if contact in senders:
        return contact
    mine = [s for s in senders if s in own_names]
    if len(mine) == 1 and len(senders) == 2:
        return next(s for s in senders if s != mine[0])
    return None


def merge(old: list[list], new: list[list]) -> tuple[list[list], int]:
    """Add the messages of a newer export to the stored ones; returns (all, number added).

    Rows are [iso time, 1 if mine, text]. Compared per minute: pasted messages have no seconds.
    Equal messages within one minute are counted, so both stay.
    """
    def key(row):
        return row[0][:16], row[1], row[2]

    have = Counter(map(key, old))
    added = []
    for row in new:
        if have[key(row)]:
            have[key(row)] -= 1
        else:
            added.append(row)
    return sorted(old + added, key=lambda r: r[0]), len(added)
