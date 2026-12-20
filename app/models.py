import uuid
import enum
from datetime import datetime

from sqlalchemy import (
    Column, String, Text, DateTime, Boolean, Float,
    ForeignKey, Integer, Enum as SAEnum,
)
from sqlalchemy.orm import DeclarativeBase, relationship


class Base(DeclarativeBase):
    pass


class ScrapeStatus(str, enum.Enum):
    running = "running"
    completed = "completed"
    failed = "failed"
    stopped = "stopped"


class Profile(Base):
    __tablename__ = "profiles"

    id           = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    source_url   = Column(String(2048), unique=True, nullable=False, index=True)
    username     = Column(String(255), index=True)
    display_name = Column(String(255), index=True)
    bio          = Column(Text)
    phone        = Column(String(64))
    location     = Column(String(255), index=True)
    price        = Column(String(128))
    extra_data   = Column(Text)
    is_active    = Column(Boolean, default=True, index=True)
    is_archived  = Column(Boolean, default=False, index=True)
    first_seen   = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    last_scraped = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    last_changed = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    is_contacted   = Column(Boolean, default=False, index=True)
    contacted_at   = Column(DateTime, nullable=True)
    contacted_note = Column(Text, nullable=True)
    is_visited     = Column(Boolean, default=False, index=True)
    visited_at     = Column(DateTime, nullable=True)
    visited_note   = Column(Text, nullable=True)
    is_favourite   = Column(Boolean, default=False, index=True)

    photos = relationship(
        "Photo",
        back_populates="profile",
        cascade="all, delete-orphan",
        order_by="Photo.position",
    )
    advertisements = relationship(
        "Advertisement",
        back_populates="profile",
        cascade="all, delete-orphan",
        order_by="Advertisement.last_seen.desc()",
    )
    visits = relationship(
        "Visit",
        back_populates="profile",
        cascade="all, delete-orphan",
        lazy="select",
    )


class Photo(Base):
    __tablename__ = "photos"

    id                = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    profile_id        = Column(String(36), ForeignKey("profiles.id", ondelete="CASCADE"), nullable=False, index=True)
    source_url        = Column(String(2048), nullable=False)
    r2_key            = Column(String(1024), nullable=False)
    r2_url            = Column(String(2048), nullable=False)
    thumbnail_r2_key  = Column(String(1024))
    thumbnail_r2_url  = Column(String(2048))
    position          = Column(Integer, default=0)
    downloaded_at     = Column(DateTime, default=datetime.utcnow)
    file_size_bytes   = Column(Integer)
    width             = Column(Integer)
    height            = Column(Integer)

    profile = relationship("Profile", back_populates="photos")


class ScrapeRun(Base):
    __tablename__ = "scrape_runs"

    id                = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    started_at        = Column(DateTime, default=datetime.utcnow, nullable=False)
    finished_at       = Column(DateTime)
    status            = Column(SAEnum(ScrapeStatus), default=ScrapeStatus.running)
    profiles_found     = Column(Integer, default=0)
    profiles_processed = Column(Integer, default=0)
    profiles_new       = Column(Integer, default=0)
    profiles_updated   = Column(Integer, default=0)
    profiles_skipped   = Column(Integer, default=0)
    photos_downloaded  = Column(Integer, default=0)
    error_message      = Column(Text)
    run_type           = Column(String(32), default="full")   # "full" or "search"
    search_config      = Column(Text, nullable=True)          # JSON: {cities, provinces, categories}
    saved_search_id    = Column(String(36), nullable=True)    # FK to saved_searches (soft ref)


class SavedSearch(Base):
    __tablename__ = "saved_searches"

    id                      = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    name                    = Column(String(255), nullable=False)
    center_city             = Column(String(255), nullable=False)  # city slug (bv. "antwerpen")
    radius_km               = Column(Integer, default=50)
    categories              = Column(Text, nullable=True)          # JSON list: ["escort", ...]
    age_min                 = Column(Integer, nullable=True)
    age_max                 = Column(Integer, nullable=True)
    filters                 = Column(Text, nullable=True)          # JSON, see scraper/search.py FILTER_LABELS
    schedule_interval_hours = Column(Integer, default=24)
    max_pages_per_city      = Column(Integer, default=5)
    is_active               = Column(Boolean, default=True)
    last_run_at             = Column(DateTime, nullable=True)
    created_at              = Column(DateTime, default=datetime.utcnow)


class Advertisement(Base):
    __tablename__ = "advertisements"

    id           = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    profile_id   = Column(String(36), ForeignKey("profiles.id", ondelete="CASCADE"), nullable=False, index=True)
    source_url   = Column(String(2048), unique=True, nullable=False)
    title        = Column(String(512))
    category     = Column(String(128), index=True)
    location     = Column(String(255), index=True)
    description  = Column(Text)
    published_at = Column(DateTime, nullable=True)
    first_seen   = Column(DateTime, default=datetime.utcnow)
    last_seen    = Column(DateTime, default=datetime.utcnow)
    is_active    = Column(Boolean, default=True, index=True)

    profile = relationship("Profile", back_populates="advertisements")


class Visit(Base):
    __tablename__ = "visits"

    id          = Column(Integer, primary_key=True, autoincrement=True)
    profile_id  = Column(String(36), ForeignKey("profiles.id", ondelete="CASCADE"), nullable=False, index=True)
    visited_at  = Column(DateTime, nullable=False)
    amount      = Column(Float, nullable=True)
    hotel_cost  = Column(Float, nullable=True)
    extra_cost  = Column(Float, nullable=True)
    note        = Column(Text, nullable=True)

    profile = relationship("Profile", back_populates="visits")


class ProfileNote(Base):
    """The user's own dated notes about a contact."""
    __tablename__ = "profile_notes"

    id         = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    profile_id = Column(String(36), ForeignKey("profiles.id", ondelete="CASCADE"), nullable=False, index=True)
    noted_at   = Column(DateTime, nullable=False)
    text       = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class WhatsappChat(Base):
    """Imported chat export, one per profile (see app/whatsapp_chat.py)."""
    __tablename__ = "whatsapp_chats"

    profile_id    = Column(String(36), ForeignKey("profiles.id", ondelete="CASCADE"), primary_key=True)
    messages      = Column(Text, nullable=False)      # JSON [[iso local time, 1 = mine, text], ...]; can be large
    message_count = Column(Integer, default=0)
    first_at      = Column(DateTime)                  # local time, as in the export: no to_local
    last_at       = Column(DateTime)
    me            = Column(String(255), nullable=True)   # own name in the export, recognises the next one
    imported_at   = Column(DateTime, default=datetime.utcnow)


class ScraperSettings(Base):
    __tablename__ = "scraper_settings"

    id                      = Column(String(8), primary_key=True, default="settings")
    min_age                 = Column(Integer, nullable=True)
    max_age                 = Column(Integer, nullable=True)
    min_weight              = Column(Integer, nullable=True)
    max_weight              = Column(Integer, nullable=True)
    min_height              = Column(Integer, nullable=True)
    max_height              = Column(Integer, nullable=True)
    gender_filter           = Column(Text, nullable=True)  # comma-separated: "Vrouw,Man,Trans,Koppel"
    scrape_interval_minutes = Column(Integer, nullable=True)
    window_0_6              = Column(Integer, nullable=False, server_default="1")
    window_6_12             = Column(Integer, nullable=False, server_default="1")
    window_12_18            = Column(Integer, nullable=False, server_default="1")
    window_18_24            = Column(Integer, nullable=False, server_default="1")
    filter_groups           = Column(Text, nullable=True)  # JSON array van filtergroepen
    agency_interval_minutes = Column(Integer, nullable=True)  # bureausites; None = standaard (60)
    whatsapp_template       = Column(Text, nullable=True)     # NL; {naam} = profielnaam; None = standaardtekst
    whatsapp_template_en    = Column(Text, nullable=True)
    nl_enabled              = Column(Integer, nullable=False, server_default="0")  # also scrape redlights.nl


# ── Bureausites (escortlust, escortsensueel, escortbellen, escort-dreamteam) ──
# One row per profile *page*. The same person is often listed on two sites under
# a slightly different name; `person_key` (height|weight|cup) groups those pages.

class AgencyProfile(Base):
    __tablename__ = "agency_profiles"

    id           = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    site         = Column(String(32), nullable=False, index=True)       # slug, see app/scraper/agency.py SITES
    source_url   = Column(String(2048), unique=True, nullable=False, index=True)
    name         = Column(String(255), index=True)
    description  = Column(Text)
    details      = Column(Text)   # JSON {"Leeftijd": "31", "Lengte": "150", ...}
    services     = Column(Text)   # JSON {"Tongzoenen": "ja" | "nee" | "op aanvraag"}
    regions      = Column(Text)   # JSON ["Antwerpen", "Oost-Vlaanderen"]
    person_key   = Column(String(64), index=True, nullable=True)
    first_seen   = Column(DateTime, default=datetime.utcnow)
    last_seen    = Column(DateTime, default=datetime.utcnow)   # last time it was listed on the site
    last_changed = Column(DateTime, nullable=True)
    is_active    = Column(Boolean, default=True, index=True)   # page still exists on the site
    is_listed    = Column(Boolean, default=True, index=True)   # linked from the overview (False = only via sitemap)
    is_favourite = Column(Boolean, default=False, index=True)

    photos = relationship(
        "AgencyPhoto",
        back_populates="profile",
        cascade="all, delete-orphan",
        order_by="AgencyPhoto.position",
    )


class AgencyPhoto(Base):
    __tablename__ = "agency_photos"

    id               = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    profile_id       = Column(String(36), ForeignKey("agency_profiles.id", ondelete="CASCADE"), nullable=False, index=True)
    source_url       = Column(String(2048), nullable=False)
    r2_key           = Column(String(1024), nullable=False)
    r2_url           = Column(String(2048), nullable=False)
    thumbnail_r2_key = Column(String(1024))
    thumbnail_r2_url = Column(String(2048))
    position         = Column(Integer, default=0)
    downloaded_at    = Column(DateTime, default=datetime.utcnow)
    file_size_bytes  = Column(Integer)
    width            = Column(Integer)
    height           = Column(Integer)

    profile = relationship("AgencyProfile", back_populates="photos")


class AgencyEvent(Base):
    """What changed on the agency sites, one row per observation (tab Bureaus → Activiteit).

    kind: new | back (online again) | offline | changed | photos | listed (back on the
    overview) | hidden (only reachable via sitemap). `detail` is JSON: for "changed" a
    list of {"field", "old", "new"}, for "photos" {"count": n}.
    Name/site/person_key are copied so the timeline still reads well after a profile is gone.
    """
    __tablename__ = "agency_events"

    id         = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    at         = Column(DateTime, default=datetime.utcnow, index=True)
    run_id     = Column(String(36), nullable=True, index=True)
    profile_id = Column(String(36), ForeignKey("agency_profiles.id", ondelete="CASCADE"), nullable=True, index=True)
    site       = Column(String(32), index=True)
    person_key = Column(String(64), nullable=True)
    name       = Column(String(255))
    kind       = Column(String(16), nullable=False, index=True)
    detail     = Column(Text, nullable=True)
