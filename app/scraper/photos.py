import hashlib
import logging
import re
from io import BytesIO
from pathlib import Path

import httpx
from PIL import Image

from app.storage import upload_bytes

logger = logging.getLogger(__name__)

THUMB_SIZE = (400, 400)

MIME_TO_EXT = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/avif": ".avif",
}

# Site photo URLs look like https://cdn.redlights.be/photos/<w>/<h>/<mode>/<id>/<name>.jpg;
# the site serves any size, so use its own 512x800 rendition as our thumbnail.
_SIZED_URL = re.compile(r"(/photos/)\d+/\d+/[a-z]+/")


_PHOTO_ID = re.compile(r"/photos/\d+/\d+/[a-z]+/(\d+/[^/?#]+)\.[a-z0-9]+(?:[?#]|$)", re.I)


def photo_key(url: str) -> str:
    """Identity of a photo: '<id>/<name>', regardless of host, size and extension.

    The site switches hosts and formats (a.rl.be/….avif → cdn.redlights.be/….jpg);
    comparing full URLs would download every known photo again. Other URLs
    (agency sites) are their own key.
    """
    m = _PHOTO_ID.search(url)
    return m.group(1) if m else url


def _site_thumb_url(url: str) -> str | None:
    if not _SIZED_URL.search(url):
        return None
    return _SIZED_URL.sub(r"\g<1>512/800/rnl/", url, count=1)


def _sniff_image_type(data: bytes) -> str | None:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[4:8] == b"ftyp" and data[8:12] in (b"avif", b"avis"):
        return "image/avif"
    return None


async def download_and_upload_photo(url: str, profile_id: str, position: int) -> dict:
    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
        resp = await client.get(url)
        resp.raise_for_status()

    content_type = resp.headers.get("content-type", "image/jpeg").split(";")[0].strip()
    if not content_type.startswith("image/"):
        # e.g. the agency sites serve JPEGs as text/html from fileprofielafbeelding.asp
        sniffed = _sniff_image_type(resp.content)
        if sniffed is None:
            raise ValueError(f"Geen afbeelding ({content_type}, {len(resp.content)} bytes)")
        content_type = sniffed
    ext = _guess_ext(content_type, url)
    sha = hashlib.sha256(url.encode()).hexdigest()[:20]

    key = f"photos/{profile_id}/{sha}{ext}"
    thumb_key = f"photos/{profile_id}/thumbs/{sha}{ext}"

    r2_url = upload_bytes(resp.content, key, content_type)

    try:
        img = Image.open(BytesIO(resp.content))
        w, h = img.size
        img.thumbnail(THUMB_SIZE, Image.LANCZOS)
        buf = BytesIO()
        img_format = "JPEG" if ext in (".jpg", ".jpeg") else ext.lstrip(".").upper()
        img.save(buf, format=img_format)
        thumb_r2_url = upload_bytes(buf.getvalue(), thumb_key, content_type)
    except Exception as e:
        # Pillow can't decode AVIF (what the site serves now) → use the site's own
        # smaller rendition instead of the full-size image as thumbnail.
        w, h = 0, 0
        site_thumb = _site_thumb_url(url)
        thumb_r2_url = None
        if site_thumb:
            try:
                async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
                    tr = await client.get(site_thumb)
                    tr.raise_for_status()
                thumb_ct = tr.headers.get("content-type", content_type).split(";")[0].strip()
                thumb_r2_url = upload_bytes(tr.content, thumb_key, thumb_ct)
            except Exception as te:
                logger.warning("Site-thumbnail ophalen mislukt (%s): %s", site_thumb, te)
        else:
            logger.warning("Thumbnail aanmaken mislukt: %s", e)
        if thumb_r2_url is None:  # last resort: full-size image doubles as thumbnail
            thumb_key, thumb_r2_url = key, r2_url

    return {
        "r2_key": key,
        "r2_url": r2_url,
        "thumbnail_r2_key": thumb_key,
        "thumbnail_r2_url": thumb_r2_url,
        "width": w,
        "height": h,
        "file_size_bytes": len(resp.content),
    }


def _guess_ext(content_type: str, url: str) -> str:
    for mime, ext in MIME_TO_EXT.items():
        if mime in content_type:
            return ext
    suffix = Path(url.split("?")[0]).suffix.lower()
    return suffix if suffix in MIME_TO_EXT.values() else ".jpg"
