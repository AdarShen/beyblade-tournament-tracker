import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Part

WIKI_API = "https://beyblade.fandom.com/api.php"
HEADERS = {"User-Agent": "BeybladeTournamentTracker/0.2 (personal sync script)"}

PREFIX_MAP: dict[str, str] = {
    "Blade - ": "blade",
    "Main Blade - ": "main_blade",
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


def sync_parts_from_wiki(db: Session) -> dict[str, int]:
    """Mevcut parcalarin owned/weight bilgilerine dokunmadan yeni parcalari ekler."""
    total_found = 0
    total_inserted = 0

    with httpx.Client(headers=HEADERS) as client:
        for prefix, category in PREFIX_MAP.items():
            titles = fetch_pages_by_prefix(client, prefix)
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

    return {"found": total_found, "inserted": total_inserted}