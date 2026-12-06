"""Tab "Bureaus": profiles from the four sister agency sites, bundled per person.

A person = all AgencyProfile rows sharing a person_key (height|weight|cup); profiles
without a key stand alone. The dataset is small (tens of rows), so grouping happens
in Python on every request.
"""
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import Session, selectinload

from app.dependencies import get_db, require_login
from app.models import AgencyProfile, ScrapeRun
from app.scraper.agency import SITES
from app.templates_config import templates

router = APIRouter()

SITE_ORDER = list(SITES)
NEW_DAYS = 7

# Details shown on the cards / in the comparison table, in this order
DETAIL_ORDER = [
    "Leeftijd", "Lengte", "Gewicht", "Cup", "Figuur", "Taille", "Confectiemaat",
    "Haarkleur", "Haarlengte", "Kleur ogen", "Nationaliteit", "Talenkennis",
    "Seksualiteit", "Intieme zone", "Tatoeages", "Piercings",
]


def _loads(s, default):
    try:
        return json.loads(s) if s else default
    except Exception:
        return default


@dataclass
class Person:
    key: str
    profiles: list = field(default_factory=list)   # AgencyProfile, sorted by SITE_ORDER

    @property
    def active_profiles(self):
        return [p for p in self.profiles if p.is_active]

    @property
    def main(self):
        """Profile used for the card: an active one if possible, else the most recently seen."""
        pool = self.active_profiles or sorted(self.profiles, key=lambda p: p.last_seen or datetime.min, reverse=True)
        return pool[0]

    @property
    def is_active(self):
        return bool(self.active_profiles)

    @property
    def is_listed(self):
        """On at least one site's overview."""
        return any(p.is_active and p.is_listed for p in self.profiles)

    @property
    def is_hidden(self):
        """Pages exist, but only reachable via the sitemap — not on any overview."""
        return self.is_active and not self.is_listed

    @property
    def is_favourite(self):
        return any(p.is_favourite for p in self.profiles)

    @property
    def first_seen(self):
        return min((p.first_seen for p in self.profiles if p.first_seen), default=None)

    @property
    def last_seen(self):
        return max((p.last_seen for p in self.profiles if p.last_seen), default=None)

    @property
    def last_changed(self):
        return max((p.last_changed for p in self.profiles if p.last_changed), default=None)

    new_after: datetime | None = None   # set by _group: later of (now - NEW_DAYS, first import + 1h)

    @property
    def is_new(self):
        fs = self.first_seen
        return bool(fs and self.new_after and fs > self.new_after)

    @property
    def details(self):
        return _loads(self.main.details, {})

    @property
    def cover(self):
        for p in [self.main] + self.profiles:
            if p.photos:
                ph = p.photos[0]
                return ph.thumbnail_r2_url or ph.r2_url
        return None

    @property
    def photo_count(self):
        return sum(len(p.photos) for p in self.profiles)

    @property
    def regions(self):
        seen = []
        for p in self.profiles:
            for r in _loads(p.regions, []):
                if r not in seen:
                    seen.append(r)
        return seen


def _group(profiles, baseline: datetime | None = None) -> list[Person]:
    """baseline = first_seen of the very first import; everything from that import is
    the starting set, not "new" (otherwise all persons are flagged new for a week)."""
    new_after = datetime.utcnow() - timedelta(days=NEW_DAYS)
    if baseline:
        new_after = max(new_after, baseline + timedelta(hours=1))
    by_key: dict[str, Person] = {}
    for p in profiles:
        key = p.person_key or f"p-{p.id}"
        by_key.setdefault(key, Person(key=key, new_after=new_after)).profiles.append(p)
    for person in by_key.values():
        person.profiles.sort(key=lambda p: (SITE_ORDER.index(p.site) if p.site in SITE_ORDER else 99, not p.is_active))
    return list(by_key.values())


def _load_persons(db: Session) -> list[Person]:
    rows = db.query(AgencyProfile).options(selectinload(AgencyProfile.photos)).all()
    baseline = min((r.first_seen for r in rows if r.first_seen), default=None)
    return _group(rows, baseline)


@router.get("/bureaus", response_class=HTMLResponse)
async def agency_list(
    request: Request,
    site: str = Query(""),
    status: str = Query("actief"),   # actief (on an overview) | verborgen | offline | alle
    fav: int = Query(0),
    q: str = Query(""),
    db: Session = Depends(get_db),
    user=Depends(require_login),
):
    if isinstance(user, RedirectResponse):
        return user
    from app.scheduler import agency_is_running

    persons = _load_persons(db)
    totals = {
        "actief": sum(p.is_listed for p in persons),
        "verborgen": sum(p.is_hidden for p in persons),
        "offline": sum(not p.is_active for p in persons),
        "alle": len(persons),
    }
    site_counts = {s: sum(1 for p in persons if any(x.site == s and x.is_active and x.is_listed for x in p.profiles)) for s in SITE_ORDER}

    if status == "actief":
        persons = [p for p in persons if p.is_listed]
    elif status == "verborgen":
        persons = [p for p in persons if p.is_hidden]
    elif status == "offline":
        persons = [p for p in persons if not p.is_active]
    if site:
        persons = [p for p in persons if any(x.site == site for x in p.profiles)]
    if fav:
        persons = [p for p in persons if p.is_favourite]
    if q:
        ql = q.lower()
        persons = [p for p in persons if any(ql in (x.name or "").lower() for x in p.profiles)]

    # New people first, then the most recently changed, then by name
    persons.sort(key=lambda p: (
        not p.is_new,
        -(p.first_seen.timestamp() if p.is_new and p.first_seen else 0),
        -((p.last_changed or datetime.min).timestamp() if p.last_changed else 0),
        (p.main.name or "").lower(),
    ))

    last_run = (
        db.query(ScrapeRun).filter(ScrapeRun.run_type == "agency")
        .order_by(ScrapeRun.started_at.desc()).first()
    )

    return templates.TemplateResponse("agency_list.html", {
        "request": request,
        "persons": persons,
        "sites": SITES,
        "site_order": SITE_ORDER,
        "site_counts": site_counts,
        "totals": totals,
        "site": site, "status": status, "fav": fav, "q": q,
        "last_run": last_run,
        "is_running": agency_is_running(),
    })


@router.get("/bureaus/data", response_class=JSONResponse)
async def agency_status(db: Session = Depends(get_db), user=Depends(require_login)):
    if isinstance(user, RedirectResponse):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    from app.scheduler import agency_is_running
    return JSONResponse({"is_running": agency_is_running()})


@router.post("/bureaus/verversen")
async def agency_refresh(user=Depends(require_login)):
    if isinstance(user, RedirectResponse):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    from app.scheduler import start_agency_thread
    started = start_agency_thread()
    return JSONResponse({"status": "started" if started else "already_running"})


def _person_or_none(db: Session, key: str) -> Person | None:
    if key.startswith("p-"):
        rows = db.query(AgencyProfile).options(selectinload(AgencyProfile.photos)).filter(AgencyProfile.id == key[2:]).all()
    else:
        rows = db.query(AgencyProfile).options(selectinload(AgencyProfile.photos)).filter(AgencyProfile.person_key == key).all()
    groups = _group(rows)
    return groups[0] if groups else None


@router.get("/bureaus/{key}", response_class=HTMLResponse)
async def agency_detail(key: str, request: Request, db: Session = Depends(get_db), user=Depends(require_login)):
    if isinstance(user, RedirectResponse):
        return user
    person = _person_or_none(db, key)
    if not person:
        return HTMLResponse("Persoon niet gevonden", status_code=404)

    profiles = person.profiles
    details = {p.id: _loads(p.details, {}) for p in profiles}
    services = {p.id: _loads(p.services, {}) for p in profiles}

    # Comparison rows: one value if all sites agree, otherwise per site
    detail_rows = []
    keys = DETAIL_ORDER + sorted({k for d in details.values() for k in d} - set(DETAIL_ORDER))
    for k in keys:
        vals = [(p, details[p.id].get(k)) for p in profiles if details[p.id].get(k)]
        if vals:
            detail_rows.append({"label": k, "values": vals, "same": len({v for _, v in vals}) == 1})

    service_names = []
    for p in profiles:
        for name in services[p.id]:
            if name not in service_names:
                service_names.append(name)
    # Sites word the same service differently ("Pijpen zonder" vs "Pijpen zonder condoom"),
    # so a name missing on one site is not a difference — only conflicting values are.
    service_rows = []
    for n in service_names:
        vals = [(p, services[p.id][n]) for p in profiles if n in services[p.id]]
        service_rows.append({"name": n, "values": vals, "same": len({v for _, v in vals}) == 1})

    return templates.TemplateResponse("agency_detail.html", {
        "request": request,
        "person": person,
        "sites": SITES,
        "detail_rows": detail_rows,
        "service_rows": service_rows,
    })


@router.post("/bureaus/{key}/favoriet")
async def agency_favourite(key: str, db: Session = Depends(get_db), user=Depends(require_login)):
    if isinstance(user, RedirectResponse):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    person = _person_or_none(db, key)
    if not person:
        return JSONResponse({"error": "not found"}, status_code=404)
    value = not person.is_favourite
    for p in person.profiles:
        p.is_favourite = value
    db.commit()
    return JSONResponse({"is_favourite": value})
