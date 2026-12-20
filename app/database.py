import logging

import libsql_experimental as libsql
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool
from app.config import settings


class _LibSQLConnection:
    """Wraps libsql connection to fill in missing sqlite3-compat methods."""

    def __init__(self, conn):
        self._conn = conn

    def __getattr__(self, name):
        return getattr(self._conn, name)

    # SQLAlchemy's SQLite dialect calls this; libsql doesn't support it
    def create_function(self, name, num_params, func, deterministic=False):
        pass

    def cursor(self):
        return self._conn.cursor()

    def execute(self, *a, **kw):
        return self._conn.execute(*a, **kw)

    def executemany(self, *a, **kw):
        return self._conn.executemany(*a, **kw)

    def commit(self):
        return self._conn.commit()

    def rollback(self):
        return self._conn.rollback()

    def close(self):
        return self._conn.close()


def _make_connection():
    conn = libsql.connect(
        database=settings.TURSO_DATABASE_URL,
        auth_token=settings.TURSO_AUTH_TOKEN,
    )
    return _LibSQLConnection(conn)


engine = create_engine("sqlite://", creator=_make_connection, poolclass=NullPool)
SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)


def init_db():
    from app.models import Base
    from sqlalchemy import text
    Base.metadata.create_all(bind=engine)
    # Add columns introduced after initial table creation
    _migrate(text("ALTER TABLE scraper_settings ADD COLUMN gender_filter TEXT"))
    _migrate(text("ALTER TABLE scraper_settings ADD COLUMN scrape_interval_minutes INTEGER"))
    _migrate(text("ALTER TABLE profiles ADD COLUMN is_archived INTEGER DEFAULT 0"))
    _migrate(text("ALTER TABLE scrape_runs ADD COLUMN profiles_processed INTEGER DEFAULT 0"))
    _migrate(text("ALTER TABLE advertisements ADD COLUMN description TEXT"))
    _migrate(text("ALTER TABLE advertisements ADD COLUMN published_at DATETIME"))
    _migrate(text("ALTER TABLE profiles ADD COLUMN is_contacted BOOLEAN DEFAULT 0"))
    _migrate(text("ALTER TABLE profiles ADD COLUMN contacted_at DATETIME"))
    _migrate(text("ALTER TABLE profiles ADD COLUMN contacted_note TEXT"))
    _migrate(text("ALTER TABLE profiles ADD COLUMN is_visited BOOLEAN DEFAULT 0"))
    _migrate(text("ALTER TABLE profiles ADD COLUMN visited_at DATETIME"))
    _migrate(text("ALTER TABLE profiles ADD COLUMN visited_note TEXT"))
    _migrate(text("ALTER TABLE scrape_runs ADD COLUMN profiles_skipped INTEGER DEFAULT 0"))
    _migrate(text("ALTER TABLE profiles ADD COLUMN is_favourite BOOLEAN DEFAULT 0"))
    _migrate(text("""CREATE TABLE IF NOT EXISTS visits (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
        visited_at DATETIME NOT NULL,
        amount REAL,
        note TEXT
    )"""))
    _migrate(text("ALTER TABLE visits ADD COLUMN hotel_cost REAL"))
    _migrate(text("ALTER TABLE visits ADD COLUMN extra_cost REAL"))
    _migrate(text("ALTER TABLE scraper_settings ADD COLUMN window_0_6 INTEGER NOT NULL DEFAULT 1"))
    _migrate(text("ALTER TABLE scraper_settings ADD COLUMN window_6_12 INTEGER NOT NULL DEFAULT 1"))
    _migrate(text("ALTER TABLE scraper_settings ADD COLUMN window_12_18 INTEGER NOT NULL DEFAULT 1"))
    _migrate(text("ALTER TABLE scraper_settings ADD COLUMN window_18_24 INTEGER NOT NULL DEFAULT 1"))
    _migrate(text("ALTER TABLE scraper_settings ADD COLUMN filter_groups TEXT"))
    _migrate(text("ALTER TABLE scraper_settings ADD COLUMN agency_interval_minutes INTEGER"))
    _migrate(text("ALTER TABLE scraper_settings ADD COLUMN whatsapp_template TEXT"))
    _migrate(text("ALTER TABLE scraper_settings ADD COLUMN whatsapp_template_en TEXT"))
    _migrate(text("ALTER TABLE scraper_settings ADD COLUMN nl_enabled INTEGER NOT NULL DEFAULT 0"))
    _move_contact_notes()
    _migrate(text("ALTER TABLE scrape_runs ADD COLUMN run_type TEXT DEFAULT 'full'"))
    _migrate(text("ALTER TABLE scrape_runs ADD COLUMN search_config TEXT"))
    _migrate(text("ALTER TABLE scrape_runs ADD COLUMN saved_search_id TEXT"))
    _migrate(text("""CREATE TABLE IF NOT EXISTS saved_searches (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        center_city TEXT NOT NULL,
        radius_km INTEGER DEFAULT 50,
        categories TEXT,
        age_min INTEGER,
        age_max INTEGER,
        schedule_interval_hours INTEGER DEFAULT 24,
        max_pages_per_city INTEGER DEFAULT 5,
        is_active INTEGER DEFAULT 1,
        last_run_at DATETIME,
        created_at DATETIME
    )"""))
    _migrate(text("ALTER TABLE saved_searches ADD COLUMN filters TEXT"))
    _migrate(text("""INSERT INTO visits (profile_id, visited_at, note)
        SELECT id, visited_at, visited_note FROM profiles
        WHERE is_visited = 1 AND visited_at IS NOT NULL
          AND id NOT IN (SELECT DISTINCT profile_id FROM visits)"""))
    # Indexes voor betere query performance
    _migrate(text("CREATE INDEX IF NOT EXISTS idx_profiles_active_scraped ON profiles (is_active, last_scraped DESC)"))
    _migrate(text("CREATE INDEX IF NOT EXISTS idx_profiles_is_archived ON profiles (is_archived)"))
    _migrate(text("CREATE INDEX IF NOT EXISTS idx_profiles_is_contacted ON profiles (is_contacted)"))
    _migrate(text("CREATE INDEX IF NOT EXISTS idx_profiles_is_visited ON profiles (is_visited)"))
    _migrate(text("CREATE INDEX IF NOT EXISTS idx_profiles_is_favourite ON profiles (is_favourite)"))
    _migrate(text("CREATE INDEX IF NOT EXISTS idx_profiles_first_seen ON profiles (first_seen)"))
    _migrate(text("CREATE INDEX IF NOT EXISTS idx_profiles_last_changed ON profiles (last_changed)"))
    _migrate(text("CREATE INDEX IF NOT EXISTS idx_profiles_location ON profiles (location)"))
    _migrate(text("CREATE INDEX IF NOT EXISTS idx_profiles_display_name ON profiles (display_name)"))
    _migrate(text("CREATE INDEX IF NOT EXISTS idx_scrape_runs_started_at ON scrape_runs (started_at)"))
    _migrate(text("CREATE INDEX IF NOT EXISTS idx_ads_category ON advertisements (category)"))
    _migrate(text("CREATE INDEX IF NOT EXISTS idx_ads_is_active ON advertisements (is_active)"))
    _migrate(text("CREATE INDEX IF NOT EXISTS idx_ads_location ON advertisements (location)"))
    with engine.connect() as conn:
        conn.execute(text(
            "UPDATE scrape_runs SET status='failed', "
            "error_message='Onderbroken bij herstart', "
            "finished_at=datetime('now') "
            "WHERE status='running'"
        ))
        conn.commit()


def _move_contact_notes():
    """The single contacted_note became a list of dated notes (profile_notes). One transaction:
    a note is only cleared once it has been copied."""
    from sqlalchemy import text
    try:
        with engine.begin() as conn:
            conn.execute(text("""INSERT INTO profile_notes (id, profile_id, noted_at, text, created_at)
                SELECT lower(hex(randomblob(16))), id, COALESCE(contacted_at, datetime('now')), contacted_note, datetime('now')
                FROM profiles WHERE contacted_note IS NOT NULL AND trim(contacted_note) <> ''"""))
            conn.execute(text("UPDATE profiles SET contacted_note = NULL WHERE contacted_note IS NOT NULL"))
    except Exception:
        logging.getLogger(__name__).exception("Contactnotities overzetten mislukt; oude notities blijven bewaard")


def _migrate(stmt):
    try:
        with engine.connect() as conn:
            conn.execute(stmt)
            conn.commit()
    except Exception:
        pass  # Column already exists
