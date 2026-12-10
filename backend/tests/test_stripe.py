import httpx
import pytest
from druks.services.exceptions import ServiceConnectError
from druks.services.stripe import Stripe


def _stripe(monkeypatch, answer):
    """Stripe behind httpx, answering each request with ``answer``. Returns the requests
    it received."""
    requests: list[httpx.Request] = []

    def handle(request):
        requests.append(request)
        return answer(request)

    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(handle))
    )
    return requests


async def test_stripe_accepts_a_key_that_reads_its_account(monkeypatch):
    requests = _stripe(monkeypatch, lambda request: httpx.Response(200, json={"id": "acct_123"}))

    assert await Stripe.verify(Stripe.Settings(secret_key="sk_test")) == {"account_id": "acct_123"}
    [read] = requests
    assert str(read.url) == "https://api.stripe.com/v1/account"


@pytest.mark.parametrize("answer", [httpx.Response(401, json={"error": {}}), None])
async def test_stripe_rejects_a_key_it_refuses_or_cannot_check(monkeypatch, answer):
    def handle(request):
        if answer is None:
            raise httpx.ConnectError("down")
        return answer

    _stripe(monkeypatch, handle)

    with pytest.raises(ServiceConnectError):
        await Stripe.verify(Stripe.Settings(secret_key="sk_test"))
