import json
import uuid
from datetime import timedelta

import httpx
import pytest

from app import clock
from app.money import Money
from app.phones import parse_msisdn
from app.providers import (
    FAILED,
    PENDING,
    SUCCESSFUL,
    ProviderRejected,
    ProviderUnavailable,
    get_provider,
    simulator,
)
from app.providers.mtn import MtnMomoProvider
from app.providers.simulator import SimulatorProvider

# -------------------------------
# Simulator
# -------------------------------


@pytest.fixture
def time_machine(monkeypatch):
    """Call time_machine(seconds) to move the simulator's clock forward."""
    start = clock.utcnow()
    offset = {"seconds": 0}
    monkeypatch.setattr(simulator, "utcnow", lambda: start + timedelta(seconds=offset["seconds"]))

    def jump(seconds: float) -> None:
        offset["seconds"] += seconds

    return jump


async def ask(phone: str, callback_url: str | None = "http://gateway/cb") -> str:
    reference = str(uuid.uuid4())
    await SimulatorProvider("mtn").request_to_pay(
        reference, Money(15_000), parse_msisdn(phone), "pay_1", "Cement x3", callback_url
    )
    return reference


@pytest.mark.parametrize(
    ("phone", "status", "reason"),
    [
        ("0961230001", SUCCESSFUL, None),
        ("0961230002", FAILED, "NOT_ENOUGH_FUNDS"),
        ("0961230003", FAILED, "APPROVAL_REJECTED"),
        ("0961230008", FAILED, "PAYER_NOT_FOUND"),
        ("0971234567", SUCCESSFUL, None),  # any other number approves
    ],
)
async def test_scenarios(fresh_database, time_machine, phone, status, reason):
    reference = await ask(phone)
    provider = SimulatorProvider("mtn")

    assert (await provider.get_status(reference)).status == PENDING  # customer hasn't answered
    time_machine(5)
    final = await provider.get_status(reference)

    assert (final.status, final.reason) == (status, reason)
    assert (final.financial_transaction_id is not None) == (status == SUCCESSFUL)


async def test_unanswered_requests_fail_after_the_5_minute_window(fresh_database, time_machine):
    reference = await ask("0961230004")
    provider = SimulatorProvider("mtn")

    time_machine(299)
    assert (await provider.get_status(reference)).status == PENDING
    time_machine(2)
    assert (await provider.get_status(reference)).reason == "COULD_NOT_PERFORM_TRANSACTION"


async def test_provider_down(fresh_database):
    with pytest.raises(ProviderUnavailable):
        await ask("0961230007")


async def test_sending_the_same_reference_twice_is_harmless(fresh_database, time_machine):
    reference = str(uuid.uuid4())
    provider = SimulatorProvider("mtn")
    for _ in range(2):
        await provider.request_to_pay(
            reference, Money(100), parse_msisdn("0961234567"), "pay_1", "x", None
        )
    time_machine(5)
    assert (await provider.get_status(reference)).status == SUCCESSFUL


async def test_unknown_references(fresh_database):
    with pytest.raises(ProviderRejected):
        await SimulatorProvider("mtn").get_status("nope")


async def test_callbacks_like_mtn_sends_them(fresh_database, time_machine):
    received = []

    async def post(url, body):
        received.append((url, body))

    await ask("0961234567")  # normal: 1 callback
    await ask("0961230005")  # no callback at all
    await ask("0961230006")  # duplicate callback
    await ask("0961239999", callback_url=None)  # no callback URL given

    assert await simulator.send_due_callbacks(post) == 0  # nothing decided yet
    time_machine(5)
    assert await simulator.send_due_callbacks(post) == 3
    assert await simulator.send_due_callbacks(post) == 0  # each callback is sent only once

    url, body = received[0]
    assert url == "http://gateway/cb"
    assert body["status"] == "SUCCESSFUL"
    assert body["amount"] == "150.00"  # a string, like MTN
    assert "referenceId" not in body  # MTN callbacks don't include it


def test_the_registry_uses_the_simulator_by_default():
    assert isinstance(get_provider("mtn"), SimulatorProvider)
    assert get_provider("airtel").name == "airtel"


# -------------------------------
# MTN adapter (against a fake MTN)
# -------------------------------


class FakeMtn:
    """Pretends to be momodeveloper.mtn.com and records every request it gets."""

    def __init__(self, rtp_status=202, status_body=None):
        self.requests: list[httpx.Request] = []
        self.rtp_status = rtp_status
        self.status_body = status_body or {"status": "SUCCESSFUL", "financialTransactionId": "123"}

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/collection/token/":
            return httpx.Response(200, json={"access_token": "tok-1", "expires_in": 3600})
        if request.method == "POST" and request.url.path == "/collection/v1_0/requesttopay":
            return httpx.Response(self.rtp_status)
        if request.method == "GET":
            return httpx.Response(200, json=self.status_body)
        return httpx.Response(404)


def mtn_with(fake: FakeMtn) -> MtnMomoProvider:
    return MtnMomoProvider(
        base_url="https://sandbox.example",
        subscription_key="sub-key",
        api_user="user",
        api_key="key",
        transport=httpx.MockTransport(fake.handler),
    )


async def test_request_to_pay_sends_what_mtn_expects():
    fake = FakeMtn()
    mtn = mtn_with(fake)

    await mtn.request_to_pay(
        "ref-1", Money(15_050), parse_msisdn("0961234567"), "pay_1", "Cement", "https://gw/cb"
    )

    token_call, rtp = fake.requests
    assert token_call.headers["authorization"].startswith("Basic ")
    assert rtp.headers["authorization"] == "Bearer tok-1"
    assert rtp.headers["x-reference-id"] == "ref-1"
    assert rtp.headers["x-target-environment"] == "sandbox"
    assert rtp.headers["ocp-apim-subscription-key"] == "sub-key"
    assert rtp.headers["x-callback-url"] == "https://gw/cb"
    body = json.loads(rtp.content)
    assert body["amount"] == "150.50"  # string, not a number
    assert body["currency"] == "EUR"  # sandbox
    assert body["payer"] == {"partyIdType": "MSISDN", "partyId": "260961234567"}


async def test_the_token_is_reused():
    fake = FakeMtn()
    mtn = mtn_with(fake)
    await mtn.get_status("a")
    await mtn.get_status("b")
    assert [r.url.path for r in fake.requests].count("/collection/token/") == 1


async def test_status_mapping():
    fake = FakeMtn(status_body={"status": "FAILED", "reason": "NOT_ENOUGH_FUNDS"})
    status = await mtn_with(fake).get_status("ref-1")
    assert (status.status, status.reason) == ("FAILED", "NOT_ENOUGH_FUNDS")


@pytest.mark.parametrize(
    ("code", "error"),
    [(400, ProviderRejected), (500, ProviderUnavailable), (503, ProviderUnavailable)],
)
async def test_error_mapping(code, error):
    with pytest.raises(error):
        await mtn_with(FakeMtn(rtp_status=code)).request_to_pay(
            "r", Money(100), parse_msisdn("0961234567"), "p", "x", None
        )


async def test_409_means_already_sent_which_is_fine():
    await mtn_with(FakeMtn(rtp_status=409)).request_to_pay(
        "r", Money(100), parse_msisdn("0961234567"), "p", "x", None
    )


async def test_network_errors_mean_unavailable():
    def broken(request):
        raise httpx.ConnectError("no route to host")

    mtn = MtnMomoProvider("https://x", "s", "u", "k", transport=httpx.MockTransport(broken))
    with pytest.raises(ProviderUnavailable):
        await mtn.get_status("ref")
