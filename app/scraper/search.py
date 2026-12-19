"""Targeted ad search on redlights.be via the site's own (server-side) filters.

Uses the city pages: /regio/{province}/{city}.html?c[]=incall&nationality[]=21&d=20&page=2
Results are server-rendered, so plain HTTP is enough (no Playwright).

Do NOT use /zoeken/?q=...: that redirects to the unfiltered homepage, whatever the query.
"""
import html as _html
import json
import logging
import re
from pathlib import Path

import httpx

from app.geo import city_regio_url

logger = logging.getLogger(__name__)

# Distances the site accepts (km). 0 = only the city itself.
RADIUS_OPTIONS = [0, 5, 10, 20, 30, 40, 50, 75, 100]

# Our category slug → value of the site's c[] parameter
CATEGORY_PARAMS = {"prive-ontvangst": "incall", "escort": "escort", "massage": "massage"}

# Option ids copied from the site's filter form: {param: [[value, label], ...]}
OPTIONS: dict[str, list[list[str]]] = json.loads(
    (Path(__file__).parent / "search_options.json").read_text(encoding="utf-8")
)

# Multi-select filters, in UI order. Several services = AND, the others = OR.
FILTER_LABELS = {
    "gender": "Geslacht",
    "nationality": "Nationaliteit",
    "lngs": "Talen",
    "possibilities": "Diensten (alle vereist)",
    "weight": "Gewicht",
    "cup": "Cupmaat",
    "skincolor": "Etniciteit",
}

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "nl-BE,nl;q=0.9",
    "Cookie": "agecheck=1",
}

_ARTICLE_RE = re.compile(r'<article[^>]*class="[^"]*article-item.*?</article>', re.S)
_AD_LINK_RE = re.compile(r'<h2[^>]*>\s*<a[^>]*href="([^"]+\.html)"[^>]*>(.*?)</a>', re.S)
_SELECTED_CITY_RE = re.compile(r'<input[^>]*name="l\[\]"[^>]*value="c\d+"')


class SearchError(Exception):
    """The site did not return a usable (filtered) result page."""


def clean_filters(raw: dict | None) -> dict:
    """Keep only known filters/values, so nothing unexpected ends up in the DB or URL."""
    raw = raw or {}
    out: dict = {}
    for key in FILTER_LABELS:
        allowed = {value for value, _ in OPTIONS[key]}
        values = raw.get(key) or []
        if isinstance(values, (str, int)):
            values = [values]
        values = [str(v) for v in values if str(v) in allowed]
        if values:
            out[key] = values
    q = str(raw.get("q") or "").strip()[:100]
    if q:
        out["q"] = q
    if raw.get("price_till"):
        out["price_till"] = int(raw["price_till"])
    if raw.get("verified"):
        out["verified"] = True
    return out


def describe_filters(filters: dict) -> list[str]:
    """Readable labels, e.g. ['België, Frankrijk', 'max €150']."""
    parts = []
    for key in FILTER_LABELS:
        if filters.get(key):
            labels = dict(OPTIONS[key])
            sep = " + " if key == "possibilities" else ", "
            parts.append(sep.join(labels.get(v, v) for v in filters[key]))
    if filters.get("q"):
        parts.append(f"“{filters['q']}”")
    if filters.get("price_till"):
        parts.append(f"max €{filters['price_till']}")
    if filters.get("verified"):
        parts.append("geverifieerd")
    return parts


def build_params(config: dict) -> list[tuple[str, str]]:
    filters = config.get("filters") or {}
    # No category chosen = our three; otherwise jobs and virtual ads come along.
    categories = config.get("categories") or list(CATEGORY_PARAMS)
    params = [("c[]", CATEGORY_PARAMS[c]) for c in categories if c in CATEGORY_PARAMS]
    if config.get("radius_km"):
        params.append(("d", str(config["radius_km"])))
    if config.get("age_min"):
        params.append(("age_from", str(config["age_min"])))
    if config.get("age_max"):
        params.append(("age_till", str(config["age_max"])))
    for key in FILTER_LABELS:
        params += [(f"{key}[]", v) for v in filters.get(key, [])]
    if filters.get("q"):
        params.append(("q", filters["q"]))
    if filters.get("price_till"):
        params.append(("price_till", str(filters["price_till"])))
    if filters.get("verified"):
        params.append(("v", "1"))
    return params


def _parse_ads(page_html: str) -> list[dict]:
    ads = []
    for article in _ARTICLE_RE.findall(page_html):
        m = _AD_LINK_RE.search(article)
        if m:
            title = _html.unescape(re.sub(r"<[^>]+>", "", m.group(2)))
            ads.append({"url": _html.unescape(m.group(1)), "title": " ".join(title.split())})
    return ads


def search_ads(config: dict, max_pages: int = 5, should_stop=lambda: False) -> tuple[list[dict], bool]:
    """
    Run a filtered search. Returns (ads, has_more), ads = [{url, title}] without duplicates.

    Raises SearchError when the site ignores the city: an unknown city returns a normal
    page with ads from the whole country, which must never be taken for a result.
    """
    url = city_regio_url(config["city"])
    if url is None:
        raise SearchError(f"Onbekende stad: {config['city']}")
    params = build_params(config)
    found: dict[str, dict] = {}
    has_more = False

    with httpx.Client(timeout=30, follow_redirects=True, headers=_HEADERS) as client:
        for page_num in range(1, max(1, max_pages) + 1):
            if should_stop():
                break
            page_params = params + ([("page", str(page_num))] if page_num > 1 else [])
            try:
                resp = client.get(url, params=page_params)
                resp.raise_for_status()
            except httpx.HTTPError as e:
                raise SearchError(f"Site niet bereikbaar (pagina {page_num}): {e}") from e
            if not resp.url.path.startswith("/regio/") or not _SELECTED_CITY_RE.search(resp.text):
                raise SearchError(f"De site herkent de stad '{config['city']}' niet (meer)")

            before = len(found)
            for ad in _parse_ads(resp.text):
                found.setdefault(ad["url"], ad)
            has_more = re.search(rf"page={page_num + 1}\b", resp.text) is not None
            logger.info("Zoekpagina %d: %d nieuwe advertenties", page_num, len(found) - before)
            if not has_more or len(found) == before:
                has_more = False
                break

    return list(found.values()), has_more
