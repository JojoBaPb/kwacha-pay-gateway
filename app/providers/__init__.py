"""
Mobile-money providers (MTN MoMo, Airtel Money, Zamtel Kwacha).

Every provider looks the same to the rest of the gateway:
    request_to_pay()     -> ask the customer's phone to approve a payment
    get_status()         -> PENDING, SUCCESSFUL or FAILED (+ a reason)
    refund()             -> send (part of) a payment back to the customer
    get_refund_status()  -> same statuses as get_status()
    statement()          -> everything that was decided in a time window (reconciliation)

The status words follow MTN's MoMo API, which the other adapters translate into.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from app.money import Money
from app.phones import Msisdn

# -------------------------------
# Provider statuses (MTN MoMo vocabulary)
# -------------------------------
PENDING = "PENDING"
SUCCESSFUL = "SUCCESSFUL"
FAILED = "FAILED"


@dataclass(frozen=True)
class ProviderStatus:
    status: str  # PENDING, SUCCESSFUL, FAILED
    reason: str | None = None  # e.g. NOT_ENOUGH_FUNDS, APPROVAL_REJECTED
    financial_transaction_id: str | None = None  # The provider's own receipt number


@dataclass(frozen=True)
class StatementLine:
    """One line of a provider's statement."""

    reference_id: str  # The reference WE sent (X-Reference-Id)
    kind: str  # "collection" or "refund"
    amount_ngwee: int
    status: str  # SUCCESSFUL or FAILED
    financial_transaction_id: str | None
    completed_at: datetime


class ProviderError(Exception):
    """Base class for provider problems."""


class ProviderRejected(ProviderError):
    """The provider said no straight away (bad request). Retrying won't help."""


class ProviderUnavailable(ProviderError):
    """Timeout, 5xx, network error. Retrying later may work."""


class MobileMoneyProvider(Protocol):
    name: str

    async def request_to_pay(
        self,
        reference_id: str,
        amount: Money,
        payer: Msisdn,
        external_id: str,
        message: str,
        callback_url: str | None,
    ) -> None: ...

    async def get_status(self, reference_id: str) -> ProviderStatus: ...

    async def refund(
        self,
        reference_id: str,
        original_reference_id: str,
        amount: Money,
        payee: Msisdn,
        external_id: str,
        message: str,
    ) -> None: ...

    async def get_refund_status(self, reference_id: str) -> ProviderStatus: ...

    async def statement(self, since: datetime, until: datetime) -> list[StatementLine]: ...


# -------------------------------
# Registry
# -------------------------------
def get_provider(name: str) -> MobileMoneyProvider:
    """
    Returns the adapter for a provider. Everything uses the simulator unless
    real MTN credentials are configured (sandbox) and PROVIDER_MODE=mtn_sandbox.
    """
    from app.config import settings
    from app.providers.mtn import MtnMomoProvider
    from app.providers.simulator import SimulatorProvider

    if name == "mtn" and settings.provider_mode == "mtn_sandbox":
        return MtnMomoProvider.from_settings()
    return SimulatorProvider(name)
