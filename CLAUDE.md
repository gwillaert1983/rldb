# RLDB

Privé dashboard dat redlights.be scrapet en profielen opslaat.

## Stack

- **Backend**: FastAPI + SQLAlchemy ORM
- **Database**: Turso (libSQL/SQLite-compatible, hosted). Connectie via `libsql_experimental`. Migraties draaien handmatig via `_migrate()` in `app/database.py` (try/except rond ALTER TABLE).
- **Templates**: Jinja2 — gedeelde instantie in `app/templates_config.py` (bevat `from_json` filter voor extra_data JSON parsing in templates)
- **Scraper**: Playwright async browser automation (`app/scraper/`)
- **Foto's**: Cloudflare R2 via boto3 (`app/scraper/photos.py`)
- **Scheduler**: APScheduler BackgroundScheduler (`app/scheduler.py`)
- **Deploy**: Docker (`linux/amd64` target) op Railway

## Kritieke constraints

- **Turso stream expiry**: HTTP streams sluiten na ~70s idle. Foto-downloads zijn gecapped op 20/profiel/run. DB session recovery zit in `app/scheduler.py` (`_refresh_db_if_needed`).
- **Routes = `def`, niet `async def`**: elke DB-call is een synchrone HTTP-roundtrip naar Turso. In een `async def` blokkeert dat de hele event loop → de volledige site hangt bij één trage query. Sync `def` draait in FastAPI's threadpool. JSON-body via `body: dict = Body(...)` i.p.v. `await request.json()`. Enkel async laten als er echt iets ge-await wordt (Playwright, `request.form()`). De nav-indicator pollt `/status/running` (geen DB), niet `/status/data`.
- **AVIF**: Pillow kan `.avif` niet decoderen → thumbnail = de 512×800-variant die a.rl.be zelf serveert (`/photos/512/800/rnl/...`), anders full-size URL.
- **Foto-selector**: `PHOTO_LINK_SELECTOR` in `app/scraper/profile.py`. De site stapte ~24/11/2026 over van `data-fancybox="gallery"` naar `data-media-gallery`; de oude selector faalde stil (0 foto's per run). Krijgen runs plots 0 foto's → eerst deze selector en `PHOTO_URL` (toegelaten hosts) checken.
- **Fotohost**: op 01/01/2027 verhuisd van `a.rl.be`/`photos.redlights.nl` (.avif) naar `cdn.redlights.be`/`cdn.redlights.nl` (.jpg). Ontdubbelen gebeurt daarom op `photo_key()` (`<id>/<naam>`, in `photos.py`), nooit op volledige URL: anders worden alle bekende foto's opnieuw gedownload.
- **Redlights.nl**: zelfde software als .be, andere fotohost (`cdn.redlights.nl`, `PHOTO_URL`) en categorie `thuisontvangst`. Schakelaar `ScraperSettings.nl_enabled` (`/settings/planning`, standaard uit); lift mee met de gewone run, hoogstens 1× per uur (`NL_INTERVAL_SECONDS`), bij handmatig starten altijd. Site wordt afgeleid uit `source_url`; lijstfilter `site=be|nl`. Gericht zoeken werkt enkel op .be.
- **Foto's aanvullen**: knop op `/status` (`POST /photos/backfill`) → run_type `"photos"`: bezoekt profielen zonder foto's (ook gearchiveerd) + alle actieve, downloadt enkel ontbrekende foto's.
- **`extra_data`**: JSON opgeslagen als TEXT in SQLite (niet JSONB). Filtering via ILIKE op de JSON-tekst.
- **Paginatie**: Gebruikt JS `goToPage()` + `URLSearchParams` omdat multi-select herhaalde URL params genereert die niet in Jinja2 `<a href>` links passen.
- **Advertentie scraping**: Ad-pagina's worden gescraped voor beschrijving, locatie en publicatiedatum. Alleen NIEUWE ad URLs (niet eerder in DB gezien) worden bezocht — bestaande ads worden overgeslagen. Logica in `app/scheduler.py` na `scrape_profile()`; `scrape_ad_page()` opent een nieuwe Playwright page per ad-URL.
- **Gericht zoeken** (`/zoeken`, `app/scraper/search.py`): gebruikt de stadspagina's `/regio/{prov}/{stad}.html` met de filters van de site zelf (`c[]`, `d`, `nationality[]`, `possibilities[]`, …) via httpx, geen Playwright. **Nooit `/zoeken/?q=`**: dat redirect naar de ongefilterde homepage. Een onbekende stad geeft een gewone 200-pagina met advertenties uit heel België → `search_ads` controleert of de stad aangevinkt staat en gooit anders `SearchError`. Filter-id's staan in `search_options.json` (gekopieerd uit het filterformulier). Meerdere diensten = EN, andere filters = OF. Advertenties van gearchiveerde profielen worden niet opnieuw bezocht. `/ajax/?` staat in robots.txt → niet gebruiken.
- **Snelheid van lijsten**: lijstpagina's halen rijen op via `_fetch_page()` (zet `profile.cover_url`, laadt nooit alle `photos`). Filterlijstjes komen uit één SQL-query met `json_extract`/`json_each` en worden 10 min gecachet (`_dropdown_cache`) → nooit `extra_data` van alle profielen ophalen (>4 MB). `/profiles/more` doet geen `count()` maar haalt 1 rij extra op. GZip staat aan in `main.py`.

## Bureausites (tab "Bureaus")

- 4 zustersites van één bureau: escortlust.com, escortsensueel.com, escortbellen.com, escort-dreamteam.com. Config in `SITES` (`app/scraper/agency.py`).
- Statische ASP-pagina's → **httpx, geen Playwright**. Generieke regel-parser: naam uit `<h1>`, "Label: waarde"-kenmerken, regio's, diensten via icoon vóór de naam (groen/OK = ja, rood/cancel = nee, blauw/help = "afhankelijk van omstandigheden").
- Foto's: `/fileprofielafbeelding.asp?PropID=N`, geserveerd als `text/html` → type wordt uit de bytes gesnift (`_sniff_image_type` in photos.py).
- **Bundelen**: dezelfde dame staat vaak op 2 sites met licht andere naam (Lyna/Lina). `person_key` = lengte-gewicht-cup groepeert ze (leeftijd bewust niet). Foto's zijn per site verschillend → niet ontdubbelen.
- **Verborgen profielen**: `sitemap.xml` bevat profielpagina's die niet in het overzicht staan → `is_listed=False`. `is_active=False` = pagina weg. Hergebruikte URL met andere person_key → oud profiel bewaard met `#vervangen-…`-suffix.
- Job `run_agency_job` standaard elk uur (+1 min na start), eigen lock, los van de redlights-scrape. ScrapeRun `run_type="agency"`. Interval instelbaar op `/settings` (`ScraperSettings.agency_interval_minutes`, min 15; `get_agency_interval()` / `reschedule_agency_interval()` — enkel herplannen als de waarde wijzigt, want dat herstart de teller).
- **Activiteit** (`/bureaus/activiteit`): `AgencyEvent`-log (new / back / changed / photos / listed / hidden / offline), geschreven in `upsert_agency_profile` (diff via `_agency_diff`) en bij offline-markering in de job. De allereerste import schrijft géén events (baseline). Pagina toont tellers per periode, heatmap (dagdeel × weekdag, zoals op /status) en tijdlijn per dag; events van dezelfde persoon/soort in één run worden samengevoegd. De heatmap op `/status` telt bureau-runs niet mee.

## Lokaal draaien

```bash
docker compose up --build
```

App draait op `localhost:8000`.

## UI-architectuur

- **Layout — 3 gescheiden toestellen** (`base.html`, CSS-klassen `.dev-phone` / `.dev-tablet` / `.dev-desktop`, puur media queries op breedte + `pointer`):
  - **Telefoon** (<768px): app-bar (titel, terugknop op detailpagina's) + onderste tabbalk (Profielen, Swipe, Bureaus, Zoeken, Meer → bottom sheet met de rest). `--tabbar-h` CSS-var: fixed onderbalken (selectiebalk, toast) gebruiken `bottom: calc(1.5rem + var(--tabbar-h))`.
  - **iPad** (768–1279px, of touch ≥1280): zijrail met icoon + label.
  - **PC** (≥1280px met muis): topbalk met dropdowns.
  - Eén navigatiemodel (`groups`, `is`) voedt alle drie. Scraper-indicator = elk element met `data-scraper-dot` (15s polling). Body = `100dvh`; `<main id="app-main">` is de scrollcontainer (`relative`, swipe-pagina vult hem via `absolute inset-0`).
- **Dashboard**: Links een vaste sidebar (filters altijd zichtbaar, 208px), rechts het profiel-grid/lijst
- **Filters**: Dynamische dropdowns — alleen waarden die effectief in DB bestaan. Provincie filter via `PROVINCE_CITIES` in `dashboard.py` (volledige Belgische gemeentelijst). Persistentie via localStorage + auto-redirect op kale `/`
- **Lijstpositie**: `<main>` is de scrollcontainer (niet window), dus de browser herstelt niets zelf. Dashboard bewaart `{url, pages, scroll, ids, lastId}` in sessionStorage (`rldb:list`) en herstelt via `/profiles/more?page=2&pages=N`. Detailpagina gebruikt `ids` voor vorige/volgende en logt archiveer/fav-acties in `rldb:changes`. Grid-kaart en lijstrij delen `data-card="<id>"` (geen `id=`). Niet terug `location.reload()` op `pageshow` zetten.
- **WhatsApp-knop** (profieldetail): `wa.me`-link met vooraf ingevulde tekst (`app/whatsapp.py`). `wa_language()`: Nederlands als het profiel Nederlands spreekt of uit België/Nederland komt, anders Engels. Sjablonen met `{naam}` in `ScraperSettings.whatsapp_template` (NL) en `whatsapp_template_en`; None = standaardtekst. `extra_data.whatsapp` = nummer uit de WhatsApp-knop van de site (bevestigd), anders valt de knop terug op `phone`. Bewust één gesprek per keer, geen bulkverzending.
- **Mijn notities** (profieldetail, `_my_notes.html` + `_my_notes_js.html`, routes in `app/routers/contact.py`): gedateerde notities (`profile_notes`), notitie per bezoek en een geïmporteerd WhatsApp-gesprek (`whatsapp_chats`, één rij per profiel met JSON; nooit meeladen in lijsten). Parser `app/whatsapp_chat.py`: iPhone- en Android-export, zip/txt/plakken, enkel tekst. Opnieuw importeren voegt alleen nieuwe berichten toe. `profiles.contacted_note` is vervangen door `profile_notes` (`_move_contact_notes()`).
- **Instellingen**: `/settings` = menu (telefoon) of menu + eerste onderdeel (≥768px); onderdelen `/settings/{planning,filters,whatsapp,beheer}` in `app/templates/settings/`, elk met een eigen POST die enkel zijn eigen velden bewaart. Nieuw onderdeel → `SECTIONS` + `_menu()` in `settings.py`. Templatevariabelen niet `groups`, `is`, `path` of `titles` noemen: `base.html` overschrijft die.
- **Foto's op detailpagina's**: `_gallery.html` (profiel + bureau) = native scroll-snap strips, `object-fit: contain`; vage kopie van de foto vult de rest van het vak (`--bg` op de slide); lightbox wordt aan `<body>` gehangen. Verwacht `gallery` (lijst URL's) en thumbs `id="thumb-<i>"`.
- **Invoervelden ≥16px op touch** (`base.html`, `login.html`): iOS zoomt in op kleinere velden en blijft ingezoomd op de volgende pagina's. Niet overschrijven.
- **Coverfoto's**: vak = `photo-box aspect-[3/4]` (img absoluut op alle zijden, uitsnede `50% 20%` zodat hoofden zichtbaar blijven).
- **Aanraking**: horizontale vegen altijd via `onSwipeX()` (`base.html`): richtingsvergrendeling + `touchcancel`, anders telt schuin scrollen als veeg (= archiveren!). Pull-to-refresh zit ook in `base.html`; een pagina kan `window.onPullRefresh` zetten om zonder herladen te verversen (dashboard doet dat). Uit op `/swipe` en `/settings/*`, en zodra er iets getypt is.
- **Selecteren in archief**: selectiemodus in `dashboard.html`; "Alles selecteren" haalt via `/profiles/more?ids_only=1` de ids van álle resultaten van het filter op (niet enkel geladen kaarten). Bulkacties gaan in ± 20 stappen met voortgangsbalk (max 200 ids per request, `BULK_MAX`), set-based SQL. Profielen met bezoeken, notities of een gesprek worden nooit verwijderd (`_with_own_data`). Verwijderde profielen die nog online staan, komen terug als nieuw: het archief is ook de "niet meer tonen"-lijst van de scraper.
- **Nummer opzoeken** (bovenaan `/zoeken`, `GET /zoeken/nummer`): `app/phone.py` herleidt elke notatie tot het gedeelde deel (`phone_core`) en zoekt in álle profielen (archief, favoriet, offline), daarna in bio/advertentieteksten. Het gewone zoekveld in lijsten gebruikt dezelfde herleiding als de invoer op een nummer lijkt, maar binnen het bereik van die lijst.
- **App-icoon**: `app/static/` (publiek, geen login), tags in `_icons.html`. Nieuw ontwerp → `?v=` verhogen.
- **Status**: Live voortgangsbalk (profiles_processed / profiles_found) via 5s polling op `/status/data`. Runs per dag: 14 dagen totalen (`/status/days?before=`), losse runs pas bij openen (`/status/day/{datum}?all=1`), lege runs standaard verborgen. ~170 runs/dag → nooit alle runs als ORM-objecten laden; in SQL per UTC-uur optellen en in Python naar Belgische dag omzetten.

## Bestandsstructuur

- `app/main.py` — FastAPI app, registreert routers
- `app/models.py` — SQLAlchemy models (Profile, Photo, Advertisement, ScrapeRun, ScraperSettings)
- `app/database.py` — Turso connectie, `init_db()`, handmatige migraties
- `app/routers/dashboard.py` — Overzicht, detail, archiveer endpoints; `PROVINCE_CITIES` mapping
- `app/routers/settings.py` — Scraper instellingen (interval, filters)
- `app/routers/status.py` — Scrape run status + `/status/data` JSON endpoint
- `app/scraper/` — Playwright scraper (profile.py, listing.py, browser.py, photos.py)
- `app/scheduler.py` — APScheduler + scrape loop met stream-recovery + auto-heractivatie gearchiveerde profielen + bureau-job
- `app/routers/agency.py` — Tab "Bureaus": personen gegroepeerd op `person_key`, detail met vergelijking per site
- `app/scraper/agency.py` — Parser + sitemap-discovery voor de 4 bureausites
- `app/templates_config.py` — Gedeelde Jinja2 instantie met `from_json` filter
