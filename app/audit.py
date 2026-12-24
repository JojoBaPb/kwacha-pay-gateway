"""Audit log: who did what, when. Append-only, like the ledger."""

import json

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

from app import models


class AuditLogError(RuntimeError):
    """Raised when code tries to change or delete an audit record."""


def record(db: AsyncSession, actor: str, action: str, target: str, **details) -> None:
    """Adds an audit entry to the current transaction (saved together with the change)."""
    db.add(
        models.AuditLog(
            actor=actor, action=action, target=target, details=json.dumps(details, default=str)
        )
    )


@event.listens_for(models.AuditLog, "before_update")
@event.listens_for(models.AuditLog, "before_delete")
def _audit_log_is_append_only(_mapper, _connection, _target):
    raise AuditLogError("Audit records can't be changed or deleted")
