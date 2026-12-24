from collections.abc import AsyncIterator

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import settings

# 1. Create the Async Engine (keeps a pool of open connections)
_is_sqlite = settings.database_url.startswith("sqlite")
engine = create_async_engine(
    settings.database_url,
    echo=settings.sql_echo,
    # SQLite allows one writer at a time. Others wait up to 30s for their turn
    # (the default 5s was too short when 10 requests write at the same moment).
    connect_args={"timeout": 30} if _is_sqlite else {},
)

# 2. Create the Session Maker (expire_on_commit=False keeps objects usable after commit)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

# 3. SQLite settings (PostgreSQL does all of this already)
if _is_sqlite:

    @event.listens_for(engine.sync_engine, "connect")
    def _sqlite_settings(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")  # Enforce foreign keys
        # WAL mode: readers never wait for the writer (and the writer never waits for them)
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()


# 4. Create the Declarative Base
class Base(DeclarativeBase):
    """Parent class for every database table."""


# 5. Dependency to get a DB session
async def get_db_session() -> AsyncIterator[AsyncSession]:
    """
    FastAPI dependency to provide a database session.
    Ensures the session is always closed after the request.
    """
    async with SessionLocal() as session:
        yield session
