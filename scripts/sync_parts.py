import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent.parent))

from app.database import Base, SessionLocal, engine, run_migrations
from app.wiki_sync import sync_parts_from_wiki


def main() -> None:
    Base.metadata.create_all(bind=engine)
    run_migrations()
    db = SessionLocal()
    try:
        res = sync_parts_from_wiki(db)
        print(f"Tamamlandı. Wiki'de bulunan: {res['found']} | Yeni eklenen: {res['inserted']}")
    finally:
        db.close()


if __name__ == "__main__":
    main()