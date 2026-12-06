"""Scraper for four sister agency sites (one company, one backend).

All four are plain server-rendered ASP pages, so no browser is needed: httpx +
a small line-based parser. Markup differs per site (tables vs. lists vs. <p>),
but the visible text follows the same pattern everywhere:

    <h1>Name</h1> / "Het profiel van Name"
    "Over mij..." / "Wie ik ben..."      → description
    "Leeftijd: 31" or "Leeftijd:" + "31" → details
    "... in de regio..."                 → regions
    [icon] Service                       → services (green/OK = ja, red/cancel = nee, blue/help = afhankelijk)

Photos are served from /fileprofielafbeelding.asp?PropID=<n> (JPEGs sent as text/html).
"""
from __future__ import annotations

import html as _html
import logging
import re
from dataclasses import dataclass, field
from urllib.parse import urljoin

import httpx

logger = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# slug → (label = domain, listing page, short label for tight spots). Profile links are
# read from the listing page. The label is the bare domain so it's always clear which
# agency site a profile comes from.
SITES: dict[str, tuple[str, str, str]] = {
    "escortlust":     ("escortlust.com",       "https://www.escortlust.com/home.asp",   "lust"),
    "escortsensueel": ("escortsensueel.com",   "https://www.escortsensueel.com/dames.asp", "sensueel"),
    "escortbellen":   ("escortbellen.com",     "https://www.escortbellen.com/",         "bellen"),
    "dreamteam":      ("escort-dreamteam.com", "https://escort-dreamteam.com/dames/",   "dreamteam"),
}

# Navigation / info pages on these sites that are not profiles.
_NON_PROFILE = re.compile(
    r"/(home|informatief|kamers|solliciteren|sollicitatie|contact|privacybeleid|cookiebeleid|"
    r"disclaimer|dames|tipseninfo|lovehotels|jobs|reserveren|reservatie|weetjes|rdvkamers|sitemap|escorts)(\.asp)?/?$"
    r"|/(kamers|rdvkamers|lovehotels)[-/]|/jobs?-|-bericht/?$",
    re.I,
)
_ASSET = re.compile(r"/(css|images|img|js|fonts?)/|\.(css|ico|png|jpe?g|gif|svg|js|pdf)$", re.I)

DETAIL_LABELS = [
    "Leeftijd", "Haarkleur", "Haarlengte", "Kleur ogen", "Lengte", "Gewicht", "Taille",
    "Confectiemaat", "Figuur", "Cup", "Seksualiteit", "Intieme zone", "Intiem kapsel",
    "Tatoeages", "Piercings", "Nationaliteit", "Talenkennis", "Talen",
]
_LABEL_ALIASES = {"Intiem kapsel": "Intieme zone", "Talen": "Talenkennis"}

# Icon → service status. Goldenrod stars (#daa520) on dreamteam are decoration on the details.
_ICON_STATUS = {
    "ok": "ja", "green": "ja", "#68eb45": "ja",
    "cancel": "nee", "red": "nee",
    "help": "afhankelijk", "blue": "afhankelijk",   # dreamteam legend: "Afhankelijk van omstandigheden"
}


@dataclass
class AgencyProfileData:
    site: str
    source_url: str
    name: str = ""
    description: str = ""
    details: dict = field(default_factory=dict)
    services: dict = field(default_factory=dict)
    regions: list[str] = field(default_factory=list)
    photo_urls: list[str] = field(default_factory=list)

    @property
    def person_key(self) -> str | None:
        """Same person on two sites ⇒ same height, weight and cup (verified on all 40 pages).
        Age is left out on purpose: it changes on birthdays and may be updated on one site only."""
        parts = [self.details.get(k, "") for k in ("Lengte", "Gewicht", "Cup")]
        parts = [re.sub(r"\s+", "", p).upper() for p in parts]
        return "-".join(parts) if all(parts) else None


def _decode(resp: httpx.Response) -> str:
    try:
        return resp.content.decode("utf-8")
    except UnicodeDecodeError:
        return resp.content.decode("cp1252", "replace")   # escortsensueel is Windows-1252


async def _get(client: httpx.AsyncClient, url: str) -> tuple[str, str]:
    resp = await client.get(url)
    resp.raise_for_status()
    return _decode(resp), str(resp.url)


def new_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=30, follow_redirects=True, headers={"User-Agent": USER_AGENT})


async def list_profile_urls(client: httpx.AsyncClient, site: str) -> list[str]:
    listing = SITES[site][1]
    page, final_url = await _get(client, listing)
    origin = re.match(r"https?://[^/]+", final_url).group(0)
    urls: list[str] = []
    for href in re.findall(r'href="([^"#]+)', page):
        u = urljoin(final_url, href.strip())
        if not u.startswith(origin) or u.rstrip("/") == origin:
            continue
        if _NON_PROFILE.search(u) or _ASSET.search(u):
            continue
        if u.endswith(".asp") or "/escorts/" in u:
            # escortbellen redirects /escorts/x → /escorts/x/: store the canonical form
            if "/escorts/" in u and not u.endswith("/"):
                u += "/"
            if u not in urls:
                urls.append(u)
    return urls


def url_key(u: str) -> str:
    """Compare URLs across listing/sitemap: host without www, no trailing slash, lowercase."""
    u = u.split("#")[0].strip().lower()
    return re.sub(r"^https?://(www\.)?", "", u).rstrip("/")


async def find_hidden_profiles(client: httpx.AsyncClient, site: str, listed: list[str]) -> list["AgencyProfileData"]:
    """Profile pages that exist but aren't linked from the overview, found via sitemap.xml.

    The sites keep pages of ladies who aren't currently on the overview (on a break,
    or listed on a sister site only). Only pages that parse as a profile (have a
    height) are returned; info pages are skipped.
    """
    _, listing_url = await _get(client, SITES[site][1])
    origin = re.match(r"https?://[^/]+", listing_url).group(0)
    try:
        xml, _ = await _get(client, origin + "/sitemap.xml")
    except Exception as e:
        logger.info("Bureau %s: geen sitemap (%s)", site, e)
        return []
    known = {url_key(u) for u in listed}
    found: list[AgencyProfileData] = []
    seen: set[str] = set()
    for loc in re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", xml):
        path = re.sub(r"^https?://[^/]+", "", loc)
        path = re.sub(r"^/escorts/escorts/", "/escorts/", path)   # escortbellen sitemap has a doubled segment
        url = origin + path
        if "/escorts/" in url and not url.endswith("/"):
            url += "/"
        k = url_key(url)
        if k in known or k in seen or _NON_PROFILE.search(url) or _ASSET.search(url):
            continue
        if not (url.endswith(".asp") or "/escorts/" in url):
            continue
        seen.add(k)
        try:
            resp = await client.get(url)
            if resp.status_code != 200:
                continue
            data = parse_profile(site, url, _decode(resp))
        except Exception as e:
            logger.info("Bureau %s: sitemap-pagina %s overgeslagen (%s)", site, url, e)
            continue
        if data.details.get("Lengte") and data.name:
            found.append(data)
    return found


def _to_lines(page: str) -> list[str]:
    s = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", "", page)
    s = re.sub(r'(?i)<img[^>]*src="[^"]*?(OK|cancel|help)-icon\.png"[^>]*>', r"\n[icon:\1]", s)
    s = re.sub(r'(?i)<i class="fa fa-(?:heart|star)" style="color:\s*([^";]+)[^"]*"[^>]*>\s*</i>', r"\n[icon:\1]", s)
    s = re.sub(r"(?i)<h1[^>]*>", "\n[h1]", s)
    s = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|li|h\d|table|ul)>", "\n", s)
    s = _html.unescape(re.sub(r"<[^>]+>", " ", s))
    lines = [re.sub(r"\s+", " ", l).strip() for l in s.split("\n")]
    return [l for l in lines if l]


def _is_heading(line: str) -> bool:
    return line.endswith("...") or line.endswith("…")


def parse_profile(site: str, url: str, page: str) -> AgencyProfileData:
    data = AgencyProfileData(site=site, source_url=url)
    lines = _to_lines(page)

    # Name: first <h1>
    for l in lines:
        if l.startswith("[h1]"):
            data.name = re.sub(r"^\[h1\]\s*(Het profiel van\s*)?", "", l).strip()
            break

    # Description: prose under the first "Over mij / Wie ik ben / Mijn persoonlijkheid" heading
    for i, l in enumerate(lines):
        if _is_heading(l) and re.match(r"(Over mij|Wie ik ben|Mijn persoonlijkheid)", l, re.I):
            block = []
            for nxt in lines[i + 1:]:
                if _is_heading(nxt) or nxt.startswith("[") or re.match(r"(%s)\s*:" % "|".join(DETAIL_LABELS), nxt):
                    break
                block.append(nxt)
            data.description = "\n".join(block).strip()
            break

    # Details: "Label: value" on one line, or "Label:" followed by the value line
    label_re = re.compile(r"^(%s)\s*:\s*(.*)$" % "|".join(map(re.escape, DETAIL_LABELS)))
    for i, l in enumerate(lines):
        m = label_re.match(l)
        if not m:
            continue
        key = _LABEL_ALIASES.get(m.group(1), m.group(1))
        val = m.group(2).strip()
        if not val and i + 1 < len(lines) and not label_re.match(lines[i + 1]) and not lines[i + 1].startswith("["):
            val = lines[i + 1]
        if val and key not in data.details:
            data.details[key] = val

    # Regions: lines under "... in de regio..." until the next heading
    for i, l in enumerate(lines):
        if _is_heading(l) and "regio" in l.lower():
            for nxt in lines[i + 1:]:
                if _is_heading(nxt) or nxt.startswith("[") or len(nxt) > 40:
                    break
                data.regions.append(nxt)
            break

    # Services: [icon:x] followed by the service name (same line or next line)
    for i, l in enumerate(lines):
        m = re.match(r"^\[icon:([^\]]+)\]\s*(.*)$", l)
        if not m:
            continue
        status = _ICON_STATUS.get(m.group(1).strip().lower())
        if status is None:
            continue
        name = m.group(2).strip()
        if not name and i + 1 < len(lines) and not lines[i + 1].startswith("["):
            name = lines[i + 1]
        if name and ":" not in name and not name.startswith("=") and len(name) <= 60:   # "= Afhankelijk …" is the legend
            data.services.setdefault(name, status)

    # Photos: every PropID referenced on the page, in order
    origin = re.match(r"https?://[^/]+", url).group(0)
    for pid in dict.fromkeys(re.findall(r"fileprofielafbeelding\.asp\?PropID=(\d+)", page)):
        data.photo_urls.append(f"{origin}/fileprofielafbeelding.asp?PropID={pid}")

    return data


async def scrape_agency_profile(client: httpx.AsyncClient, site: str, url: str) -> AgencyProfileData:
    page, final_url = await _get(client, url)
    return parse_profile(site, url, page)
