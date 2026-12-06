import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Part

WIKI_API = "https://beyblade.fandom.com/api.php"
HEADERS = {"User-Agent": "BeybladeTournamentTracker/0.4 (personal sync script)"}

PREFIX_MAP: dict[str, str] = {
    "Blade - ": "blade",
    "Ratchet-Integrated Blade - ": "blade",
    "Ratchet Integrated Blade - ": "blade",
    "Main Blade - ": "main_blade",
    "Metal Blade - ": "main_blade",
    "Assist Blade - ": "assist_blade",
    "Lock Chip - ": "lock_chip",
    "Over Blade - ": "over_blade",
    "Ratchet - ": "ratchet",
    "Bit - ": "bit",
    "Ratchet Integrated Bit - ": "ratchet_bit",
}


def fetch_pages_by_prefix(client: httpx.Client, prefix: str) -> list[str]:
    titles: list[str] = []
    params = {
        "action": "query",
        "list": "allpages",
        "apprefix": prefix,
        "apnamespace": 0,
        "apfilterredir": "nonredirects",
        "aplimit": 500,
        "format": "json",
    }

    while True:
        resp = client.get(WIKI_API, params=params, timeout=20.0)
        resp.raise_for_status()
        data = resp.json()

        pages = data.get("query", {}).get("allpages", [])
        titles.extend(p["title"] for p in pages)

        cont = data.get("continue", {}).get("apcontinue")
        if not cont:
            break
        params["apcontinue"] = cont

    return titles


def fetch_categories_map(client: httpx.Client, titles: list[str]) -> dict[str, list[str]]:
    """50'ser paket halinde sayfalarin Wiki kategorilerini ceker."""
    result: dict[str, list[str]] = {t: [] for t in titles}
    batch_size = 50

    for i in range(0, len(titles), batch_size):
        batch = titles[i : i + batch_size]
        params = {
            "action": "query",
            "prop": "categories",
            "cllimit": "max",
            "titles": "|".join(batch),
            "format": "json",
        }

        while True:
            resp = client.get(WIKI_API, params=params, timeout=25.0)
            resp.raise_for_status()
            data = resp.json()
            pages = data.get("query", {}).get("pages", {})
            for page in pages.values():
                title = page.get("title")
                if not title:
                    continue
                cats = [c.get("title", "") for c in page.get("categories", [])]
                result.setdefault(title, []).extend(cats)

            cont = data.get("continue", {}).get("clcontinue")
            if not cont:
                break
            params["clcontinue"] = cont

    return result


def is_burst_only(categories: list[str]) -> bool:
    """Sayfa Burst/DB/BU kategorisindeyse ve Beyblade X kategorisinde degilse True doner."""
    lowered = [c.lower() for c in categories]
    has_x = any("beyblade x" in c for c in lowered)
    has_burst = any(
        k in c
        for c in lowered
        for k in ("burst", "dynamite battle", "db layer", "bu layer")
    )
    return has_burst and not has_x


def fetch_thumbnails(client: httpx.Client, titles: list[str], thumb_size: int = 160) -> dict[str, str]:
    result: dict[str, str] = {}
    batch_size = 50

    for i in range(0, len(titles), batch_size):
        batch = titles[i : i + batch_size]
        params = {
            "action": "query",
            "prop": "pageimages",
            "piprop": "thumbnail",
            "pithumbsize": thumb_size,
            "titles": "|".join(batch),
            "format": "json",
        }
        resp = client.get(WIKI_API, params=params, timeout=25.0)
        resp.raise_for_status()
        pages = resp.json().get("query", {}).get("pages", {})
        for page in pages.values():
            title = page.get("title")
            src = page.get("thumbnail", {}).get("source")
            if title and src:
                result[title] = src

    return result


def sync_parts_from_wiki(db: Session) -> dict[str, int]:
    total_found = 0
    total_inserted = 0
    images_updated = 0

    with httpx.Client(headers=HEADERS, follow_redirects=True) as client:
        for prefix, category in PREFIX_MAP.items():
            titles = fetch_pages_by_prefix(client, prefix)

            # Blade - oneki Burst DB/BU ile cakistigi icin kategori filtresi uygula
            if prefix == "Blade - " and titles:
                cat_map = fetch_categories_map(client, titles)
                titles = [t for t in titles if not is_burst_only(cat_map.get(t, []))]

            total_found += len(titles)

            existing_names = {
                name.lower()
                for name in db.execute(select(Part.name).where(Part.category == category)).scalars().all()
            }

            for title in titles:
                clean_name = title.removeprefix(prefix).strip()
                if not clean_name or clean_name.lower() in existing_names:
                    continue

                db.add(
                    Part(
                        name=clean_name,
                        category=category,
                        line="CX" if category in {"lock_chip", "main_blade", "assist_blade", "over_blade"} else "UNKNOWN",
                        source="wiki",
                        wiki_title=title,
                        owned=False,
                    )
                )
                existing_names.add(clean_name.lower())
                total_inserted += 1

            db.commit()

        missing_img_parts = (
            db.execute(
                select(Part).where(
                    Part.wiki_title.is_not(None),
                    Part.image_url.is_(None),
                )
            )
            .scalars()
            .all()
        )
        if missing_img_parts:
            titles_to_fetch = [p.wiki_title for p in missing_img_parts if p.wiki_title]
            thumb_map = fetch_thumbnails(client, titles_to_fetch)
            for p in missing_img_parts:
                if p.wiki_title and p.wiki_title in thumb_map:
                    p.image_url = thumb_map[p.wiki_title]
                    images_updated += 1
            db.commit()

    return {"found": total_found, "inserted": total_inserted, "images": images_updated}