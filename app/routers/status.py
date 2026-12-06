import pytz
from collections import defaultdict
from datetime import datetime

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.dependencies import get_db, require_login
from app.models import Photo, Profile, ScrapeRun, ScrapeStatus
from app.templates_config import templates


def _fmt_bytes(b: int) -> str:
    if b < 1024:
        return f"{b} B"
    if b < 1024 ** 2:
        return f"{b / 1024:.1f} KB"
    if b < 1024 ** 3:
        return f"{b / 1024 ** 2:.1f} MB"
    return f"{b / 1024 ** 3:.2f} GB"


def _utc_to_local(dt) -> str | None:
    if dt is None:
        return None
    tz = pytz.timezone("Europe/Brussels")
    if dt.tzinfo is None:
        dt = pytz.utc.localize(dt)
    return dt.astimezone(tz).strftime("%d/%m/%Y %H:%M")


def _group_runs_by_day(runs: list) -> list[dict]:
    tz = pytz.timezone("Europe/Brussels")
    today = datetime.now(tz).date()
    groups: dict = defaultdict(list)
    for run in runs:
        dt = run.started_at
        if dt.tzinfo is None:
            dt = pytz.utc.localize(dt)
        groups[dt.astimezone(tz).date()].append(run)
    return [
        {"date": day.strftime("%d/%m/%Y"), "is_today": day == today, "runs": groups[day]}
        for day in sorted(groups.keys(), reverse=True)
    ]


def _compute_heatmap(db) -> dict:
    tz = pytz.timezone("Europe/Brussels")
    runs = (db.query(ScrapeRun)
            .filter(ScrapeRun.status == ScrapeStatus.completed)
            .filter(or_(ScrapeRun.run_type.is_(None), ScrapeRun.run_type != "agency"))   # bureaus have their own
            .all())
    grid = [[0] * 7 for _ in range(4)]  # [slot 0-3][weekday 0-6]
    for r in runs:
        dt = r.started_at
        if dt.tzinfo is None:
            dt = pytz.utc.localize(dt)
        local = dt.astimezone(tz)
        slot = local.hour // 6
        day = local.weekday()
        grid[slot][day] += (r.profiles_new or 0) + (r.profiles_updated or 0)
    max_val = max((max(row) for row in grid), default=1) or 1
    return {"grid": grid, "max_val": max_val}


router = APIRouter()


@router.get("/status", response_class=HTMLResponse)
def status_page(
    request: Request,
    db: Session = Depends(get_db),
    user=Depends(require_login),
):
    if isinstance(user, RedirectResponse):
        return user

    from app.scheduler import get_next_run_time, scrape_is_running

    total_profiles = db.query(Profile).count()
    total_photos = db.query(Photo).count()
    storage_bytes = db.query(func.sum(Photo.file_size_bytes)).scalar() or 0
    recent_runs = db.query(ScrapeRun).order_by(ScrapeRun.started_at.desc()).limit(150).all()
    last_run = recent_runs[0] if recent_runs else None
    runs_by_day = _group_runs_by_day(recent_runs)

    return templates.TemplateResponse(
        "status.html",
        {
            "request": request,
            "total_profiles": total_profiles,
            "total_photos": total_photos,
            "storage_bytes": storage_bytes,
            "storage_fmt": _fmt_bytes(storage_bytes),
            "last_run": last_run,
            "recent_runs": recent_runs,
            "runs_by_day": runs_by_day,
            "is_running": scrape_is_running(),
            "next_run_time": get_next_run_time(),
            "heatmap": _compute_heatmap(db),
        },
    )


@router.get("/status/running", response_class=JSONResponse)
def status_running(user=Depends(require_login)):
    """Lightweight poll for the nav scraper indicator — no DB access."""
    if isinstance(user, RedirectResponse):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    from app.scheduler import scrape_is_running
    return JSONResponse({"is_running": scrape_is_running()})


@router.get("/status/data", response_class=JSONResponse)
def status_data(
    db: Session = Depends(get_db),
    user=Depends(require_login),
):
    if isinstance(user, RedirectResponse):
        return user

    from app.scheduler import get_next_run_time, scrape_is_running

    total_profiles = db.query(Profile).count()
    total_photos = db.query(Photo).count()
    storage_bytes = db.query(func.sum(Photo.file_size_bytes)).scalar() or 0
    recent_runs = db.query(ScrapeRun).order_by(ScrapeRun.started_at.desc()).limit(150).all()
    last_run = recent_runs[0] if recent_runs else None

    def fmt_run(r):
        duration = None
        if r.finished_at and r.started_at:
            secs = int((r.finished_at - r.started_at).total_seconds())
            duration = f"{secs // 60}m {secs % 60}s" if secs >= 60 else f"{secs}s"
        return {
            "id": r.id,
            "status": r.status.value,
            "started_at": _utc_to_local(r.started_at),
            "duration": duration,
            "profiles_found": r.profiles_found or 0,
            "profiles_processed": r.profiles_processed or 0,
            "profiles_new": r.profiles_new or 0,
            "profiles_updated": r.profiles_updated or 0,
            "profiles_skipped": r.profiles_skipped or 0,
            "photos_downloaded": r.photos_downloaded or 0,
            "error_message": r.error_message,
        }

    return JSONResponse({
        "is_running": scrape_is_running(),
        "total_profiles": total_profiles,
        "total_photos": total_photos,
        "storage_fmt": _fmt_bytes(storage_bytes),
        "runs_count": len(recent_runs),
        "last_run": fmt_run(last_run) if last_run else None,
        "recent_runs": [fmt_run(r) for r in recent_runs],
        "next_run_time": get_next_run_time(),
    })


@router.post("/scrape/start")
def start_scrape_now(user=Depends(require_login)):
    if isinstance(user, RedirectResponse):
        return user
    from app.scheduler import start_scrape_thread
    started = start_scrape_thread()
    return JSONResponse({"status": "started" if started else "already_running"})


@router.post("/photos/backfill")
def start_photo_backfill(user=Depends(require_login)):
    if isinstance(user, RedirectResponse):
        return user
    from app.scheduler import start_photo_backfill_thread
    started = start_photo_backfill_thread()
    return JSONResponse({"status": "started" if started else "already_running"})


@router.post("/scrape/stop")
def stop_scrape_now(user=Depends(require_login)):
    if isinstance(user, RedirectResponse):
        return user
    from app.scheduler import stop_scrape
    stop_scrape()
    return JSONResponse({"status": "stop_requested"})
