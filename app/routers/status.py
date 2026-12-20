import pytz
from collections import defaultdict
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import and_, case, func, or_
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


DAYS_PER_PAGE = 14
RESTART_MESSAGE = "Onderbroken bij herstart"   # set by init_db(): a deploy, not a real failure
WEEKDAYS = ("ma", "di", "wo", "do", "vr", "za", "zo")
MONTHS = ("januari", "februari", "maart", "april", "mei", "juni", "juli", "augustus",
          "september", "oktober", "november", "december")
TZ = pytz.timezone("Europe/Brussels")


def _day_start_utc(day: date) -> datetime:
    """Start of a Belgian calendar day as naive UTC, as stored in the database."""
    return TZ.localize(datetime(day.year, day.month, day.day)).astimezone(pytz.utc).replace(tzinfo=None)


def _hour_to_local(hour: str) -> datetime:
    return pytz.utc.localize(datetime.strptime(hour, "%Y-%m-%d %H")).astimezone(TZ)


def _day_label(day: date, today: date) -> str:
    if day == today:
        return "Vandaag"
    if day == today - timedelta(days=1):
        return "Gisteren"
    year = f" {day.year}" if day.year != today.year else ""
    return f"{WEEKDAYS[day.weekday()]} {day.day} {MONTHS[day.month - 1]}{year}"


def _run_days(db, before: date | None = None) -> dict:
    """Totals per day for DAYS_PER_PAGE days, ending today or the day before `before`.

    Runs every 10 minutes means ~170 rows a day, so the database adds them up per (UTC) hour;
    here the hours are only put in the right Belgian day. The runs themselves: _day_runs().
    """
    today = datetime.now(TZ).date()
    end = min(before, today + timedelta(days=1)) if before else today + timedelta(days=1)
    start = end - timedelta(days=DAYS_PER_PAGE)
    hour = func.strftime("%Y-%m-%d %H", ScrapeRun.started_at)
    failed = case((and_(ScrapeRun.status == ScrapeStatus.failed,
                        func.coalesce(ScrapeRun.error_message, "") != RESTART_MESSAGE), 1), else_=0)
    rows = (
        db.query(hour, func.count(ScrapeRun.id), func.sum(ScrapeRun.profiles_new),
                 func.sum(ScrapeRun.profiles_updated), func.sum(ScrapeRun.photos_downloaded), func.sum(failed))
        .filter(ScrapeRun.started_at >= _day_start_utc(start), ScrapeRun.started_at < _day_start_utc(end))
        .group_by(hour)
        .all()
    )
    totals: dict = defaultdict(lambda: [0] * 5)
    for h, *values in rows:
        day = totals[_hour_to_local(h).date()]
        for i, v in enumerate(values):
            day[i] += v or 0
    days = [
        {"key": d.isoformat(), "label": _day_label(d, today), "is_today": d == today,
         **dict(zip(("runs", "new", "updated", "photos", "failed"), totals[d]))}
        for d in sorted(totals, reverse=True)
    ]
    older = db.query(ScrapeRun.id).filter(ScrapeRun.started_at < _day_start_utc(start)).first() is not None
    return {"days": days, "older_before": start.isoformat() if older else None}


def _day_runs(db, day: date, show_all: bool) -> dict:
    query = db.query(ScrapeRun).filter(
        ScrapeRun.started_at >= _day_start_utc(day),
        ScrapeRun.started_at < _day_start_utc(day + timedelta(days=1)),
    )
    total = query.count()
    if not show_all:   # only runs that found something, or didn't end normally
        query = query.filter(or_(
            ScrapeRun.profiles_new > 0, ScrapeRun.profiles_updated > 0,
            ScrapeRun.photos_downloaded > 0, ScrapeRun.status != ScrapeStatus.completed,
        ))
    runs = query.order_by(ScrapeRun.started_at.desc()).all()
    return {"key": day.isoformat(), "runs": runs, "hidden": total - len(runs), "restart_message": RESTART_MESSAGE}


_not_agency = or_(ScrapeRun.run_type.is_(None), ScrapeRun.run_type != "agency")   # bureaus have their own page


def _last_run(db):
    return db.query(ScrapeRun).filter(_not_agency).order_by(ScrapeRun.started_at.desc()).first()


def _compute_heatmap(db) -> dict:
    changes = func.sum(func.coalesce(ScrapeRun.profiles_new, 0) + func.coalesce(ScrapeRun.profiles_updated, 0))
    hour = func.strftime("%Y-%m-%d %H", ScrapeRun.started_at)
    rows = (db.query(hour, changes)
            .filter(ScrapeRun.status == ScrapeStatus.completed, _not_agency)
            .filter(or_(ScrapeRun.profiles_new > 0, ScrapeRun.profiles_updated > 0))
            .group_by(hour)
            .all())
    grid = [[0] * 7 for _ in range(4)]  # [slot 0-3][weekday 0-6]
    for h, n in rows:
        local = _hour_to_local(h)
        grid[local.hour // 6][local.weekday()] += n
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
    total_runs = db.query(func.count(ScrapeRun.id)).scalar()
    last_run = _last_run(db)

    return templates.TemplateResponse(
        "status.html",
        {
            "request": request,
            "total_profiles": total_profiles,
            "total_photos": total_photos,
            "storage_bytes": storage_bytes,
            "storage_fmt": _fmt_bytes(storage_bytes),
            "last_run": last_run,
            "total_runs": total_runs,
            **_run_days(db),
            "is_running": scrape_is_running(),
            "next_run_time": get_next_run_time(),
            "heatmap": _compute_heatmap(db),
        },
    )


def _parse_day(value: str) -> date | None:
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


@router.get("/status/days", response_class=HTMLResponse)
def status_days(request: Request, before: str = "", db: Session = Depends(get_db), user=Depends(require_login)):
    """Day overview (HTML part): the newest days, or the ones before `before`."""
    if isinstance(user, RedirectResponse):
        return HTMLResponse("", status_code=401)
    day = _parse_day(before) if before else None
    if before and day is None:
        return HTMLResponse("", status_code=400)
    return templates.TemplateResponse("_status_days.html", {"request": request, **_run_days(db, day)})


@router.get("/status/day/{key}", response_class=HTMLResponse)
def status_day(key: str, request: Request, all: int = 0, db: Session = Depends(get_db), user=Depends(require_login)):
    """Runs of one day (HTML part)."""
    if isinstance(user, RedirectResponse):
        return HTMLResponse("", status_code=401)
    day = _parse_day(key)
    if day is None:
        return HTMLResponse("", status_code=400)
    return templates.TemplateResponse("_status_runs.html", {"request": request, **_day_runs(db, day, bool(all))})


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
    total_runs = db.query(func.count(ScrapeRun.id)).scalar()
    last_run = _last_run(db)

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
        "runs_count": total_runs,
        "last_run": fmt_run(last_run) if last_run else None,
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
