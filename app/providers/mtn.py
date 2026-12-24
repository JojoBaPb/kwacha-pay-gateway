"""
MTN MoMo Collections adapter (Open API, sandbox).

Flow (momodeveloper.mtn.com):
1. POST /collection/token/            Basic auth (API user : API key) -> Bearer token
2. POST /collection/v1_0/requesttopay  -> 202 Accepted (the customer gets a prompt)
3. GET  /collection/v1_0/requesttopay/{referenceId} -> PENDING / SUCCESSFUL / FAILED

Notes from MTN's docs and developer forum:
- amount is a STRING ("150.00"); the sandbox only accepts EUR.
- X-Reference-Id must be a new UUID per request (reusing it gives 409).
- Callbacks are sent once, unsigned, and sometimes twice -> always confirm with GET.
"""

from __future__ import annotations

import time

import httpx

from app.config import settings
from app.money import Money
from app.phones import Msisdn
from app.providers import (
    FAILED,
    PENDING,
    SUCCESSFUL,
    ProviderRejected,
    ProviderStatus,
    ProviderUnavailable,
)

TIMEOUT = httpx.Timeout(10.0)


class MtnMomoProvider:
    name = "mtn"

    def __init__(
        self,
        base_url: str,
        subscription_key: str,
        api_user: str,
        api_key: str,
        target_environment: str = "sandbox",
        currency: str = "EUR",
        transport: httpx.AsyncBaseTransport | None = None,  # Tests pass a fake MTN here
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.subscription_key = subscription_key
        self.api_user = api_user
        self.api_key = api_key
        self.target_environment = target_environment
        self.currency = currency
        self.transport = transport
        self._token: str | None = None
        self._token_expires_at = 0.0

    @classmethod
    def from_settings(cls) -> MtnMomoProvider:
        return cls(
            base_url=settings.mtn_base_url,
            subscription_key=settings.mtn_subscription_key,
            api_user=settings.mtn_api_user,
            api_key=settings.mtn_api_key,
            target_environment=settings.mtn_target_environment,
            currency=settings.mtn_currency,
        )

    # -------------------------------
    # Provider interface
    # -------------------------------
    async def request_to_pay(
        self,
        reference_id: str,
        amount: Money,
        payer: Msisdn,
        external_id: str,
        message: str,
        callback_url: str | None,
    ) -> None:
        headers = await self._headers(reference_id=reference_id, callback_url=callback_url)
        body = {
            "amount": f"{amount.to_kwacha():f}",  # e.g. "150.00"
            "currency": self.currency,
            "externalId": external_id,
            "payer": {"partyIdType": "MSISDN", "partyId": payer.digits},
            "payerMessage": message[:128],
            "payeeNote": message[:128],
        }
        response = await self._send("POST", "/collection/v1_0/requesttopay", headers, body)
        if response.status_code == 409:
            return  # RESOURCE_ALREADY_EXIST: we already sent this exact request
        if response.status_code != 202:
            raise ProviderRejected(f"MTN refused requesttopay: {response.status_code}")

    async def get_status(self, reference_id: str) -> ProviderStatus:
        headers = await self._headers()
        response = await self._send("GET", f"/collection/v1_0/requesttopay/{reference_id}", headers)
        if response.status_code == 404:
            raise ProviderRejected("MTN doesn't know this reference")
        if response.status_code != 200:
            raise ProviderUnavailable(f"MTN status check failed: {response.status_code}")
        data = response.json()
        status = data.get("status")
        if status not in (PENDING, SUCCESSFUL, FAILED):
            raise ProviderUnavailable(f"Unexpected MTN status: {status!r}")
        return ProviderStatus(status, data.get("reason"), data.get("financialTransactionId"))

    async def refund(
        self,
        reference_id: str,
        original_reference_id: str,
        amount: Money,
        payee: Msisdn,
        external_id: str,
        message: str,
    ) -> None:
        # MTN refunds go through the separate Disbursement product (its own subscription
        # key and token): POST /disbursement/v1_0/refund with referenceIdToRefund.
        # Not built yet, so refunds in mtn_sandbox mode fail clearly instead of guessing.
        raise ProviderRejected("Refunds through MTN's Disbursement API are not implemented yet")

    async def get_refund_status(self, reference_id: str) -> ProviderStatus:
        raise ProviderRejected("Refunds through MTN's Disbursement API are not implemented yet")

    async def statement(self, since, until):
        # MTN business customers download statements from the MTN MoMo partner portal;
        # the Collections API has no statement endpoint. Import that file instead.
        raise ProviderUnavailable("MTN statements come from the MoMo partner portal")

    # -------------------------------
    # Helpers
    # -------------------------------
    async def _access_token(self) -> str:
        """Gets a token and reuses it until 60 seconds before it expires."""
        if self._token and time.monotonic() < self._token_expires_at - 60:
            return self._token
        response = await self._send(
            "POST",
            "/collection/token/",
            {"Ocp-Apim-Subscription-Key": self.subscription_key},
            auth=(self.api_user, self.api_key),
        )
        if response.status_code != 200:
            raise ProviderUnavailable(f"MTN token request failed: {response.status_code}")
        data = response.json()
        self._token = data["access_token"]
        self._token_expires_at = time.monotonic() + int(data.get("expires_in", 3600))
        return self._token

    async def _headers(
        self, reference_id: str | None = None, callback_url: str | None = None
    ) -> dict:
        headers = {
            "Authorization": f"Bearer {await self._access_token()}",
            "X-Target-Environment": self.target_environment,
            "Ocp-Apim-Subscription-Key": self.subscription_key,
        }
        if reference_id:
            headers["X-Reference-Id"] = reference_id
        if callback_url:
            headers["X-Callback-Url"] = callback_url
        return headers

    async def _send(
        self, method: str, path: str, headers: dict, body: dict | None = None, auth=None
    ) -> httpx.Response:
        try:
            async with httpx.AsyncClient(
                base_url=self.base_url, timeout=TIMEOUT, transport=self.transport
            ) as client:
                response = await client.request(method, path, headers=headers, json=body, auth=auth)
        except httpx.HTTPError as exc:
            raise ProviderUnavailable(f"MTN unreachable: {type(exc).__name__}") from exc
        if response.status_code >= 500:
            raise ProviderUnavailable(f"MTN error {response.status_code}")
        return response
