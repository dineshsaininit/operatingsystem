from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import database_url

url = database_url()
if url.startswith("sqlite"):
    engine = create_engine(url, connect_args={"check_same_thread": False})
else:
    # Neon suspends idle databases and closes their connections, so stale
    # connections have to be detected and replaced. Prepared statements are off
    # because they can fail on Neon's pooled (-pooler) connection strings.
    engine = create_engine(url, pool_pre_ping=True, pool_recycle=240, pool_size=5, max_overflow=5,
                           connect_args={"prepare_threshold": None})

SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def ensure_schema() -> None:
    """Create missing tables, and add newer columns to tables from older versions.

    Only ever adds to the database. People who existed before logins were added
    simply have no login until the admin gives them one.
    """
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        columns = {c["name"] for c in inspect(conn).get_columns("people")}
        if "username" not in columns:
            conn.execute(text("ALTER TABLE people ADD COLUMN username VARCHAR(60)"))
        if "password_hash" not in columns:
            conn.execute(text("ALTER TABLE people ADD COLUMN password_hash VARCHAR(255)"))
        conn.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS ix_people_username ON people (username)"
        ))
        if "substitute_role" not in {c["name"] for c in inspect(conn).get_columns("tasks")}:
            conn.execute(text("ALTER TABLE tasks ADD COLUMN substitute_role VARCHAR(120)"))


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
