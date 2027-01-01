import json
import logging
import re
import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session

from app.models import Advertisement, AgencyEvent, AgencyPhoto, AgencyProfile, Photo, Profile, ScrapeRun
from app.scraper.photos import download_and_upload_photo, photo_key
from app.scraper.profile import RawProfileData

logger = logging.getLogger(__name__)


def _parse_date(s: str) -> Optional[datetime]:
    if not s:
        return None
    s = s.strip()
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(s[:len(fmt)], fmt)
        except ValueError:
            continue
    return None


def _parse_ad_url(url: str) -> tuple[str, str]:
    cats = ["prive-ontvangst", "thuisontvangst", "escort", "massage", "shemale"]
    cat = next((c for c in cats if f"/{c}/" in url), "")
    slug = url.rstrip("/").rsplit("/", 1)[-1].replace(".html", "")
    title = re.sub(r"-(\d+)$", "", slug).replace("-", " ").title()
    return cat, title


async def _download_new_photos(profile_id: str, urls: list[str]) -> list[tuple[str, dict]]:
    """Download + upload photos to R2. Does NOT touch the database."""
    results: list[tuple[str, dict]] = []
    for url in urls:
        try:
            results.append((url, await download_and_upload_photo(url, profile_id, len(results))))
        except Exception as e:
            logger.warning("Foto downloaden mislukt voor %s: %s", url, e)
    return results


async def upsert_profile(db: Session, data: RawProfileData, run: ScrapeRun) -> tuple[bool, bool]:
    profile = db.query(Profile).filter_by(source_url=data.source_url).first()
    is_new = profile is None

    # --- Phase 1: photo downloads, with NO open DB connection ---------------
    # Downloading up to 20 photos (+ R2 uploads) can take well over a minute.
    # If a transaction/connection is held open meanwhile, the Turso stream
    # expires (~70s idle) and the final commit fails → profile update and all
    # photo rows are rolled back (files sit orphaned in R2). So: read what we
    # need, release the connection (commit; NullPool closes it), download, and
    # only then write everything in one short transaction.
    profile_id = str(uuid.uuid4()) if is_new else profile.id
    existing = set() if is_new else {photo_key(p.source_url) for p in profile.photos}
    next_position = len(existing)
    # Limit new downloads per run to keep runs bounded
    new_photo_urls = [u for u in data.photo_urls if photo_key(u) not in existing][:20]
    db.commit()

    downloaded = await _download_new_photos(profile_id, new_photo_urls)

    # --- Phase 2: short write transaction (fresh connection) ----------------
    now = datetime.utcnow()
    if not is_new:
        profile = db.query(Profile).filter_by(id=profile_id).first()

    fingerprint = {
        "username": data.username,
        "display_name": data.display_name,
        "bio": data.bio,
        "phone": data.phone,
        "location": data.location,
        "price": data.price,
    }

    if is_new:
        profile = Profile(id=profile_id, source_url=data.source_url, first_seen=now)
        db.add(profile)

    old_fingerprint = {
        "username": profile.username,
        "display_name": profile.display_name,
        "bio": profile.bio,
        "phone": profile.phone,
        "location": profile.location,
        "price": profile.price,
    }
    is_changed = fingerprint != old_fingerprint

    profile.username = data.username
    profile.display_name = data.display_name
    profile.bio = data.bio
    profile.phone = data.phone
    profile.location = data.location
    profile.price = data.price
    profile.extra_data = json.dumps(data.extra_data, ensure_ascii=False)
    profile.last_scraped = now
    if is_changed:
        profile.last_changed = now

    db.flush()

    for i, (url, photo_data) in enumerate(downloaded):
        db.add(Photo(
            profile_id=profile_id,
            source_url=url,
            position=next_position + i,
            **photo_data,
        ))
    run.photos_downloaded = (run.photos_downloaded or 0) + len(downloaded)

    # Upsert advertisements
    seen_ad_urls: set[str] = set()
    for ad_url in (data.ad_urls or []):
        seen_ad_urls.add(ad_url)
        cat, title = _parse_ad_url(ad_url)
        ad = db.query(Advertisement).filter_by(source_url=ad_url).first()
        if ad:
            ad.last_seen = now
            ad.is_active = True
        else:
            detail = data.ad_details.get(ad_url, {})
            ad_location = detail.get("location") or data.location
            ad_desc = detail.get("description") or None
            ad_pub = _parse_date(detail.get("published_at_str", ""))
            db.add(Advertisement(
                profile_id=profile.id,
                source_url=ad_url,
                category=cat,
                title=title,
                location=ad_location,
                description=ad_desc,
                published_at=ad_pub,
                first_seen=now,
                last_seen=now,
            ))

    if seen_ad_urls:
        db.query(Advertisement).filter(
            Advertisement.profile_id == profile.id,
            Advertisement.source_url.notin_(seen_ad_urls),
        ).update({"is_active": False}, synchronize_session=False)

    db.commit()
    return is_new, is_changed


async def add_missing_photos(
    db: Session, profile_id: str, photo_urls: list[str], run: ScrapeRun, limit: int = 60
) -> int:
    """Download photos of `photo_urls` that this profile doesn't have yet.

    Touches nothing else on the profile. Same two-phase pattern as upsert_profile:
    no DB connection is held while downloading (Turso stream expiry).
    """
    existing = {
        photo_key(row[0]) for row in db.query(Photo.source_url).filter(Photo.profile_id == profile_id).all()
    }
    next_position = len(existing)
    new_urls = [u for u in photo_urls if photo_key(u) not in existing][:limit]
    db.commit()
    if not new_urls:
        return 0

    downloaded = await _download_new_photos(profile_id, new_urls)

    for i, (url, photo_data) in enumerate(downloaded):
        db.add(Photo(profile_id=profile_id, source_url=url, position=next_position + i, **photo_data))
    run.photos_downloaded = (run.photos_downloaded or 0) + len(downloaded)
    db.commit()
    return len(downloaded)


def _agency_diff(profile: AgencyProfile, data) -> list[dict]:
    """Human-readable differences between the stored profile and a fresh scrape."""
    def loads(s, default):
        try:
            return json.loads(s) if s else default
        except Exception:
            return default

    out: list[dict] = []
    if (profile.name or "") != (data.name or ""):
        out.append({"field": "Naam", "old": profile.name, "new": data.name})
    old_d, new_d = loads(profile.details, {}), data.details
    for k in list(old_d) + [k for k in new_d if k not in old_d]:
        if old_d.get(k) != new_d.get(k):
            out.append({"field": k, "old": old_d.get(k), "new": new_d.get(k)})
    old_s, new_s = loads(profile.services, {}), data.services
    for k in list(old_s) + [k for k in new_s if k not in old_s]:
        if old_s.get(k) != new_s.get(k):
            out.append({"field": f"Dienst: {k}", "old": old_s.get(k), "new": new_s.get(k)})
    old_r, new_r = loads(profile.regions, []), data.regions
    if set(old_r) != set(new_r):
        out.append({"field": "Regio", "old": ", ".join(old_r) or None, "new": ", ".join(new_r) or None})
    if (profile.description or "").strip() != (data.description or "").strip():
        out.append({"field": "Beschrijving", "old": None, "new": None})   # too long to show inline
    return out


async def upsert_agency_profile(db: Session, data, run: ScrapeRun, is_listed: bool = True,
                                record_events: bool = True) -> tuple[bool, bool, int]:
    """Store one agency profile page (see app/scraper/agency.py). Returns (is_new, is_changed, photos_added).

    Every observed change is also written as an AgencyEvent (timeline in tab Bureaus).
    record_events=False for the very first import, which is the baseline, not news.

    Same two-phase pattern as upsert_profile: no DB connection is held while downloading photos.
    """
    now = datetime.utcnow()
    profile = db.query(AgencyProfile).filter_by(source_url=data.source_url).first()

    # Same URL, different body measurements ⇒ the site reused the page for another person.
    # Keep the old one as history (inactive, URL suffixed) and start a fresh profile.
    if profile and profile.person_key and data.person_key and profile.person_key != data.person_key:
        logger.info("Bureauprofiel %s hergebruikt (%s → %s): oud profiel bewaard",
                    data.source_url, profile.name, data.name)
        profile.source_url = f"{profile.source_url}#vervangen-{now:%Y%m%d%H%M}"
        profile.is_active = False
        db.commit()
        profile = None

    is_new = profile is None
    profile_id = str(uuid.uuid4()) if is_new else profile.id
    existing_urls = set() if is_new else {
        r[0] for r in db.query(AgencyPhoto.source_url).filter(AgencyPhoto.profile_id == profile_id).all()
    }
    new_photo_urls = [u for u in data.photo_urls if u not in existing_urls][:40]
    db.commit()  # release the connection before downloading

    downloaded = await _download_new_photos(profile_id, new_photo_urls)

    new_values = {
        "name": data.name,
        "description": data.description or None,
        "details": json.dumps(data.details, ensure_ascii=False),
        "services": json.dumps(data.services, ensure_ascii=False),
        "regions": json.dumps(data.regions, ensure_ascii=False),
        "person_key": data.person_key,
    }
    events: list[tuple[str, object]] = []   # (kind, detail)
    if is_new:
        profile = AgencyProfile(id=profile_id, site=data.site, source_url=data.source_url, first_seen=now)
        db.add(profile)
        is_changed = False
        events.append(("new", None))
    else:
        profile = db.query(AgencyProfile).filter_by(id=profile_id).first()
        is_changed = any(getattr(profile, k) != v for k, v in new_values.items())
        if profile.is_active is False:
            events.append(("back", None))
        if is_changed:
            diff = _agency_diff(profile, data)
            if diff:
                events.append(("changed", diff))
        if bool(profile.is_listed) != is_listed:
            events.append(("listed" if is_listed else "hidden", None))
        if downloaded:
            events.append(("photos", {"count": len(downloaded)}))
    for k, v in new_values.items():
        setattr(profile, k, v)
    if not is_new and bool(profile.is_listed) != is_listed:
        is_changed = True   # moved on/off the overview
    profile.last_seen = now
    profile.is_active = True
    profile.is_listed = is_listed
    if is_changed:
        profile.last_changed = now
    db.flush()

    for i, (url, photo_data) in enumerate(downloaded):
        db.add(AgencyPhoto(profile_id=profile_id, source_url=url, position=len(existing_urls) + i, **photo_data))
    run.photos_downloaded = (run.photos_downloaded or 0) + len(downloaded)
    if record_events:
        for kind, detail in events:
            db.add(AgencyEvent(
                at=now, run_id=run.id, profile_id=profile_id, site=data.site, person_key=data.person_key,
                name=data.name, kind=kind, detail=json.dumps(detail, ensure_ascii=False) if detail else None,
            ))
    db.commit()
    return is_new, is_changed, len(downloaded)
