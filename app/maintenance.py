"""
Housekeeping, run daily (cron or a Kubernetes CronJob):

    python -m app.maintenance purge

- deletes idempotency keys older than 24 hours
- erases customers' phone numbers from payments older than the retention period
"""

import argparse
import asyncio

from sqlalchemy import delete

from app import audit, clock, compliance, models
from app.database import SessionLocal, engine


async def purge() -> dict:
    async with SessionLocal() as db:
        keys = await db.execute(
            delete(models.IdempotencyKey).where(models.IdempotencyKey.expires_at < clock.utcnow())
        )
        erased = await compliance.erase_personal_data(db)
        audit.record(db, "system", "maintenance.purge", "all", keys=keys.rowcount, erased=erased)
        await db.commit()
    return {"idempotency_keys_deleted": keys.rowcount, "payments_pseudonymised": erased}


async def _main(command: str) -> None:
    try:
        if command == "purge":
            print(await purge())
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="python -m app.maintenance")
    parser.add_argument("command", choices=["purge"])
    asyncio.run(_main(parser.parse_args().command))
