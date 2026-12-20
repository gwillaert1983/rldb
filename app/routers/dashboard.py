import json
import math
import time

import pytz
from datetime import datetime, timedelta
from typing import List

from fastapi import APIRouter, Body, Depends, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import Session, selectinload
from sqlalchemy import case, cast, exists, func, or_, text, Integer as SAInteger

from app.dependencies import get_db, require_login
from app.models import Advertisement, Photo, Profile, ProfileNote, ScraperSettings, ScrapeRun, Visit, WhatsappChat
from app.phone import looks_like_phone, phone_core, phone_matches
from app.templates_config import templates
from app.whatsapp import wa_language, wa_link

# Comprehensive Belgian municipality → province mapping
# Values match Dutch spellings used on redlights.be
PROVINCE_CITIES: dict[str, list[str]] = {
    "Antwerpen": [
        "Aartselaar", "Antwerpen", "Balen", "Beerse", "Berlaar", "Boechout",
        "Bonheiden", "Boom", "Bornem", "Borsbeek", "Brasschaat", "Brecht",
        "Dessel", "Duffel", "Edegem", "Essen", "Geel", "Grobbendonk",
        "Heist-op-den-Berg", "Herentals", "Herenthout", "Herselt",
        "Hoogstraten", "Hulshout", "Kalmthout", "Kapellen", "Kasterlee",
        "Kontich", "Laakdal", "Lier", "Lille", "Lint", "Malle", "Mechelen",
        "Meerhout", "Merksplas", "Mol", "Mortsel", "Niel", "Nijlen", "Olen",
        "Oud-Turnhout", "Putte", "Puurs-Sint-Amands", "Ranst", "Ravels",
        "Retie", "Rijkevorsel", "Rumst", "Schilde", "Schoten",
        "Sint-Amands", "Sint-Katelijne-Waver", "Stabroek", "Turnhout",
        "Vorselaar", "Vosselaar", "Westerlo", "Wijnegem", "Willebroek",
        "Wuustwezel", "Zandhoven", "Zoersel", "Zwijndrecht",
    ],
    "Oost-Vlaanderen": [
        "Aalst", "Aalter", "Assenede", "Berlare", "Beveren", "Brakel",
        "Buggenhout", "De Pinte", "Deinze", "Denderleeuw", "Dendermonde",
        "Destelbergen", "Eeklo", "Erpe-Mere", "Evergem", "Gavere", "Gent",
        "Geraardsbergen", "Haaltert", "Hamme", "Herzele", "Horebeke",
        "Kaprijke", "Kluisbergen", "Kruisem", "Laarne", "Lede", "Lebbeke",
        "Lierde", "Lochristi", "Lokeren", "Maarkedal", "Maldegem",
        "Moerbeke", "Nazareth", "Ninove", "Oosterzele", "Oudenaarde",
        "Ronse", "Sint-Gillis-Waas", "Sint-Laureins", "Sint-Lievens-Houtem",
        "Sint-Martens-Latem", "Sint-Niklaas", "Stekene", "Temse",
        "Waasmunster", "Wetteren", "Wichelen", "Wortegem-Petegem",
        "Zele", "Zelzate", "Zottegem", "Zulte",
    ],
    "West-Vlaanderen": [
        "Anzegem", "Ardooie", "Avelgem", "Beernem", "Blankenberge",
        "Bredene", "Brugge", "Damme", "De Haan", "De Panne", "Deerlijk",
        "Dentergem", "Diksmuide", "Gistel", "Harelbeke", "Hooglede",
        "Houthulst", "Ichtegem", "Ieper", "Ingelmunster", "Izegem",
        "Jabbeke", "Knokke-Heist", "Koekelare", "Koksijde", "Kortemark",
        "Kortrijk", "Langemark-Poelkapelle", "Ledegem", "Lendelede",
        "Lichtervelde", "Lo-Reninge", "Menen", "Middelkerke", "Moorslede",
        "Nieuwpoort", "Oostende", "Oostkamp", "Oostrozebeke", "Oudenburg",
        "Pittem", "Poperinge", "Roeselare", "Ruiselede", "Spiere-Helkijn",
        "Staden", "Tielt", "Torhout", "Veurne", "Vleteren", "Waregem",
        "Wervik", "Wevelgem", "Wielsbeke", "Wingene", "Zedelgem",
        "Zonnebeke", "Zuienkerke", "Zwevegem",
    ],
    "Vlaams-Brabant": [
        "Aarschot", "Affligem", "Asse", "Begijnendijk", "Bekkevoort",
        "Bertem", "Bierbeek", "Boortmeerbeek", "Boutersem", "Diest",
        "Dilbeek", "Galmaarden", "Geetbets", "Glabbeek", "Gooik",
        "Grimbergen", "Haacht", "Halle", "Herent", "Hoegaarden",
        "Hoeilaart", "Holsbeek", "Huldenberg", "Kampenhout", "Kortenberg",
        "Kraainem", "Landen", "Lennik", "Leuven", "Liedekerke",
        "Linkebeek", "Linter", "Londerzeel", "Lubbeek", "Machelen",
        "Meise", "Merchtem", "Opwijk", "Oud-Heverlee", "Overijse",
        "Pepingen", "Rotselaar", "Scherpenheuvel-Zichem",
        "Sint-Genesius-Rode", "Sint-Pieters-Leeuw", "Steenokkerzeel",
        "Ternat", "Tervuren", "Tienen", "Tielt-Winge", "Tremelo",
        "Vilvoorde", "Wemmel", "Wezembeek-Oppem", "Zaventem", "Zemst",
        "Zoutleeuw",
    ],
    "Limburg": [
        "As", "Beringen", "Bilzen", "Bocholt", "Bree", "Diepenbeek",
        "Dilsen-Stokkem", "Genk", "Gingelom", "Halen", "Ham",
        "Hamont-Achel", "Hasselt", "Hechtel-Eksel", "Heers",
        "Herk-de-Stad", "Heusden-Zolder", "Hoeselt",
        "Houthalen-Helchteren", "Kinrooi", "Kortessem", "Lanaken",
        "Leopoldsburg", "Lommel", "Lummen", "Maaseik", "Maasmechelen",
        "Nieuwerkerken", "Oudsbergen", "Peer", "Pelt", "Riemst",
        "Sint-Truiden", "Tessenderlo", "Tongeren", "Wellen", "Zonhoven",
        "Zutendaal",
    ],
    "Brussel": [
        "Anderlecht", "Auderghem", "Oudergem", "Berchem-Sainte-Agathe",
        "Sint-Agatha-Berchem", "Brussel", "Bruxelles", "Etterbeek",
        "Evere", "Forest", "Vorst", "Ganshoren", "Ixelles", "Elsene",
        "Jette", "Koekelberg", "Molenbeek", "Molenbeek-Saint-Jean",
        "Sint-Jans-Molenbeek", "Saint-Gilles", "Sint-Gillis",
        "Saint-Josse-ten-Noode", "Sint-Joost-ten-Node", "Schaarbeek",
        "Schaerbeek", "Uccle", "Ukkel", "Watermael-Boitsfort",
        "Watermaal-Bosvoorde", "Woluwe-Saint-Lambert",
        "Sint-Lambrechts-Woluwe", "Woluwe-Saint-Pierre",
        "Sint-Pieters-Woluwe",
    ],
    "Henegouwen": [
        "Antoing", "Ath", "Beaumont", "Beloeil", "Bernissart", "Binche",
        "Braine-le-Comte", "Brugelette", "Brunehaut",
        "Chapelle-lez-Herlaimont", "Charleroi", "Chatelet", "Châtelet",
        "Chièvres", "Chimay", "Colfontaine", "Comines-Warneton",
        "Komen-Waasten", "Dour", "Ecaussinnes", "Ellezelles", "Enghien",
        "Edingen", "Erquelinnes", "Estinnes", "Farciennes", "Fleurus",
        "Flobecq", "Fontaine-l'Evêque", "Frameries", "Gerpinnes",
        "Ham-sur-Heure-Nalinnes", "Hensies", "Jurbise", "La Louvière",
        "Lens", "Les Bons Villers", "Lessines", "Leuze-en-Hainaut",
        "Lobbes", "Manage", "Merbes-le-Château", "Momignies", "Mons",
        "Bergen", "Morlanwelz", "Mouscron", "Moeskroen", "Péruwelz",
        "Pont-à-Celles", "Quaregnon", "Quévy", "Quiévrain", "Rumes",
        "Saint-Ghislain", "Silly", "Sivry-Rance", "Soignies", "Seneffe",
        "Thuin", "Tournai", "Doornik", "Walcourt",
    ],
    "Namen": [
        "Andenne", "Anhée", "Assesse", "Beauraing", "Bièvre", "Ciney",
        "Couvin", "Dinant", "Doische", "Eghezée", "Fernelmont",
        "Floreffe", "Florennes", "Fosses-la-Ville", "Gembloux", "Gedinne",
        "Gesves", "Hamois", "Hastière", "Havelange",
        "Jemeppe-sur-Sambre", "La Bruyère", "Mettet", "Namur", "Namen",
        "Ohey", "Onhaye", "Philippeville", "Profondeville", "Rochefort",
        "Sambreville", "Sombreffe", "Somme-Leuze", "Viroinval",
        "Vresse-sur-Semois", "Walcourt", "Yvoir",
    ],
    "Luik": [
        "Amel", "Ans", "Anthisnes", "Aywaille", "Bassenge", "Berloz",
        "Beyne-Heusay", "Blegny", "Braives", "Bullange", "Burdinne",
        "Burg-Reuland", "Butgenbach", "Dalhem", "Dison", "Esneux",
        "Eupen", "Ferrières", "Fexhe-le-Haut-Clocher", "Flémalle",
        "Fléron", "Geer", "Grâce-Hollogne", "Hamoir", "Héron", "Herstal",
        "Herve", "Huy", "Hoei", "Juprelle", "Kelmis", "Liège", "Luik",
        "Lierneux", "Limbourg", "Lincent", "Lontzen", "Malmedy",
        "Marchin", "Modave", "Nandrin", "Neupré", "Olne", "Oreye",
        "Ouffet", "Oupeye", "Pepinster", "Plombières", "Raeren",
        "Remicourt", "Saint-Georges-sur-Meuse", "Saint-Nicolas",
        "Seraing", "Sint-Vith", "Sankt Vith", "Soumagne", "Spa",
        "Sprimont", "Stoumont", "Theux", "Thimister-Clermont", "Tinlot",
        "Trooz", "Verlaine", "Verviers", "Villers-le-Bouillet", "Visé",
        "Wanze", "Waremme", "Wasseiges", "Welkenraedt",
    ],
    "Luxemburg": [
        "Arlon", "Aarlen", "Attert", "Aubange", "Bastogne", "Bertogne",
        "Bertrix", "Bouillon", "Chiny", "Daverdisse", "Durbuy", "Erezée",
        "Etalle", "Fauvillers", "Florenville", "Gouvy", "Herbeumont",
        "Hotton", "Houffalize", "La Roche-en-Ardenne", "Léglise", "Libin",
        "Libramont-Chevigny", "Manhay", "Marche-en-Famenne", "Martelange",
        "Meix-devant-Virton", "Messancy", "Musson", "Nassogne",
        "Neufchâteau", "Paliseul", "Rendeux", "Rouvroy", "Saint-Hubert",
        "Saint-Léger", "Sainte-Ode", "Tellin", "Tenneville", "Tintigny",
        "Vaux-sur-Sûre", "Vielsalm", "Virton", "Wellin",
    ],
    "Waals-Brabant": [
        "Beauvechain", "Braine-l'Alleud", "Braine-le-Château",
        "Chaumont-Gistoux", "Court-Saint-Etienne", "Genappe",
        "Grez-Doiceau", "Incourt", "Ittre", "Jodoigne", "La Hulpe",
        "Lasne", "Mont-Saint-Guibert", "Nivelles", "Nijvel", "Orp-Jauche",
        "Ottignies-Louvain-la-Neuve", "Perwez", "Ramillies", "Rebecq",
        "Rixensart", "Tubize", "Tubeke", "Villers-la-Ville", "Walhain",
        "Waterloo", "Wavre", "Waver",
    ],
}

EXTRA_LABELS = {
    "gender": "Geslacht",
    "age": "Leeftijd",
    "orientation": "Geaardheid",
    "nationality": "Nationaliteit",
    "ethnicity": "Etniciteit",
    "languages": "Talen",
    "height": "Lengte",
    "weight": "Gewicht",
    "hair": "Haarkleur",
    "eyes": "Kleur ogen",
    "intimate_grooming": "Intiem kapsel",
    "bust": "Cupmaat",
    "penis_size": "Formaat penis",
    "tattoos": "Tatoeages",
    "piercings": "Piercings",
    "smoker": "Roker",
    "price_incall": "Tarieven privé",
    "price_outcall": "Tarieven escort",
}

router = APIRouter()

PAGE_SIZE = 48

# Filter dropdowns change slowly but need all profiles → cache them per view.
DROPDOWN_TTL = 600  # seconds
_dropdown_cache: dict[str, tuple[float, dict]] = {}

_TZ = pytz.timezone("Europe/Brussels")


def _visit_total(v) -> float:
    return (v.amount or 0) + (v.hotel_cost or 0) + (v.extra_cost or 0)


def _compute_visit_stats(db) -> dict:
    now = datetime.now(_TZ)
    week_start  = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    year_start  = now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)

    # DB stores naive UTC; convert Brussels period starts to naive UTC for comparison
    week_utc  = week_start.astimezone(pytz.utc).replace(tzinfo=None)
    month_utc = month_start.astimezone(pytz.utc).replace(tzinfo=None)
    year_utc  = year_start.astimezone(pytz.utc).replace(tzinfo=None)

    cost = (
        func.coalesce(Visit.amount, 0)
        + func.coalesce(Visit.hotel_cost, 0)
        + func.coalesce(Visit.extra_cost, 0)
    )
    row = db.query(
        func.count(Visit.id),
        func.sum(cost),
        func.sum(case((Visit.visited_at >= week_utc,  cost), else_=0)),
        func.sum(case((Visit.visited_at >= month_utc, cost), else_=0)),
        func.sum(case((Visit.visited_at >= year_utc,  cost), else_=0)),
    ).first()

    if not row or not row[0]:
        return {}

    total_count, all_time, this_week, this_month, this_year = row

    month_key_expr = func.strftime("%Y-%m", Visit.visited_at)
    month_rows = (
        db.query(
            month_key_expr.label("month_key"),
            func.count(Visit.id).label("count"),
            func.sum(cost).label("total"),
        )
        .group_by(month_key_expr)
        .order_by(month_key_expr.desc())
        .limit(12)
        .all()
    )
    by_month = []
    for month_key, count, mtotal in month_rows:
        if month_key:
            dt = datetime.strptime(month_key, "%Y-%m")
            by_month.append({"label": dt.strftime("%B %Y"), "count": count, "total": mtotal or 0.0})

    return {
        "this_week":  this_week  or 0.0,
        "this_month": this_month or 0.0,
        "this_year":  this_year  or 0.0,
        "all_time":   all_time   or 0.0,
        "by_month":   by_month,
    }


def _build_profile_query(db, q, gender, location, province, nationality, language,
                          ad_category, ad_location, with_phone, with_photo,
                          show_archived=False, archived_only=False,
                          run_id="", run_filter="",
                          contacted_only=False, visited_only=False,
                          favourite_only=False, hide_favourites=False,
                          service="", site="",
                          age_min=None, age_max=None,
                          weight_min=None, weight_max=None,
                          height_min=None, height_max=None):
    # Normalize str → list for multi-select params
    if isinstance(nationality, str): nationality = [nationality] if nationality else []
    if isinstance(language,    str): language    = [language]    if language    else []
    if isinstance(service,     str): service     = [service]     if service     else []
    query = db.query(Profile).filter(Profile.is_active == True)
    if archived_only:
        query = query.filter(Profile.is_archived == True)
    elif not show_archived:
        query = query.filter(Profile.is_archived != True)
    if contacted_only:
        query = query.filter(Profile.is_contacted == True)
    if visited_only:
        query = query.filter(Profile.is_visited == True)
    if favourite_only:
        query = query.filter(Profile.is_favourite == True)
    if hide_favourites:
        query = query.filter(Profile.is_favourite != True)
    if looks_like_phone(q):
        query = query.filter(phone_matches(phone_core(q)))
    elif q:
        like = f"%{q}%"
        query = query.filter(
            Profile.username.ilike(like)
            | Profile.display_name.ilike(like)
            | Profile.location.ilike(like)
            | Profile.phone.ilike(like)
            | Profile.extra_data.ilike(like)
        )
    if site in ("be", "nl"):
        query = query.filter(Profile.source_url.like(f"https://www.redlights.{site}/%"))
    if gender:
        query = query.filter(Profile.extra_data.contains(f'"gender": "{gender}"'))
    if province and province in PROVINCE_CITIES:
        query = query.filter(Profile.location.in_(PROVINCE_CITIES[province]))
    elif location:
        query = query.filter(Profile.location == location)
    if nationality:
        query = query.filter(or_(*[Profile.extra_data.ilike(f'%"nationality": "{n}"%') for n in nationality]))
    if language:
        query = query.filter(or_(*[Profile.extra_data.ilike(f'%"languages":%{lang}%') for lang in language]))
    if service:
        query = query.filter(or_(*[Profile.extra_data.ilike(f'%"{svc}"%') for svc in service]))
    if age_min is not None or age_max is not None:
        age_col = cast(func.json_extract(Profile.extra_data, '$.age'), SAInteger)
        if age_min is not None: query = query.filter(age_col >= age_min)
        if age_max is not None: query = query.filter(age_col <= age_max)
    if weight_min is not None or weight_max is not None:
        wt_col = cast(func.json_extract(Profile.extra_data, '$.weight'), SAInteger)
        if weight_min is not None: query = query.filter(wt_col >= weight_min)
        if weight_max is not None: query = query.filter(wt_col <= weight_max)
    if height_min is not None or height_max is not None:
        ht_col = cast(func.json_extract(Profile.extra_data, '$.height'), SAInteger)
        if height_min is not None: query = query.filter(ht_col >= height_min)
        if height_max is not None: query = query.filter(ht_col <= height_max)
    if ad_category:
        query = query.filter(
            exists().where(
                Advertisement.profile_id == Profile.id,
                Advertisement.category == ad_category,
                Advertisement.is_active == True,
            )
        )
    if ad_location:
        query = query.filter(
            exists().where(
                Advertisement.profile_id == Profile.id,
                Advertisement.location == ad_location,
                Advertisement.is_active == True,
            )
        )
    if with_phone:
        query = query.filter(Profile.phone.isnot(None), Profile.phone != "")
    if with_photo:
        query = query.filter(Profile.photos.any())
    if run_id:
        scrape_run = db.query(ScrapeRun).filter(ScrapeRun.id == run_id).first()
        if scrape_run:
            run_end = scrape_run.finished_at or datetime.utcnow()
            if run_filter == "new":
                query = query.filter(
                    Profile.first_seen >= scrape_run.started_at,
                    Profile.first_seen <= run_end,
                )
            elif run_filter == "updated":
                query = query.filter(
                    Profile.last_changed >= scrape_run.started_at,
                    Profile.last_changed <= run_end,
                    Profile.first_seen < scrape_run.started_at,
                )
    return query


def _fetch_page(query, page: int, limit: int = PAGE_SIZE, with_visits: bool = False) -> list[Profile]:
    """One page of a list, with `cover_url` (first photo only) set on every profile.

    Don't load Profile.photos here: that is ~10 rows per card where one is shown.
    """
    if with_visits:
        query = query.options(selectinload(Profile.visits))
    profiles = (
        query.order_by(Profile.last_scraped.desc())
        .offset((page - 1) * PAGE_SIZE)
        .limit(limit)
        .all()
    )
    covers = {}
    if profiles:
        # SQLite: with a single min(), the bare column comes from that same row
        covers = {
            row[0]: row[1]
            for row in query.session.query(Photo.profile_id, Photo.thumbnail_r2_url, func.min(Photo.position))
            .filter(Photo.profile_id.in_([p.id for p in profiles]))
            .group_by(Photo.profile_id)
        }
    for p in profiles:
        p.cover_url = covers.get(p.id)
    return profiles


def _dropdown_values(db, archived_only=False, contacted_only=False, visited_only=False,
                     favourite_only=False):
    """Return distinct filter dropdown values (cached for DROPDOWN_TTL)."""
    scope = " AND ".join(
        ["is_active = 1"]
        + [col + " = 1" for col, on in (
            ("is_archived", archived_only), ("is_contacted", contacted_only),
            ("is_visited", visited_only), ("is_favourite", favourite_only),
        ) if on]
    )
    cached = _dropdown_cache.get(scope)
    if cached and time.monotonic() - cached[0] < DROPDOWN_TTL:
        return cached[1]

    # Let the database extract the distinct values: fetching extra_data of every
    # profile is >4 MB per page view. Services always come from all active profiles.
    doc = "CASE WHEN json_valid(extra_data) THEN extra_data ELSE '{}' END"
    found: dict[str, set[str]] = {"loc": set(), "nat": set(), "lang": set(), "svc": set(), "adloc": set(), "adcat": set(), "site": set()}
    for kind, value in db.execute(text(f"""
        SELECT DISTINCT 'loc', location FROM profiles WHERE {scope}
        UNION ALL SELECT DISTINCT 'nat', json_extract({doc}, '$.nationality') FROM profiles WHERE {scope}
        UNION ALL SELECT DISTINCT 'lang', json_extract({doc}, '$.languages') FROM profiles WHERE {scope}
        UNION ALL SELECT DISTINCT 'svc', s.value
            FROM profiles, json_each({doc}, '$.services') c, json_each(c.value) s
            WHERE is_active = 1 AND c.type = 'array'
        UNION ALL SELECT DISTINCT 'adloc', location FROM advertisements WHERE is_active = 1
        UNION ALL SELECT DISTINCT 'adcat', category FROM advertisements
        UNION ALL SELECT DISTINCT 'site', CASE WHEN source_url LIKE 'https://www.redlights.nl/%' THEN 'nl' ELSE 'be' END
            FROM profiles WHERE {scope}
    """)):
        if not value:
            continue
        value = str(value)
        if kind == "lang":  # "Nederlands, Frans" or a JSON list
            parts = json.loads(value) if value.startswith("[") else value.split(",")
            found[kind].update(p.strip() for p in parts if p.strip())
        elif kind in ("nat", "svc"):
            if value.strip():
                found[kind].add(value.strip())
        else:
            found[kind].add(value)

    result = {
        "distinct_locations": sorted(found["loc"]),
        "distinct_provinces": [
            prov for prov, cities in PROVINCE_CITIES.items()
            if any(c in found["loc"] for c in cities)
        ],
        "distinct_nationalities": sorted(found["nat"]),
        "distinct_languages": sorted(found["lang"]),
        "distinct_services": sorted(found["svc"]),
        "has_nl": "nl" in found["site"],
        "distinct_ad_locations": sorted(found["adloc"]),
        "distinct_ad_categories": [
            c for c in ("escort", "massage", "prive-ontvangst", "thuisontvangst", "shemale") if c in found["adcat"]
        ],
    }
    _dropdown_cache[scope] = (time.monotonic(), result)
    return result


@router.get("/", response_class=HTMLResponse)
def profile_list(
    request: Request,
    page: int = Query(1, ge=1),
    q: str = Query(""),
    site: str = Query(""),
    gender: str = Query(""),
    location: str = Query(""),
    nationality: List[str] = Query([]),
    language: List[str] = Query([]),
    province: str = Query(""),
    ad_category: str = Query(""),
    ad_location: str = Query(""),
    with_phone: int = Query(0),
    with_photo: int = Query(0),
    show_archived: int = Query(0),
    show_favourites: int = Query(0),
    service: List[str] = Query([]),
    run_id: str = Query(""),
    run_filter: str = Query(""),
    age_min: int = Query(None),
    age_max: int = Query(None),
    weight_min: int = Query(None),
    weight_max: int = Query(None),
    height_min: int = Query(None),
    height_max: int = Query(None),
    db: Session = Depends(get_db),
    user=Depends(require_login),
):
    if isinstance(user, RedirectResponse):
        return user

    dropdowns = _dropdown_values(db)

    run_context = db.query(ScrapeRun).filter(ScrapeRun.id == run_id).first() if run_id else None

    query = _build_profile_query(
        db, q, gender, location, province, nationality, language,
        ad_category, ad_location, with_phone, with_photo,
        show_archived=bool(show_archived),
        hide_favourites=not bool(show_favourites),
        service=service, site=site,
        run_id=run_id, run_filter=run_filter,
        age_min=age_min, age_max=age_max,
        weight_min=weight_min, weight_max=weight_max,
        height_min=height_min, height_max=height_max,
    )
    total = query.count()
    profiles = _fetch_page(query, page)
    total_pages = math.ceil(total / PAGE_SIZE) if total else 1
    filters_active = bool(
        site or gender or location or province or nationality or language or service
        or ad_category or ad_location or with_phone or with_photo or show_archived
        or age_min or age_max or weight_min or weight_max or height_min or height_max
    )

    return templates.TemplateResponse(
        "dashboard.html",
        {
            "request": request,
            "profiles": profiles,
            "page": page,
            "total": total,
            "total_pages": total_pages,
            "page_size": PAGE_SIZE,
            "q": q,
            "site": site,
            "gender": gender,
            "location": location,
            "province": province,
            "nationality": nationality,
            "language": language,
            "ad_category": ad_category,
            "ad_location": ad_location,
            "with_phone": with_phone,
            "with_photo": with_photo,
            "show_archived": show_archived,
            "show_favourites": show_favourites,
            "service": service,
            "age_min": age_min, "age_max": age_max,
            "weight_min": weight_min, "weight_max": weight_max,
            "height_min": height_min, "height_max": height_max,
            "filters_active": filters_active,
            "archive_view": False,
            "contacted_view": False,
            "visited_view": False,
            "favourite_view": False,
            "run_id": run_id,
            "run_filter": run_filter,
            "run_context": run_context,
            **dropdowns,
        },
    )


@router.get("/archived", response_class=HTMLResponse)
def archived_list(
    request: Request,
    page: int = Query(1, ge=1),
    q: str = Query(""),
    site: str = Query(""),
    gender: str = Query(""),
    location: str = Query(""),
    nationality: str = Query(""),
    language: str = Query(""),
    province: str = Query(""),
    with_phone: int = Query(0),
    with_photo: int = Query(0),
    service: str = Query(""),
    db: Session = Depends(get_db),
    user=Depends(require_login),
):
    if isinstance(user, RedirectResponse):
        return user

    dropdowns = _dropdown_values(db, archived_only=True)

    query = _build_profile_query(
        db, q, gender, location, province, nationality, language,
        "", "", with_phone, with_photo, archived_only=True, service=service, site=site,
    )
    total = query.count()
    profiles = _fetch_page(query, page)
    total_pages = math.ceil(total / PAGE_SIZE) if total else 1
    filters_active = bool(
        site or gender or location or province or nationality or language
        or with_phone or with_photo or service
    )

    return templates.TemplateResponse(
        "dashboard.html",
        {
            "request": request,
            "profiles": profiles,
            "page": page,
            "total": total,
            "total_pages": total_pages,
            "page_size": PAGE_SIZE,
            "q": q,
            "site": site,
            "gender": gender,
            "location": location,
            "province": province,
            "nationality": nationality,
            "language": language,
            "ad_category": "",
            "ad_location": "",
            "with_phone": with_phone,
            "with_photo": with_photo,
            "show_archived": 0,
            "service": service,
            "filters_active": filters_active,
            "archive_view": True,
            "contacted_view": False,
            "visited_view": False,
            "favourite_view": False,
            "run_id": "",
            "run_filter": "",
            "run_context": None,
            **dropdowns,
            "distinct_ad_categories": [],
            "distinct_ad_locations": [],
        },
    )


@router.get("/gecontacteerd", response_class=HTMLResponse)
def contacted_list(
    request: Request,
    page: int = Query(1, ge=1),
    q: str = Query(""),
    site: str = Query(""),
    gender: str = Query(""),
    location: str = Query(""),
    nationality: str = Query(""),
    language: str = Query(""),
    province: str = Query(""),
    with_phone: int = Query(0),
    with_photo: int = Query(0),
    service: str = Query(""),
    db: Session = Depends(get_db),
    user=Depends(require_login),
):
    if isinstance(user, RedirectResponse):
        return user

    dropdowns = _dropdown_values(db, contacted_only=True)

    query = _build_profile_query(
        db, q, gender, location, province, nationality, language,
        "", "", with_phone, with_photo, contacted_only=True, service=service, site=site,
    )
    total = query.count()
    profiles = _fetch_page(query, page)
    total_pages = math.ceil(total / PAGE_SIZE) if total else 1
    filters_active = bool(
        site or gender or location or province or nationality or language
        or with_phone or with_photo or service
    )

    return templates.TemplateResponse(
        "dashboard.html",
        {
            "request": request,
            "profiles": profiles,
            "page": page,
            "total": total,
            "total_pages": total_pages,
            "page_size": PAGE_SIZE,
            "q": q,
            "site": site,
            "gender": gender,
            "location": location,
            "province": province,
            "nationality": nationality,
            "language": language,
            "ad_category": "",
            "ad_location": "",
            "with_phone": with_phone,
            "with_photo": with_photo,
            "show_archived": 0,
            "service": service,
            "filters_active": filters_active,
            "archive_view": False,
            "contacted_view": True,
            "visited_view": False,
            "favourite_view": False,
            "run_id": "",
            "run_filter": "",
            "run_context": None,
            **dropdowns,
            "distinct_ad_categories": [],
            "distinct_ad_locations": [],
        },
    )


@router.get("/bezocht", response_class=HTMLResponse)
def visited_list(
    request: Request,
    page: int = Query(1, ge=1),
    q: str = Query(""),
    site: str = Query(""),
    gender: str = Query(""),
    location: str = Query(""),
    nationality: str = Query(""),
    language: str = Query(""),
    province: str = Query(""),
    with_phone: int = Query(0),
    with_photo: int = Query(0),
    service: str = Query(""),
    db: Session = Depends(get_db),
    user=Depends(require_login),
):
    if isinstance(user, RedirectResponse):
        return user

    dropdowns = _dropdown_values(db, visited_only=True)
    visit_stats = _compute_visit_stats(db)

    query = _build_profile_query(
        db, q, gender, location, province, nationality, language,
        "", "", with_phone, with_photo, visited_only=True,
        show_archived=True, service=service, site=site,
    )
    total = query.count()
    profiles = _fetch_page(query, page, with_visits=True)
    total_pages = math.ceil(total / PAGE_SIZE) if total else 1
    filters_active = bool(
        site or gender or location or province or nationality or language
        or with_phone or with_photo or service
    )

    return templates.TemplateResponse(
        "dashboard.html",
        {
            "request": request,
            "profiles": profiles,
            "page": page,
            "total": total,
            "total_pages": total_pages,
            "page_size": PAGE_SIZE,
            "q": q,
            "site": site,
            "gender": gender,
            "location": location,
            "province": province,
            "nationality": nationality,
            "language": language,
            "ad_category": "",
            "ad_location": "",
            "with_phone": with_phone,
            "with_photo": with_photo,
            "show_archived": 0,
            "service": service,
            "filters_active": filters_active,
            "archive_view": False,
            "contacted_view": False,
            "visited_view": True,
            "favourite_view": False,
            "visit_stats": visit_stats,
            "run_id": "",
            "run_filter": "",
            "run_context": None,
            **dropdowns,
            "distinct_ad_categories": [],
            "distinct_ad_locations": [],
        },
    )


@router.get("/favorieten", response_class=HTMLResponse)
def favourite_list(
    request: Request,
    page: int = Query(1, ge=1),
    q: str = Query(""),
    site: str = Query(""),
    gender: str = Query(""),
    location: str = Query(""),
    nationality: str = Query(""),
    language: str = Query(""),
    province: str = Query(""),
    with_phone: int = Query(0),
    with_photo: int = Query(0),
    service: str = Query(""),
    db: Session = Depends(get_db),
    user=Depends(require_login),
):
    if isinstance(user, RedirectResponse):
        return user

    dropdowns = _dropdown_values(db, favourite_only=True)

    query = _build_profile_query(
        db, q, gender, location, province, nationality, language,
        "", "", with_phone, with_photo, favourite_only=True, service=service, site=site,
    )
    total = query.count()
    profiles = _fetch_page(query, page)
    total_pages = math.ceil(total / PAGE_SIZE) if total else 1
    filters_active = bool(
        site or gender or location or province or nationality or language
        or with_phone or with_photo or service
    )

    return templates.TemplateResponse(
        "dashboard.html",
        {
            "request": request,
            "profiles": profiles,
            "page": page,
            "total": total,
            "total_pages": total_pages,
            "page_size": PAGE_SIZE,
            "q": q,
            "site": site,
            "gender": gender,
            "location": location,
            "province": province,
            "nationality": nationality,
            "language": language,
            "ad_category": "",
            "ad_location": "",
            "with_phone": with_phone,
            "with_photo": with_photo,
            "show_archived": 0,
            "service": service,
            "filters_active": filters_active,
            "archive_view": False,
            "contacted_view": False,
            "visited_view": False,
            "favourite_view": True,
            "run_id": "",
            "run_filter": "",
            "run_context": None,
            **dropdowns,
            "distinct_ad_categories": [],
            "distinct_ad_locations": [],
        },
    )


@router.get("/duplicaten", response_class=HTMLResponse)
def duplicates_page(
    request: Request,
    db: Session = Depends(get_db),
    user=Depends(require_login),
):
    if isinstance(user, RedirectResponse):
        return user

    phone_counts = (
        db.query(Profile.phone, func.count(Profile.id).label("cnt"))
        .filter(Profile.phone.isnot(None), Profile.phone != "")
        .group_by(Profile.phone)
        .having(func.count(Profile.id) > 1)
        .order_by(func.count(Profile.id).desc())
        .limit(200)
        .all()
    )
    phones = [phone for phone, _ in phone_counts]
    if phones:
        _phone_profiles = db.query(Profile).filter(Profile.phone.in_(phones)).order_by(Profile.first_seen).all()
        _phone_map: dict = {}
        for p in _phone_profiles:
            _phone_map.setdefault(p.phone, []).append(p)
    else:
        _phone_map = {}
    phone_groups = [{"key": ph, "count": cnt, "profiles": _phone_map.get(ph, [])} for ph, cnt in phone_counts]

    name_counts = (
        db.query(Profile.display_name, Profile.location, func.count(Profile.id).label("cnt"))
        .filter(Profile.display_name.isnot(None), Profile.display_name != "")
        .group_by(Profile.display_name, Profile.location)
        .having(func.count(Profile.id) > 1)
        .order_by(func.count(Profile.id).desc())
        .limit(200)
        .all()
    )
    names = [name for name, _, _ in name_counts]
    if names:
        _name_profiles = db.query(Profile).filter(Profile.display_name.in_(names)).order_by(Profile.first_seen).all()
        _name_map: dict = {}
        for p in _name_profiles:
            _name_map.setdefault((p.display_name, p.location), []).append(p)
    else:
        _name_map = {}
    name_groups = [
        {"key": f"{name} — {loc or '?'}", "count": cnt, "profiles": _name_map.get((name, loc), [])}
        for name, loc, cnt in name_counts
    ]

    return templates.TemplateResponse("duplicates.html", {
        "request": request,
        "phone_groups": phone_groups,
        "name_groups": name_groups,
        "total_dup_phone": sum(g["count"] for g in phone_groups),
        "total_dup_name": sum(g["count"] for g in name_groups),
    })


@router.get("/swipe", response_class=HTMLResponse)
def swipe_page(
    request: Request,
    db: Session = Depends(get_db),
    user=Depends(require_login),
):
    if isinstance(user, RedirectResponse):
        return user
    profiles = (
        db.query(Profile)
        .filter(Profile.is_active == True, Profile.is_archived != True, Profile.is_favourite != True)
        .options(selectinload(Profile.photos))
        .order_by(Profile.last_scraped.desc())
        .limit(30)
        .all()
    )
    data = []
    for p in profiles:
        extra = {}
        if p.extra_data:
            try: extra = json.loads(p.extra_data)
            except Exception: pass
        svcs_raw = extra.get("services", {})
        flat_svcs = []
        svcs_by_cat = {}
        if isinstance(svcs_raw, dict):
            for cat, items in svcs_raw.items():
                if isinstance(items, list):
                    clean = [i.strip() for i in items if i.strip()]
                    if clean:
                        svcs_by_cat[cat] = clean
                        flat_svcs.extend(clean)
        langs = extra.get("languages", "")
        if isinstance(langs, list): langs = ", ".join(langs)
        data.append({
            "id": p.id,
            "name": p.display_name or p.username or "—",
            "location": p.location or "",
            "phone": p.phone or "",
            "photos": [{"url": ph.r2_url, "thumb": ph.thumbnail_r2_url or ph.r2_url} for ph in p.photos],
            "age": extra.get("age", ""),
            "gender": extra.get("gender", ""),
            "nationality": extra.get("nationality", ""),
            "ethnicity": extra.get("ethnicity", ""),
            "height": extra.get("height", ""),
            "weight": extra.get("weight", ""),
            "hair": extra.get("hair", ""),
            "eyes": extra.get("eyes", ""),
            "languages": langs,
            "price_incall": extra.get("price_incall", ""),
            "price_outcall": extra.get("price_outcall", ""),
            "price": p.price or "",
            "services": flat_svcs[:30],
            "services_by_cat": svcs_by_cat,
            "bio": (p.bio or "").strip()[:600],
        })
    return templates.TemplateResponse("swipe.html", {
        "request": request,
        "profile_data_json": json.dumps(data, ensure_ascii=False),
    })


@router.get("/profiles/more", response_class=JSONResponse)
def profiles_more(
    request: Request,
    page: int = Query(1, ge=1),
    pages: int = Query(1, ge=1, le=40),
    q: str = Query(""),
    site: str = Query(""),
    gender: str = Query(""),
    location: str = Query(""),
    nationality: List[str] = Query([]),
    language: List[str] = Query([]),
    province: str = Query(""),
    ad_category: str = Query(""),
    ad_location: str = Query(""),
    with_phone: int = Query(0),
    with_photo: int = Query(0),
    show_archived: int = Query(0),
    archived_only: int = Query(0),
    contacted_only: int = Query(0),
    visited_only: int = Query(0),
    favourite_only: int = Query(0),
    show_favourites: int = Query(0),
    service: List[str] = Query([]),
    run_id: str = Query(""),
    run_filter: str = Query(""),
    age_min: int = Query(None),
    age_max: int = Query(None),
    weight_min: int = Query(None),
    weight_max: int = Query(None),
    height_min: int = Query(None),
    height_max: int = Query(None),
    ids_only: int = Query(0),
    db: Session = Depends(get_db),
    user=Depends(require_login),
):
    if isinstance(user, RedirectResponse):
        return JSONResponse({"error": "unauthorized"}, status_code=401)

    query = _build_profile_query(
        db, q, gender, location, province, nationality, language,
        ad_category, ad_location, with_phone, with_photo,
        show_archived=bool(show_archived), archived_only=bool(archived_only),
        contacted_only=bool(contacted_only), visited_only=bool(visited_only),
        favourite_only=bool(favourite_only),
        hide_favourites=not bool(show_favourites) and not bool(archived_only) and not bool(contacted_only) and not bool(visited_only) and not bool(favourite_only),
        service=service, site=site,
        run_id=run_id, run_filter=run_filter,
        age_min=age_min, age_max=age_max,
        weight_min=weight_min, weight_max=weight_max,
        height_min=height_min, height_max=height_max,
    )
    if ids_only:   # "select all" in the archive: every match, not only the loaded cards
        ids = [r[0] for r in query.filter(Profile.is_archived == True).with_entities(Profile.id)]
        return JSONResponse({"ids": ids})

    # `pages` > 1 lets the client restore several infinite-scroll pages at once.
    # One extra row tells us whether there is more, without a separate count query.
    limit = PAGE_SIZE * pages
    profiles = _fetch_page(query, page, limit + 1, with_visits=bool(visited_only))
    has_more = len(profiles) > limit
    profiles = profiles[:limit]

    grid_html = templates.env.get_template("_grid_cards.html").render(profiles=profiles, visited_view=bool(visited_only))
    list_html = templates.env.get_template("_list_rows.html").render(profiles=profiles, visited_view=bool(visited_only))

    return JSONResponse({"grid_html": grid_html, "list_html": list_html, "has_more": has_more})


@router.get("/profile/{profile_id}", response_class=HTMLResponse)
def profile_detail(
    profile_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user=Depends(require_login),
):
    if isinstance(user, RedirectResponse):
        return user

    profile = db.query(Profile).filter(Profile.id == profile_id).first()
    if not profile:
        return HTMLResponse("Profiel niet gevonden", status_code=404)

    raw_extra = {}
    if profile.extra_data:
        try:
            raw_extra = json.loads(profile.extra_data)
        except Exception:
            pass

    services = raw_extra.pop("services", {})
    if not isinstance(services, dict):
        services = {}

    whatsapp = raw_extra.pop("whatsapp", "")
    raw_extra.pop("ad_url", "")
    wa_url, wa_lang = "", wa_language(raw_extra)
    if whatsapp or profile.phone:
        column = ScraperSettings.whatsapp_template if wa_lang == "nl" else ScraperSettings.whatsapp_template_en
        wa_template = db.query(column).filter(ScraperSettings.id == "settings").scalar()
        wa_url = wa_link(whatsapp or profile.phone, wa_template, profile.display_name, wa_lang)

    extra = {EXTRA_LABELS[k]: v for k, v in raw_extra.items() if k in EXTRA_LABELS and v}

    related = []
    if profile.phone:
        related = (
            db.query(Profile)
            .filter(
                Profile.phone == profile.phone,
                Profile.id != profile.id,
                Profile.is_active == True,
            )
            .limit(12)
            .all()
        )

    return templates.TemplateResponse(
        "profile_detail.html",
        {
            "request": request,
            "profile": profile,
            "extra": extra,
            "services": services,
            "whatsapp": whatsapp,
            "wa_url": wa_url,
            "wa_lang": wa_lang,
            "related": related,
            "notes": db.query(ProfileNote).filter_by(profile_id=profile_id)
                       .order_by(ProfileNote.noted_at.desc(), ProfileNote.created_at.desc()).all(),
            "chat": db.query(WhatsappChat.message_count, WhatsappChat.last_at).filter_by(profile_id=profile_id).first(),
        },
    )


@router.post("/profile/{profile_id}/archive")
def toggle_archive(
    profile_id: str,
    db: Session = Depends(get_db),
    user=Depends(require_login),
):
    if isinstance(user, RedirectResponse):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    profile = db.query(Profile).filter(Profile.id == profile_id).first()
    if not profile:
        return JSONResponse({"error": "not found"}, status_code=404)
    profile.is_archived = not bool(profile.is_archived)
    db.commit()
    return JSONResponse({"is_archived": profile.is_archived})


def _with_own_data(db: Session, ids: list[str]) -> set[str]:
    """Profiles the user wrote something about (visit, note, chat): never deleted."""
    columns = [m.profile_id for m in (Visit, ProfileNote, WhatsappChat)]
    parts = [db.query(c).filter(c.in_(ids)) for c in columns]
    return {r[0] for r in parts[0].union(*parts[1:])}


@router.post("/profile/{profile_id}/delete")
def delete_profile(
    profile_id: str,
    db: Session = Depends(get_db),
    user=Depends(require_login),
):
    if isinstance(user, RedirectResponse):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    profile = db.query(Profile).filter(Profile.id == profile_id).first()
    if not profile:
        return JSONResponse({"error": "not found"}, status_code=404)
    if _with_own_data(db, [profile_id]):
        return JSONResponse(
            {"error": "Profiel heeft bezoeken, notities of een gesprek en kan niet verwijderd worden."},
            status_code=409,
        )
    db.delete(profile)
    db.commit()
    return JSONResponse({"deleted": True})


@router.post("/profile/{profile_id}/contact")
def set_contact_status(
    profile_id: str,
    body: dict = Body(...),
    db: Session = Depends(get_db),
    user=Depends(require_login),
):
    if isinstance(user, RedirectResponse):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    profile = db.query(Profile).filter(Profile.id == profile_id).first()
    if not profile:
        return JSONResponse({"error": "not found"}, status_code=404)
    set_val = bool(body.get("set", False))
    profile.is_contacted = set_val
    if set_val:
        date_str = body.get("date", "")
        try:
            profile.contacted_at = datetime.strptime(date_str, "%Y-%m-%d") if date_str else datetime.utcnow()
        except ValueError:
            profile.contacted_at = datetime.utcnow()
        note = str(body.get("note") or "").strip()
        if note:
            db.add(ProfileNote(profile_id=profile_id, noted_at=profile.contacted_at, text=note))
    else:
        profile.contacted_at = None
    db.commit()
    return JSONResponse({"ok": True})


@router.post("/profile/{profile_id}/visit")
def add_visit(
    profile_id: str,
    body: dict = Body(...),
    db: Session = Depends(get_db),
    user=Depends(require_login),
):
    if isinstance(user, RedirectResponse):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    profile = db.query(Profile).filter(Profile.id == profile_id).first()
    if not profile:
        return JSONResponse({"error": "not found"}, status_code=404)
    set_val = body.get("set", True)

    if not set_val:
        db.query(Visit).filter(Visit.profile_id == profile_id).delete()
        profile.is_visited = False
        profile.visited_at = None
        profile.visited_note = None
    else:
        date_str = body.get("date", "")
        try:
            dt = datetime.strptime(date_str, "%Y-%m-%d") if date_str else datetime.utcnow()
        except ValueError:
            dt = datetime.utcnow()
        def _parse_cost(val):
            try:
                v = float(val)
                return v if v > 0 else None
            except (TypeError, ValueError):
                return None

        amount     = _parse_cost(body.get("amount"))
        hotel_cost = _parse_cost(body.get("hotel_cost"))
        extra_cost = _parse_cost(body.get("extra_cost"))
        visit = Visit(profile_id=profile_id, visited_at=dt,
                      amount=amount, hotel_cost=hotel_cost, extra_cost=extra_cost,
                      note=body.get("note") or None)
        db.add(visit)
        profile.is_visited = True
        profile.visited_at = dt

    db.commit()
    return JSONResponse({"ok": True})


@router.delete("/profile/{profile_id}/visit/{visit_id}")
def delete_visit(
    profile_id: str,
    visit_id: int,
    db: Session = Depends(get_db),
    user=Depends(require_login),
):
    if isinstance(user, RedirectResponse):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    visit = db.query(Visit).filter(Visit.id == visit_id, Visit.profile_id == profile_id).first()
    if not visit:
        return JSONResponse({"error": "not found"}, status_code=404)
    db.delete(visit)
    db.flush()
    remaining = db.query(Visit).filter(Visit.profile_id == profile_id).count()
    profile = db.query(Profile).filter(Profile.id == profile_id).first()
    if profile:
        profile.is_visited = remaining > 0
    db.commit()
    return JSONResponse({"ok": True})


@router.post("/profile/{profile_id}/favourite")
def toggle_favourite(
    profile_id: str,
    body: dict = Body(...),
    db: Session = Depends(get_db),
    user=Depends(require_login),
):
    if isinstance(user, RedirectResponse):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    profile = db.query(Profile).filter(Profile.id == profile_id).first()
    if not profile:
        return JSONResponse({"error": "not found"}, status_code=404)
    profile.is_favourite = bool(body.get("set", False))
    db.commit()
    return JSONResponse({"ok": True})


BULK_MAX = 200   # ids per request; the page sends larger selections in batches


def _bulk_ids(body: dict) -> list[str]:
    ids = body.get("ids") or []
    return [str(i) for i in ids[:BULK_MAX]] if isinstance(ids, list) else []


@router.post("/profiles/bulk-delete")
def bulk_delete_profiles(
    body: dict = Body(...),
    db: Session = Depends(get_db),
    user=Depends(require_login),
):
    """Delete archived profiles. Profiles with visits, notes or a chat are kept, as in delete_profile()."""
    if isinstance(user, RedirectResponse):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    ids = _bulk_ids(body)
    if not ids:
        return JSONResponse({"deleted": 0, "kept": 0})
    found = {r[0] for r in db.query(Profile.id).filter(Profile.id.in_(ids), Profile.is_archived == True)}
    own = _with_own_data(db, ids)
    doomed = list(found - own)
    if doomed:
        # One statement per table: db.delete() would cost several roundtrips per profile
        for model in (Photo, Advertisement):
            db.query(model).filter(model.profile_id.in_(doomed)).delete(synchronize_session=False)
        db.query(Profile).filter(Profile.id.in_(doomed)).delete(synchronize_session=False)
        db.commit()
    return JSONResponse({"deleted": len(doomed), "kept": len(found & own)})


@router.post("/profiles/bulk-restore")
def bulk_restore_profiles(
    body: dict = Body(...),
    db: Session = Depends(get_db),
    user=Depends(require_login),
):
    if isinstance(user, RedirectResponse):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    ids = _bulk_ids(body)
    if not ids:
        return JSONResponse({"restored": 0})
    count = db.query(Profile).filter(Profile.id.in_(ids), Profile.is_archived == True).update(
        {"is_archived": False}, synchronize_session=False)
    db.commit()
    return JSONResponse({"restored": count})
