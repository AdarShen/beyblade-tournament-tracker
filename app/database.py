import os
from dotenv import load_dotenv
from sqlalchemy import create_engine, event, inspect, text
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

if DATABASE_URL.startswith("sqlite"):

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_conn, _conn_record) -> None:
        cursor = dbapi_conn.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
            if ":memory:" not in DATABASE_URL:
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA synchronous=NORMAL")
        finally:
            cursor.close()


SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    pass


def run_migrations() -> None:
    """Mevcut veritabanini silmeden yeni sutunlari ekler."""
    insp = inspect(engine)
    table_names = set(insp.get_table_names())
    if "parts" in table_names:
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
        if "wishlist" not in existing_cols:
            default_expr = "0" if engine.dialect.name == "sqlite" else "FALSE"
            with engine.begin() as conn:
                conn.execute(
                    text(f"ALTER TABLE parts ADD COLUMN wishlist BOOLEAN NOT NULL DEFAULT {default_expr}")
                )

    if "round_scores" in table_names:
        score_cols = {col["name"] for col in insp.get_columns("round_scores")}
        finish_cols = (
            "spin_taken",
            "over_taken",
            "burst_taken",
            "xtreme_taken",
            "spin_given",
            "over_given",
            "burst_given",
            "xtreme_given",
        )
        missing_finish = [c for c in finish_cols if c not in score_cols]
        if missing_finish:
            with engine.begin() as conn:
                for col in missing_finish:
                    conn.execute(
                        text(f"ALTER TABLE round_scores ADD COLUMN {col} INTEGER NOT NULL DEFAULT 0")
                    )

    if "tournaments" in table_names:
        t_cols = {col["name"] for col in insp.get_columns("tournaments")}
        if "player_id" not in t_cols:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE tournaments ADD COLUMN player_id INTEGER REFERENCES players(id)"))
        if "user_id" not in t_cols:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE tournaments ADD COLUMN user_id INTEGER REFERENCES users(id)"))

    if "sparring_sessions" in table_names:
        s_cols = {col["name"] for col in insp.get_columns("sparring_sessions")}
        if "user_id" not in s_cols:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE sparring_sessions ADD COLUMN user_id INTEGER REFERENCES users(id)"))

    if "players" in table_names:
        p_cols = {col["name"] for col in insp.get_columns("players")}
        if "user_id" not in p_cols:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE players ADD COLUMN user_id INTEGER REFERENCES users(id)"))


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
