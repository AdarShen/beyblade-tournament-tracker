import os
from dotenv import load_dotenv
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

load_dotenv()

raw_db_url = os.getenv("DATABASE_URL", "sqlite:///./beyblade.db").strip()

if raw_db_url.startswith("postgres://"):
    DATABASE_URL = raw_db_url.replace("postgres://", "postgresql+psycopg://", 1)
elif raw_db_url.startswith("postgresql://") and "+psycopg" not in raw_db_url:
    DATABASE_URL = raw_db_url.replace("postgresql://", "postgresql+psycopg://", 1)
else:
    DATABASE_URL = raw_db_url

if DATABASE_URL.startswith("sqlite"):
    connect_args = {"check_same_thread": False}
elif "-pooler" in DATABASE_URL:
    connect_args = {"prepare_threshold": None}
else:
    connect_args = {}

engine = create_engine(
    DATABASE_URL,
    connect_args=connect_args,
    pool_pre_ping=True,
    pool_recycle=300,
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    pass


def run_migrations() -> None:
    """Mevcut veritabanini silmeden yeni sutunlari ekler."""
    insp = inspect(engine)
    if "parts" in insp.get_table_names():
        existing_cols = {col["name"] for col in insp.get_columns("parts")}
        if "owned" not in existing_cols:
            default_expr = "0" if engine.dialect.name == "sqlite" else "FALSE"
            with engine.begin() as conn:
                conn.execute(
                    text(f"ALTER TABLE parts ADD COLUMN owned BOOLEAN NOT NULL DEFAULT {default_expr}")
                )
        if "image_url" not in existing_cols:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE parts ADD COLUMN image_url VARCHAR(500)"))


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()