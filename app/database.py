from collections.abc import AsyncIterator

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import settings

# 1. Create the Async Engine (keeps a pool of open connections)
engine = create_async_engine(settings.database_url, echo=settings.sql_echo)

# 2. Create the Session Maker (expire_on_commit=False keeps objects usable after commit)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

# 3. Turn on foreign keys for SQLite (PostgreSQL always enforces them)
if engine.dialect.name == "sqlite":

    @event.listens_for(engine.sync_engine, "connect")
    def _sqlite_foreign_keys_on(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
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
