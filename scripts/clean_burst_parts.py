import sys
from pathlib import Path

import httpx
from sqlalchemy import select

sys.path.append(str(Path(__file__).resolve().parent.parent))

from app.database import SessionLocal
from app.models import DeckComboPart, Part
from app.wiki_sync import HEADERS, fetch_categories_map, is_burst_only


def main() -> None:
    db = SessionLocal()
    try:
        blade_parts = (
            db.execute(
                select(Part).where(
                    Part.source == "wiki",
                    Part.category == "blade",
                    Part.wiki_title.is_not(None),
                )
            )
            .scalars()
            .all()
        )
        if not blade_parts:
            print("Kontrol edilecek wiki blade kaydi yok.")
            return

        used_part_ids = set(db.execute(select(DeckComboPart.part_id)).scalars().all())
        titles = [p.wiki_title for p in blade_parts if p.wiki_title]

        with httpx.Client(headers=HEADERS) as client:
            cat_map = fetch_categories_map(client, titles)

        removed = []
        skipped_used = []

        for p in blade_parts:
            cats = cat_map.get(p.wiki_title or "", [])
            if is_burst_only(cats):
                if p.id in used_part_ids:
                    skipped_used.append(p.name)
                else:
                    removed.append(p.name)
                    db.delete(p)

        db.commit()
        print(f"Silinen Burst Blade sayisi: {len(removed)}")
        if removed:
            print("Ornekler:", ", ".join(removed[:15]))
        if skipped_used:
            print("Turnuva kombosunda kullanildigi icin silinmeyenler:", ", ".join(skipped_used))
    finally:
        db.close()


if __name__ == "__main__":
    main()