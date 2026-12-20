import asyncio
import json as _json
import logging
import math
import threading

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.config import settings
from app.dependencies import get_db, require_login
from app.models import AgencyEvent, AgencyPhoto, AgencyProfile, Photo, Profile, ProfileNote, ScrapeRun, ScrapeStatus, ScraperSettings, WhatsappChat
from app.routers.dashboard import _dropdown_values
from app.storage import wipe_bucket
from app.templates_config import templates
from app.whatsapp import DEFAULT_TEMPLATES, MAX_TEMPLATE_LENGTH

logger = logging.getLogger(__name__)
router = APIRouter()


def _opt_int(val: str) -> int | None:
    try:
        v = int(val.strip())
        return v if v > 0 else None
    except (ValueError, AttributeError):
        return None


def _compute_scrape_stats(db: Session, current_interval: int) -> dict | None:
    recent = (
        db.query(ScrapeRun)
        .filter(ScrapeRun.status == ScrapeStatus.completed, ScrapeRun.finished_at.isnot(None))
        .order_by(ScrapeRun.started_at.desc())
        .limit(30)
        .all()
    )
    if not recent:
        return None

    durations = [(r.finished_at - r.started_at).total_seconds() / 60 for r in recent]
    avg_dur = sum(durations) / len(durations)
    total_found   = sum(r.profiles_found   or 0 for r in recent)
    total_skipped = sum(r.profiles_skipped or 0 for r in recent)
    total_new     = sum(r.profiles_new     or 0 for r in recent)
    skip_rate = round(total_skipped / total_found * 100) if total_found else 0
    new_rate  = round(total_new     / total_found * 100) if total_found else 0

    tips = []
    if avg_dur > current_interval * 0.85:
        min_safe = math.ceil(avg_dur * 1.25)
        tips.append({"type": "warning",
                     "text": (f"Runs duren gemiddeld {avg_dur:.0f} min — dicht bij je interval van "
                              f"{current_interval} min. Verhoog naar minstens {min_safe} min om "
                              f"overlapping te vermijden.")})
    if skip_rate > 55:
        tips.append({"type": "info",
                     "text": (f"{skip_rate}% van de gevonden profielen wordt overgeslagen door je "
                              f"filters. Overweeg de filters te verruimen of het interval te verhogen.")})
    if new_rate < 4 and skip_rate < 40:
        suggested = min(math.ceil(avg_dur * 3), 120)
        tips.append({"type": "info",
                     "text": (f"Slechts {new_rate}% nieuwe profielen per run. "
                              f"Je kunt het interval veilig verhogen naar ≈{suggested} min.")})
    if not tips:
        tips.append({"type": "ok",
                     "text": "De instellingen zien er goed uit op basis van de recente runs."})

    return {
        "sample": len(recent),
        "avg_dur": round(avg_dur, 1),
        "avg_found": round(total_found / len(recent), 1),
        "skip_rate": skip_rate,
        "new_rate": new_rate,
        "tips": tips,
    }


SECTIONS = {
    "planning": "Planning",
    "filters":  "Profielfilters",
    "whatsapp": "WhatsApp-berichten",
    "beheer":   "Gegevens beheren",
}
GROUP_NUMBERS = ("age_min", "age_max", "weight_max", "height_max")
GROUP_LISTS = ("genders", "nationalities", "languages", "services")


def _agency_default() -> int:
    from app.scheduler import AGENCY_INTERVAL_MINUTES
    return AGENCY_INTERVAL_MINUTES


def _load_groups(raw: str | None) -> list[dict]:
    """Filter groups from JSON, reduced to the criteria the scraper really checks."""
    try:
        groups = _json.loads(raw or "[]")
    except ValueError:
        return []
    out = []
    for g in groups if isinstance(groups, list) else []:
        if not isinstance(g, dict):
            continue
        clean = {k: _opt_int(str(g.get(k) or "")) for k in GROUP_NUMBERS}
        if clean["age_min"] and clean["age_max"] and clean["age_min"] > clean["age_max"]:
            clean["age_min"], clean["age_max"] = clean["age_max"], clean["age_min"]
        for k in GROUP_LISTS:
            values = g.get(k)
            clean[k] = [str(v) for v in values] if isinstance(values, list) else []
        out.append(clean)
    return out


def _get_settings(db: Session) -> ScraperSettings:
    """The settings row, created when missing."""
    s = db.query(ScraperSettings).filter_by(id="settings").first()
    if not s:
        s = ScraperSettings(id="settings")
        db.add(s)
    return s


def _menu(s: ScraperSettings | None) -> list[dict]:
    """Section list with the current value of each section."""
    interval = (s and s.scrape_interval_minutes) or settings.SCRAPE_INTERVAL_MINUTES
    agency = (s and s.agency_interval_minutes) or _agency_default()
    n = len(_load_groups(s.filter_groups if s else None))
    own = [label for label, value in (
        ("Nederlands", s and s.whatsapp_template), ("Engels", s and s.whatsapp_template_en)) if value]
    summary = {
        "planning": f"Elke {interval} min, bureaus elke {agency} min",
        "filters": f"{n} {'groep' if n == 1 else 'groepen'}" if n else "Geen, alles wordt opgeslagen",
        "whatsapp": f"Eigen tekst: {' en '.join(own)}" if own else "Standaardtekst, Nederlands en Engels",
        "beheer": "Alles wissen",
    }
    return [{"key": k, "label": label, "summary": summary[k]} for k, label in SECTIONS.items()]


@router.get("/settings", response_class=HTMLResponse)
@router.get("/settings/{section}", response_class=HTMLResponse)
def settings_page(
    request: Request,
    section: str = "",
    db: Session = Depends(get_db),
    user=Depends(require_login),
    saved: int = 0,
    wiped: int = 0,
):
    if isinstance(user, RedirectResponse):
        return user
    if section and section not in SECTIONS:
        return RedirectResponse("/settings", status_code=303)

    s = db.query(ScraperSettings).filter_by(id="settings").first()
    # /settings itself: phones see only the menu, wider screens also the first section.
    active = section or "planning"
    ctx = {
        "request": request,
        "s": s,
        "menu": _menu(s),
        "active": active,
        "is_index": not section,
        "settings_title": SECTIONS[active],
        "saved": saved,
        "wiped": wiped,
    }
    if active == "planning":
        interval = (s and s.scrape_interval_minutes) or settings.SCRAPE_INTERVAL_MINUTES
        ctx.update(
            env_interval=settings.SCRAPE_INTERVAL_MINUTES,
            agency_default=_agency_default(),
            scrape_stats=_compute_scrape_stats(db, interval),
        )
    elif active == "filters":
        groups = _load_groups(s.filter_groups if s else None)
        known = _dropdown_values(db)

        def options(field: str) -> list[str]:   # keep chosen values visible, also when no profile has them
            return sorted({*known[f"distinct_{field}"], *(v for g in groups for v in g[field])})

        ctx.update(
            filter_groups=groups,   # not "groups": base.html uses that name for the navigation
            options={f: options(f) for f in ("nationalities", "languages", "services")},
        )
    elif active == "whatsapp":
        ctx.update(wa_defaults=DEFAULT_TEMPLATES, wa_max=MAX_TEMPLATE_LENGTH)
    return templates.TemplateResponse(f"settings/{active}.html", ctx)


@router.post("/settings/planning")
def save_planning(
    db: Session = Depends(get_db),
    user=Depends(require_login),
    scrape_interval: str = Form(""),
    agency_interval: str = Form(""),
    window_0_6: str = Form(""),
    window_6_12: str = Form(""),
    window_12_18: str = Form(""),
    window_18_24: str = Form(""),
    nl_enabled: str = Form(""),
):
    if isinstance(user, RedirectResponse):
        return user

    s = _get_settings(db)
    new_interval, new_agency = _opt_int(scrape_interval), _opt_int(agency_interval)
    if new_interval is not None:
        new_interval = max(5, new_interval)
    if new_agency is not None:
        new_agency = max(15, new_agency)
    # Rescheduling restarts the countdown, so only when the value really changed
    interval_changed = new_interval != s.scrape_interval_minutes
    agency_changed = new_agency != s.agency_interval_minutes
    s.scrape_interval_minutes = new_interval
    s.agency_interval_minutes = new_agency
    s.window_0_6   = 1 if window_0_6   else 0
    s.window_6_12  = 1 if window_6_12  else 0
    s.window_12_18 = 1 if window_12_18 else 0
    s.window_18_24 = 1 if window_18_24 else 0
    s.nl_enabled = 1 if nl_enabled else 0
    db.commit()

    try:
        from app.scheduler import reschedule_agency_interval, reschedule_interval
        if interval_changed:
            reschedule_interval(new_interval or settings.SCRAPE_INTERVAL_MINUTES)
        if agency_changed:
            reschedule_agency_interval(new_agency or _agency_default())
    except Exception:
        logger.exception("Herplannen na wijzigen van het interval mislukt")
    return RedirectResponse("/settings/planning?saved=1", status_code=303)


@router.post("/settings/filters")
def save_filters(
    db: Session = Depends(get_db),
    user=Depends(require_login),
    filter_groups: str = Form(""),
):
    if isinstance(user, RedirectResponse):
        return user

    if not filter_groups.strip():   # page script did not run: don't wipe the stored groups
        return RedirectResponse("/settings/filters", status_code=303)

    s = _get_settings(db)
    groups = _load_groups(filter_groups)
    s.filter_groups = _json.dumps(groups, ensure_ascii=False) if groups else None
    # Single filters from before the groups existed: no longer editable, so never leave them active
    s.min_age = s.max_age = s.min_weight = s.max_weight = s.min_height = s.max_height = None
    s.gender_filter = None
    db.commit()
    return RedirectResponse("/settings/filters?saved=1", status_code=303)


@router.post("/settings/whatsapp")
def save_whatsapp(
    db: Session = Depends(get_db),
    user=Depends(require_login),
    template_nl: str = Form(""),
    template_en: str = Form(""),
):
    if isinstance(user, RedirectResponse):
        return user

    s = _get_settings(db)

    def own_text(text: str, lang: str) -> str | None:   # None = follow the default text
        text = text.replace("\r\n", "\n").strip()[:MAX_TEMPLATE_LENGTH]
        return text if text and text != DEFAULT_TEMPLATES[lang] else None

    s.whatsapp_template = own_text(template_nl, "nl")
    s.whatsapp_template_en = own_text(template_en, "en")
    db.commit()
    return RedirectResponse("/settings/whatsapp?saved=1", status_code=303)


@router.post("/settings/wipe")
def settings_wipe(
    db: Session = Depends(get_db),
    user=Depends(require_login),
):
    if isinstance(user, RedirectResponse):
        return user

    wipe_bucket()
    db.query(Photo).delete()
    db.query(ProfileNote).delete()
    db.query(WhatsappChat).delete()
    db.query(Profile).delete()
    db.query(AgencyEvent).delete()
    db.query(AgencyPhoto).delete()   # wipe_bucket() removed their files too
    db.query(AgencyProfile).delete()
    db.query(ScrapeRun).delete()
    db.commit()

    return RedirectResponse("/settings/beheer?wiped=1", status_code=303)


# ── kinky.nl proef: laat Cloudflare de scraper door vanaf deze server? ──
# Sync def → draait in FastAPI's threadpool; asyncio.run start er een eigen loop.
_kinky_probe_lock = threading.Lock()


@router.post("/kinky/probe")
def kinky_probe(user=Depends(require_login)):
    if isinstance(user, RedirectResponse):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    if not _kinky_probe_lock.acquire(blocking=False):
        return JSONResponse({"conclusion": "Er loopt al een proef."}, status_code=409)
    try:
        from app.scraper.kinky_probe import probe
        return JSONResponse(asyncio.run(probe()))
    except Exception as e:
        return JSONResponse({"conclusion": f"Proef mislukt: {type(e).__name__}: {e}"}, status_code=500)
    finally:
        _kinky_probe_lock.release()
