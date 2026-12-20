import json
import logging
from datetime import datetime, timedelta

import pytz
from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import func

from app.dependencies import get_db, require_login
from app.geo import all_city_options, city_regio_url
from app.models import Advertisement, Photo, Profile, SavedSearch, ScrapeRun
from app.phone import FULL_LENGTH, MIN_DIGITS, phone_core, phone_matches, text_matches
from app.scraper.search import (
    CATEGORY_PARAMS, FILTER_LABELS, OPTIONS, RADIUS_OPTIONS, SearchError,
    clean_filters, describe_filters, search_ads,
)
from app.templates_config import templates

logger = logging.getLogger(__name__)

router = APIRouter()

CATEGORIES = [
    {"slug": "prive-ontvangst", "label": "Privé-ontvangst"},
    {"slug": "escort",          "label": "Escort"},
    {"slug": "massage",         "label": "Massage"},
]

INTERVAL_OPTIONS = [
    {"hours": 6,   "label": "Elke 6 uur"},
    {"hours": 12,  "label": "Elke 12 uur"},
    {"hours": 24,  "label": "Dagelijks"},
    {"hours": 48,  "label": "Om de 2 dagen"},
    {"hours": 72,  "label": "Om de 3 dagen"},
    {"hours": 168, "label": "Wekelijks"},
]


def _utc_to_local(dt) -> str | None:
    if dt is None:
        return None
    tz = pytz.timezone("Europe/Brussels")
    if dt.tzinfo is None:
        dt = pytz.utc.localize(dt)
    return dt.astimezone(tz).strftime("%d/%m/%Y %H:%M")


def _next_run(ss: SavedSearch) -> str | None:
    if not ss.is_active:
        return None
    if ss.last_run_at is None:
        return "Nu gepland"
    next_dt = ss.last_run_at + timedelta(hours=ss.schedule_interval_hours or 24)
    return _utc_to_local(next_dt)


def _fmt_saved_search(ss: SavedSearch) -> dict:
    cats = []
    if ss.categories:
        try:
            cats = json.loads(ss.categories)
        except Exception:
            pass
    return {
        "id": ss.id,
        "name": ss.name,
        "center_city": ss.center_city,
        "center_city_name": ss.center_city.replace("-", " ").title(),
        "radius_km": ss.radius_km or 0,
        "filter_labels": describe_filters(json.loads(ss.filters or "{}")),
        "categories": cats,
        "age_min": ss.age_min,
        "age_max": ss.age_max,
        "schedule_interval_hours": ss.schedule_interval_hours or 24,
        "max_pages_per_city": ss.max_pages_per_city or 5,
        "is_active": bool(ss.is_active),
        "last_run_at": _utc_to_local(ss.last_run_at),
        "next_run_at": _next_run(ss),
        "created_at": _utc_to_local(ss.created_at),
    }


def _fmt_run(r: ScrapeRun) -> dict:
    duration = None
    if r.finished_at and r.started_at:
        secs = int((r.finished_at - r.started_at).total_seconds())
        duration = f"{secs // 60}m {secs % 60}s" if secs >= 60 else f"{secs}s"
    cfg = {}
    if r.search_config:
        try:
            cfg = json.loads(r.search_config)
        except Exception:
            pass
    return {
        "id": r.id,
        "status": r.status.value,
        "started_at": _utc_to_local(r.started_at),
        "finished_at": _utc_to_local(r.finished_at),
        "duration": duration,
        "profiles_found": r.profiles_found or 0,
        "profiles_processed": r.profiles_processed or 0,
        "profiles_new": r.profiles_new or 0,
        "profiles_updated": r.profiles_updated or 0,
        "profiles_skipped": r.profiles_skipped or 0,
        "error_message": r.error_message,
        "categories": cfg.get("categories", []),
        "age_min": cfg.get("age_min"),
        "age_max": cfg.get("age_max"),
        "saved_search_id": r.saved_search_id,
    }


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------

@router.get("/zoeken", response_class=HTMLResponse)
def search_page(
    request: Request,
    db=Depends(get_db),
    user=Depends(require_login),
):
    if isinstance(user, RedirectResponse):
        return user

    from app.scheduler import get_active_thread_type, scrape_is_running

    saved_searches = (
        db.query(SavedSearch).order_by(SavedSearch.created_at.desc()).all()
    )
    recent_runs = (
        db.query(ScrapeRun)
        .filter(ScrapeRun.run_type == "search")
        .order_by(ScrapeRun.started_at.desc())
        .limit(30)
        .all()
    )

    # Build a name map: saved_search_id → name
    ss_names = {ss.id: ss.name for ss in saved_searches}

    runs_fmt = _fmt_run_list(recent_runs, ss_names)

    return templates.TemplateResponse(
        "search.html",
        {
            "request": request,
            "saved_searches": [_fmt_saved_search(ss) for ss in saved_searches],
            "recent_runs": runs_fmt,
            "categories": CATEGORIES,
            "interval_options": INTERVAL_OPTIONS,
            "city_options": all_city_options(),
            "radius_options": RADIUS_OPTIONS,
            "filter_fields": [
                {"key": k, "label": label, "options": OPTIONS[k]} for k, label in FILTER_LABELS.items()
            ],
            "is_running": scrape_is_running(),
            "is_search_running": scrape_is_running() and get_active_thread_type() == "search",
        },
    )


def _fmt_run_list(runs, ss_names: dict) -> list[dict]:
    result = []
    for r in runs:
        d = _fmt_run(r)
        d["saved_search_name"] = ss_names.get(r.saved_search_id, "")
        result.append(d)
    return result


# ---------------------------------------------------------------------------
# Saved search CRUD
# ---------------------------------------------------------------------------

def _parse_config(body: dict) -> dict:
    """Validate the search form. Raises ValueError with a message for the user."""
    city = str(body.get("center_city") or "").strip()
    if not city:
        raise ValueError("Kies een centrumstad.")
    if city_regio_url(city) is None:
        raise ValueError(f"Onbekende stad: {city}")
    try:
        radius    = int(body.get("radius_km") or 0)
        age_min   = int(body["age_min"]) if body.get("age_min") else None
        age_max   = int(body["age_max"]) if body.get("age_max") else None
        max_pages = max(1, min(int(body.get("max_pages_per_city") or 5), 50))
        filters   = clean_filters(body.get("filters"))
    except (ValueError, TypeError):
        raise ValueError("Ongeldige numerieke waarden")
    if radius not in RADIUS_OPTIONS:
        raise ValueError("Ongeldige straal")
    return {
        "city": city,
        "radius_km": radius,
        "categories": [c for c in (body.get("categories") or []) if c in CATEGORY_PARAMS],
        "age_min": age_min,
        "age_max": age_max,
        "filters": filters,
        "max_pages": max_pages,
    }


@router.get("/zoeken/nummer", response_class=HTMLResponse)
def find_number(request: Request, q: str = "", db=Depends(get_db), user=Depends(require_login)):
    """Who is this number? Looks through every profile: archived, favourite and offline ones too."""
    if isinstance(user, RedirectResponse):
        return HTMLResponse("", status_code=401)
    limit = 30
    core = phone_core(q[:60])
    ctx = {"request": request, "too_short": len(core) < MIN_DIGITS, "in_text": False, "profiles": [], "more": False}
    if not ctx["too_short"]:
        def find(condition):
            return (db.query(Profile).filter(condition)
                    .order_by(Profile.is_active.desc(), Profile.last_scraped.desc()).limit(limit + 1).all())

        profiles = find(phone_matches(core))
        if not profiles and len(core) >= FULL_LENGTH:
            profiles = find(text_matches(core))
            ctx["in_text"] = True
        ctx["more"] = len(profiles) > limit
        profiles = profiles[:limit]
        covers = {}
        if profiles:
            # SQLite: with a single min(), the bare column comes from that same row
            covers = {r[0]: r[1] for r in db.query(Photo.profile_id, Photo.thumbnail_r2_url, func.min(Photo.position))
                      .filter(Photo.profile_id.in_([p.id for p in profiles])).group_by(Photo.profile_id)}
        for p in profiles:
            p.cover_url = covers.get(p.id)
        ctx["profiles"] = profiles
    return templates.TemplateResponse("_number_results.html", ctx)


@router.post("/zoeken/opslaan")
def create_saved_search(
    body: dict = Body(...),
    db=Depends(get_db),
    user=Depends(require_login),
):
    if isinstance(user, RedirectResponse):
        return user

    name = str(body.get("name") or "").strip()
    try:
        if not name:
            raise ValueError("Naam is verplicht.")
        cfg = _parse_config(body)
        interval = int(body.get("schedule_interval_hours") or 24)
    except ValueError as e:
        return JSONResponse({"status": "error", "message": str(e)}, status_code=400)

    ss = SavedSearch(
        name=name,
        center_city=cfg["city"],
        radius_km=cfg["radius_km"],
        categories=json.dumps(cfg["categories"]),
        age_min=cfg["age_min"],
        age_max=cfg["age_max"],
        filters=json.dumps(cfg["filters"], ensure_ascii=False),
        schedule_interval_hours=interval,
        max_pages_per_city=cfg["max_pages"],
        is_active=True,
        created_at=datetime.utcnow(),
    )
    db.add(ss)
    db.commit()
    return JSONResponse({"status": "ok", "id": ss.id})


PREVIEW_PAGES = 3


@router.post("/zoeken/voorbeeld")
def preview_search(
    body: dict = Body(...),
    db=Depends(get_db),
    user=Depends(require_login),
):
    """Run the search live on the site (first pages only) without saving anything."""
    if isinstance(user, RedirectResponse):
        return user
    try:
        ads, has_more = search_ads(_parse_config(body), max_pages=PREVIEW_PAGES)
    except (ValueError, SearchError) as e:
        return JSONResponse({"status": "error", "message": str(e)}, status_code=400)

    archived = dict(
        db.query(Advertisement.source_url, Profile.is_archived)
        .join(Profile, Profile.id == Advertisement.profile_id)
        .filter(Advertisement.source_url.in_([ad["url"] for ad in ads]))
        .all()
    ) if ads else {}
    new = [ad for ad in ads if ad["url"] not in archived]
    return JSONResponse({
        "status": "ok",
        "found": len(ads),
        "has_more": has_more,
        "new": len(new),
        "archived": sum(1 for v in archived.values() if v),
        "sample": new[:12],
    })


@router.delete("/zoeken/{search_id}")
def delete_saved_search(
    search_id: str,
    db=Depends(get_db),
    user=Depends(require_login),
):
    if isinstance(user, RedirectResponse):
        return user
    ss = db.query(SavedSearch).filter_by(id=search_id).first()
    if not ss:
        return JSONResponse({"status": "not_found"}, status_code=404)
    db.delete(ss)
    db.commit()
    return JSONResponse({"status": "ok"})


@router.post("/zoeken/{search_id}/toggle")
def toggle_saved_search(
    search_id: str,
    db=Depends(get_db),
    user=Depends(require_login),
):
    if isinstance(user, RedirectResponse):
        return user
    ss = db.query(SavedSearch).filter_by(id=search_id).first()
    if not ss:
        return JSONResponse({"status": "not_found"}, status_code=404)
    ss.is_active = not ss.is_active
    db.commit()
    return JSONResponse({"status": "ok", "is_active": ss.is_active})


@router.post("/zoeken/{search_id}/start")
def run_saved_search_now(
    search_id: str,
    db=Depends(get_db),
    user=Depends(require_login),
):
    if isinstance(user, RedirectResponse):
        return user

    from app.scheduler import saved_search_config, scrape_is_running, start_search_thread

    if scrape_is_running():
        return JSONResponse({"status": "already_running"})

    ss = db.query(SavedSearch).filter_by(id=search_id).first()
    if not ss:
        return JSONResponse({"status": "not_found"}, status_code=404)

    started = start_search_thread(saved_search_config(ss))
    return JSONResponse({"status": "started" if started else "already_running"})


# ---------------------------------------------------------------------------
# Status & utility
# ---------------------------------------------------------------------------

@router.get("/zoeken/status", response_class=JSONResponse)
def search_status(
    db=Depends(get_db),
    user=Depends(require_login),
):
    if isinstance(user, RedirectResponse):
        return user

    from app.scheduler import get_active_thread_type, scrape_is_running

    last_run = (
        db.query(ScrapeRun)
        .filter(ScrapeRun.run_type == "search")
        .order_by(ScrapeRun.started_at.desc())
        .first()
    )

    return JSONResponse({
        "is_running": scrape_is_running() and get_active_thread_type() == "search",
        "last_run": _fmt_run(last_run) if last_run else None,
    })


@router.post("/zoeken/stop")
def stop_search(user=Depends(require_login)):
    if isinstance(user, RedirectResponse):
        return user
    from app.scheduler import stop_scrape
    stop_scrape()
    return JSONResponse({"status": "stop_requested"})
