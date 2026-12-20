"""Personal notes and imported WhatsApp chats of a profile (card "Mijn notities")."""
import json
from datetime import datetime

from fastapi import APIRouter, Body, Depends, File, Form, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.dependencies import get_db, require_login
from app.models import Profile, ProfileNote, Visit, WhatsappChat
from app.phone import looks_like_phone, phone_core
from app.whatsapp_chat import MAX_TEXT, MAX_UPLOAD, ChatError, find_other, merge, parse_chat, read_export

router = APIRouter()
MAX_NOTE = 5000


def _error(message: str, status: int) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def _date(value) -> datetime:
    try:
        return datetime.strptime(str(value or ""), "%Y-%m-%d")
    except ValueError:
        return datetime.utcnow()


def _text(body: dict) -> str:
    return str(body.get("text") or "").strip()[:MAX_NOTE]


@router.post("/profile/{profile_id}/notes")
def add_note(profile_id: str, body: dict = Body(...), db: Session = Depends(get_db), user=Depends(require_login)):
    if isinstance(user, RedirectResponse):
        return _error("unauthorized", 401)
    if not db.query(Profile.id).filter(Profile.id == profile_id).first():
        return _error("Profiel niet gevonden.", 404)
    if not _text(body):
        return _error("Schrijf eerst een notitie.", 400)
    db.add(ProfileNote(profile_id=profile_id, noted_at=_date(body.get("date")), text=_text(body)))
    db.commit()
    return JSONResponse({"ok": True})


@router.put("/profile/{profile_id}/notes/{note_id}")
def edit_note(profile_id: str, note_id: str, body: dict = Body(...), db: Session = Depends(get_db), user=Depends(require_login)):
    if isinstance(user, RedirectResponse):
        return _error("unauthorized", 401)
    note = db.query(ProfileNote).filter_by(id=note_id, profile_id=profile_id).first()
    if not note:
        return _error("Notitie niet gevonden.", 404)
    if not _text(body):
        return _error("Schrijf eerst een notitie.", 400)
    note.text, note.noted_at = _text(body), _date(body.get("date"))
    db.commit()
    return JSONResponse({"ok": True})


@router.delete("/profile/{profile_id}/notes/{note_id}")
def delete_note(profile_id: str, note_id: str, db: Session = Depends(get_db), user=Depends(require_login)):
    if isinstance(user, RedirectResponse):
        return _error("unauthorized", 401)
    db.query(ProfileNote).filter_by(id=note_id, profile_id=profile_id).delete()
    db.commit()
    return JSONResponse({"ok": True})


@router.put("/profile/{profile_id}/visit/{visit_id}/note")
def edit_visit_note(profile_id: str, visit_id: int, body: dict = Body(...), db: Session = Depends(get_db), user=Depends(require_login)):
    if isinstance(user, RedirectResponse):
        return _error("unauthorized", 401)
    visit = db.query(Visit).filter_by(id=visit_id, profile_id=profile_id).first()
    if not visit:
        return _error("Bezoek niet gevonden.", 404)
    visit.note = _text(body) or None
    db.commit()
    return JSONResponse({"ok": True})


@router.post("/profile/{profile_id}/chat")
def import_chat(
    profile_id: str,
    file: UploadFile | None = File(None),
    text: str = Form(""),
    me: str = Form(""),        # answer to "who are you?"
    force: int = Form(0),      # import although the number belongs to someone else
    db: Session = Depends(get_db),
    user=Depends(require_login),
):
    """Import or update the chat. Answers with `choose` (sender names) or `warning` when it needs the user."""
    if isinstance(user, RedirectResponse):
        return _error("unauthorized", 401)
    profile = db.query(Profile).filter(Profile.id == profile_id).first()
    if not profile:
        return _error("Profiel niet gevonden.", 404)

    filename = (file.filename or "") if file else ""
    try:
        if file:
            data = file.file.read(MAX_UPLOAD + 1)
            if len(data) > MAX_UPLOAD:
                raise ChatError("Dit bestand is te groot. Exporteer de chat opnieuw en kies 'Zonder media'.")
            text = read_export(data, filename)
        elif len(text) > MAX_TEXT:
            raise ChatError("Dit gesprek is te groot.")
        messages = parse_chat(text)
        if not messages:
            raise ChatError("Hier staan geen WhatsApp-berichten in.")
    except ChatError as e:
        return _error(str(e), 400)

    senders = list(dict.fromkeys(m[1] for m in messages))
    if len(senders) > 2:
        return _error("Dit is een groepsgesprek. Importeer een gesprek met één persoon.", 400)

    extra = {}
    try:
        extra = json.loads(profile.extra_data or "{}")
    except ValueError:
        pass
    phones = {c for c in (phone_core(profile.phone), phone_core(extra.get("whatsapp"))) if c}
    own_names = {r[0] for r in db.query(WhatsappChat.me).filter(WhatsappChat.me.isnot(None)).distinct()}

    if me and me in senders:
        other = next((s for s in senders if s != me), "")
    elif me and len(senders) == 1:      # "not me": only messages of the contact
        other = senders[0]
    else:
        other = find_other(senders, filename, phones, own_names)
        if other is None:
            return JSONResponse({"choose": senders})
    me = next((s for s in senders if s != other), None)

    if phones and looks_like_phone(other) and phone_core(other) not in phones and not force:
        return JSONResponse({"warning": f"Dit gesprek is met {other}. Dat is niet het nummer van dit profiel.", "me": me or ""})

    rows = [[at.isoformat(timespec="seconds"), int(sender != other), body] for at, sender, body in messages]
    chat = db.query(WhatsappChat).filter_by(profile_id=profile_id).first()
    if chat:
        rows, added = merge(json.loads(chat.messages), rows)
    else:
        rows, added = sorted(rows, key=lambda r: r[0]), len(rows)
        chat = WhatsappChat(profile_id=profile_id)
        db.add(chat)
    chat.messages = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
    chat.message_count = len(rows)
    chat.first_at, chat.last_at = datetime.fromisoformat(rows[0][0]), datetime.fromisoformat(rows[-1][0])
    chat.me = me or chat.me
    chat.imported_at = datetime.utcnow()
    if not profile.is_contacted:
        profile.is_contacted = True
        profile.contacted_at = chat.first_at.replace(hour=0, minute=0, second=0)
    db.commit()
    return JSONResponse({"ok": True, "added": added, "total": len(rows)})


@router.get("/profile/{profile_id}/chat")
def read_chat(profile_id: str, db: Session = Depends(get_db), user=Depends(require_login)):
    if isinstance(user, RedirectResponse):
        return _error("unauthorized", 401)
    row = db.query(WhatsappChat.messages).filter_by(profile_id=profile_id).first()
    return JSONResponse({"messages": json.loads(row[0]) if row else []}, headers={"Cache-Control": "no-store"})


@router.delete("/profile/{profile_id}/chat")
def delete_chat(profile_id: str, db: Session = Depends(get_db), user=Depends(require_login)):
    if isinstance(user, RedirectResponse):
        return _error("unauthorized", 401)
    db.query(WhatsappChat).filter_by(profile_id=profile_id).delete()
    db.commit()
    return JSONResponse({"ok": True})
