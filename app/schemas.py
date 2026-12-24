"""Shapes of the data going in and out of the API."""

from datetime import datetime

from pydantic import BaseModel, EmailStr, Field

from app.money import Money
from app.phones import Msisdn

# -------------------------------
# Merchants
# -------------------------------


class MerchantCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=200, examples=["Chanda's Hardware"])
    email: EmailStr
    fee_basis_points: int | None = Field(
        None, ge=0, le=1000, description="Fee per payment in basis points (250 = 2.5%)"
    )


class MerchantOut(BaseModel):
    id: str = Field(..., description="Public merchant ID, e.g. mer_...")
    name: str
    email: str
    status: str
    fee_basis_points: int
    created_at: datetime


class MerchantCreated(MerchantOut):
    api_key: str = Field(..., description="Shown once. Store it safely: we can't show it again.")


class ApiKeyCreated(BaseModel):
    id: str
    api_key: str = Field(..., description="Shown once.")


class Balance(BaseModel):
    ngwee: int = Field(..., description="Amount in ngwee (K1.00 = 100)")
    display: str = Field(..., examples=["K1,234.50"])


# -------------------------------
# Payments
# -------------------------------
MIN_PAYMENT_NGWEE = 100  # K1.00


class PaymentCreate(BaseModel):
    amount: int = Field(
        ..., ge=MIN_PAYMENT_NGWEE, description="Amount in ngwee (K150.00 = 15000)", examples=[15000]
    )
    phone: str = Field(..., description="Customer's mobile number", examples=["0961234567"])
    provider: str | None = Field(
        None, description="mtn, airtel or zamtel. Leave empty to use the number's prefix."
    )
    reference: str = Field(..., min_length=1, max_length=64, description="Your order number")
    description: str = Field(
        ..., min_length=1, max_length=128, description="Shown on the customer's phone"
    )


class PaymentEventOut(BaseModel):
    from_status: str | None
    to_status: str
    reason: str | None
    created_at: datetime


class PaymentOut(BaseModel):
    id: str
    status: str
    amount: int
    fee: int
    net: int
    amount_display: str
    fee_display: str
    currency: str
    phone: str = Field(..., description="Masked, e.g. +26096****567")
    provider: str
    reference: str
    description: str
    amount_refunded: int = Field(
        0, description="Refunded so far (ngwee), not counting failed refunds"
    )
    failure_reason: str | None
    provider_receipt: str | None = Field(None, description="The provider's transaction ID")
    created_at: datetime
    completed_at: datetime | None
    events: list[PaymentEventOut]

    @classmethod
    def from_payment(cls, payment) -> "PaymentOut":
        amount, fee = Money(payment.amount_ngwee), Money(payment.fee_ngwee)
        return cls(
            id=payment.public_id,
            status=payment.status,
            amount=amount.ngwee,
            fee=fee.ngwee,
            net=(amount - fee).ngwee,
            amount_display=amount.format(),
            fee_display=fee.format(),
            currency=payment.currency,
            phone=Msisdn(payment.payer_msisdn).masked() if payment.payer_msisdn else "erased",
            provider=payment.provider,
            reference=payment.merchant_reference,
            description=payment.description,
            amount_refunded=sum(r.amount_ngwee for r in payment.refunds if r.status != "failed"),
            failure_reason=payment.failure_reason,
            provider_receipt=payment.provider_receipt,
            created_at=payment.created_at,
            completed_at=payment.completed_at,
            events=[
                PaymentEventOut(
                    from_status=e.from_status,
                    to_status=e.to_status,
                    reason=e.reason,
                    created_at=e.created_at,
                )
                for e in payment.events
            ],
        )


# -------------------------------
# Webhooks
# -------------------------------


class WebhookEndpointIn(BaseModel):
    url: str = Field(..., max_length=500, examples=["https://shop.example.com/kwacha-webhooks"])


class WebhookEndpointCreated(BaseModel):
    url: str
    secret: str = Field(..., description="whsec_... Used to verify our signatures. Shown once.")


class WebhookEndpointOut(BaseModel):
    url: str | None
    secret_hint: str | None


class WebhookEventOut(BaseModel):
    id: str
    type: str
    status: str
    attempts: int
    last_error: str | None
    created_at: datetime
    delivered_at: datetime | None

    @classmethod
    def from_event(cls, event) -> "WebhookEventOut":
        return cls(
            id=event.public_id,
            type=event.type,
            status=event.status,
            attempts=event.attempts,
            last_error=event.last_error,
            created_at=event.created_at,
            delivered_at=event.delivered_at,
        )


# -------------------------------
# Refunds
# -------------------------------


class RefundCreate(BaseModel):
    amount: int | None = Field(
        None, ge=1, description="Ngwee to refund. Leave empty to refund everything that's left."
    )
    reason: str = Field("", max_length=200, examples=["Customer returned the goods"])


class RefundOut(BaseModel):
    id: str
    payment_id: str
    status: str
    amount: int
    amount_display: str
    reason: str
    failure_reason: str | None
    provider_receipt: str | None
    created_at: datetime
    completed_at: datetime | None

    @classmethod
    def from_refund(cls, refund) -> "RefundOut":
        return cls(
            id=refund.public_id,
            payment_id=refund.payment.public_id,
            status=refund.status,
            amount=refund.amount_ngwee,
            amount_display=Money(refund.amount_ngwee).format(),
            reason=refund.reason,
            failure_reason=refund.failure_reason,
            provider_receipt=refund.provider_receipt,
            created_at=refund.created_at,
            completed_at=refund.completed_at,
        )


# -------------------------------
# Reconciliation
# -------------------------------


class BreakOut(BaseModel):
    id: int
    kind: str
    provider_reference: str
    our_record: str | None
    our_status: str | None
    provider_status: str | None
    our_amount: int | None
    provider_amount: int | None
    resolved: bool
    resolution_note: str | None

    @classmethod
    def from_break(cls, item) -> "BreakOut":
        return cls(
            id=item.id,
            kind=item.kind,
            provider_reference=item.provider_reference,
            our_record=item.our_record,
            our_status=item.our_status,
            provider_status=item.provider_status,
            our_amount=item.our_amount_ngwee,
            provider_amount=item.provider_amount_ngwee,
            resolved=item.resolved,
            resolution_note=item.resolution_note,
        )


class ReconciliationOut(BaseModel):
    id: int
    provider: str
    day: str
    matched: int
    breaks_found: int
    ledger_balanced: bool
    breaks: list[BreakOut]

    @classmethod
    def from_run(cls, run) -> "ReconciliationOut":
        return cls(
            id=run.id,
            provider=run.provider,
            day=run.day.isoformat(),
            matched=run.matched,
            breaks_found=run.breaks_found,
            ledger_balanced=run.trial_balance_ngwee == 0,
            breaks=[BreakOut.from_break(b) for b in run.breaks],
        )


class ResolveBreak(BaseModel):
    note: str = Field(..., min_length=3, max_length=500)


# -------------------------------
# Compliance
# -------------------------------


class KycTierIn(BaseModel):
    tier: str = Field(..., pattern="^(basic|standard|enhanced)$")


class FlagOut(BaseModel):
    id: int
    kind: str
    payment_id: int
    details: str
    status: str
    review_by: str
    review_note: str | None

    @classmethod
    def from_flag(cls, flag) -> "FlagOut":
        return cls(
            id=flag.id,
            kind=flag.kind,
            payment_id=flag.payment_id,
            details=flag.details,
            status=flag.status,
            review_by=flag.review_by.isoformat(),
            review_note=flag.review_note,
        )


class CloseFlag(BaseModel):
    note: str = Field(..., min_length=3, max_length=500, examples=["Reported to FIC, ref 123"])


class DataSubjectRequest(BaseModel):
    """The phone number goes in the BODY, never in the URL (URLs end up in logs)."""

    phone: str
