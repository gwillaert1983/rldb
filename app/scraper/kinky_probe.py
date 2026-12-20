"""Probe: does Cloudflare let the standard Playwright scraper through on kinky.nl?

Uses the unchanged `managed_browser()` — no stealth plugins, CAPTCHA solvers or
proxies. It only waits for an automatic Cloudflare JS check to finish by itself.
Visits one region page and the first ad on it, saves nothing (no DB, no files).

Run in the app: button on /settings/beheer (POST /kinky/probe).
CLI:            python -m app.scraper.kinky_probe
"""
import asyncio
import json
import time

from playwright.async_api import Page

from app.scraper.browser import managed_browser

BASE = "https://www.kinky.nl"
LISTING_PATH = "/provincie-antwerpen"
CHALLENGE_WAIT_S = 25
AD_SECTIONS = ("about-me", "essentials", "pricing", "sex-options", "availability", "reviews")


async def _is_challenge(page: Page) -> bool:
    title = (await page.title()).lower()
    if "just a moment" in title or "even geduld" in title or "attention required" in title:
        return True
    return await page.locator("#challenge-form, #cf-challenge-running, iframe[src*='challenges.cloudflare.com']").count() > 0


async def _visit(page: Page, url: str) -> dict:
    t0 = time.monotonic()
    result: dict = {"url": url}
    try:
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=45000)
    except Exception as e:  # network error, timeout
        result.update(ok=False, error=f"{type(e).__name__}: {e}")
        return result

    headers = resp.headers if resp else {}
    result.update(
        http_status=resp.status if resp else None,
        cf_mitigated=headers.get("cf-mitigated"),
        cf_ray=headers.get("cf-ray"),  # suffix = Cloudflare datacenter (bv. -AMS, -BRU)
    )

    waited = 0
    while await _is_challenge(page) and waited < CHALLENGE_WAIT_S:
        await asyncio.sleep(1)
        waited += 1
    blocked = await _is_challenge(page)
    result.update(challenge_wait_s=waited, blocked=blocked, title=await page.title(), final_url=page.url)
    result["seconds"] = round(time.monotonic() - t0, 1)
    result["ok"] = not blocked
    return result


async def probe() -> dict:
    out: dict = {"started": time.strftime("%Y-%m-%d %H:%M:%S")}
    async with managed_browser() as context:
        # Age gate: the site sets this cookie after "Ik ben 18 jaar of ouder".
        await context.add_cookies([{"name": "_lst18", "value": "1", "domain": ".kinky.nl", "path": "/"}])
        page = await context.new_page()

        listing = await _visit(page, BASE + LISTING_PATH)
        out["listing"] = listing
        if not listing.get("ok"):
            out["conclusion"] = "GEBLOKKEERD op de overzichtspagina"
            return out

        listing["h1"] = (await page.locator("h1").first.inner_text()).strip() if await page.locator("h1").count() else None
        listing["articles"] = await page.locator("article").count()
        ad_href = await page.locator("article a[href^='/advertenties/']").first.get_attribute("href") \
            if await page.locator("article a[href^='/advertenties/']").count() else None
        listing["first_ad"] = ad_href
        if not ad_href:
            out["conclusion"] = "Overzicht geladen maar geen advertenties gevonden (structuur gewijzigd?)"
            return out

        ad = await _visit(page, BASE + ad_href.split("?")[0])
        out["ad"] = ad
        if ad.get("ok"):
            ad["name"] = (await page.locator("main h2").first.inner_text()).strip() if await page.locator("main h2").count() else None
            ad["sections"] = [s for s in AD_SECTIONS if await page.locator(f"section#{s}").count()]
            ad["photos"] = await page.locator("#overview img[data-hero-slide][data-kind=photo]").count()
            ad["has_phone"] = await page.locator("a[data-contact-link][href^='tel:']").count() > 0

    ok = out["listing"].get("ok") and out.get("ad", {}).get("ok")
    out["conclusion"] = "DOORGELATEN: overzicht en advertentie geladen" if ok else "GEBLOKKEERD op de advertentiepagina"
    return out


if __name__ == "__main__":
    print(json.dumps(asyncio.run(probe()), indent=2, ensure_ascii=False))
