"""Database tables. Each later stage adds its tables here (and a migration for them)."""

from sqlalchemy import BigInteger, Integer

from app.database import Base  # noqa: F401  (re-exported so migrations see every table)

# SQLite only auto-numbers a primary key when its type is exactly INTEGER,
# so we use BIGINT on PostgreSQL and INTEGER on SQLite.
BigIntId = BigInteger().with_variant(Integer(), "sqlite")
