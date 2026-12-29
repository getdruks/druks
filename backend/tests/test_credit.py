from datetime import timedelta

import httpx2
import pytest
from druks.accounts.models import Account
from druks.harnesses.credit import CreditAnswer, ModelCredit
from druks.models import Base
from druks.redis import get_client
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret

# An answer with no text: the model used all of the small limit before it wrote one.
_ACCEPTED = (
    200,
    {
        "id": "1",
        "object": "chat.completion",
        "created": 1,
        "model": "a-model",
        "choices": [
            {
                "index": 0,
                "finish_reason": "length",
                "message": {"role": "assistant", "content": ""},
            }
        ],
    },
)
_REFUSED = (402, {"error": {"message": "Insufficient credits", "code": 402}})
_FAILED = (500, {"error": {"message": "Internal error"}})


async def _get_credit(druks_db, model: str) -> ModelCredit:
    api_key = await VaultSecret.paste(
        druks_db,
        Audience.provider(model.partition("/")[0]),
        "test-key",
        pasted_by=await Account.get_or_create(druks_db, "ana@example.com"),
        identity={"settings": {}},
    )
    return ModelCredit(api_key, model)


def _patch_provider(monkeypatch, *answers) -> list[str]:
    """A provider that gives ``answers``, a status and a body each, in turn. Return the URLs
    of the requests that it gets."""
    urls = []
    next_answers = iter(answers)

    async def handle(_transport, request):
        urls.append(str(request.url))
        status, body = next(next_answers)
        return httpx2.Response(status, json=body, request=request)

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", handle)
    return urls


async def test_a_hold_goes_on_until_the_provider_accepts_a_check(druks_db, monkeypatch):
    urls = _patch_provider(monkeypatch, _REFUSED, _FAILED, _REFUSED, _ACCEPTED)
    credit = await _get_credit(druks_db, "openrouter/a-model")
    assert await credit.get_hold_seconds() == 0

    await credit.hold_calls()
    await get_client().expire(credit._hold_key, 60)

    # No answer about the credit leaves the hold as it is, and a refusal gives it an hour.
    assert not await credit.recheck()
    assert 0 < await credit.get_hold_seconds() <= 60
    assert not await credit.recheck()
    assert await credit.get_hold_seconds() > 59 * 60

    assert await credit.recheck()
    assert await credit.get_hold_seconds() == 0
    assert urls == ["https://openrouter.ai/api/v1/chat/completions"] * 4


async def test_a_check_that_little_credit_pays_for_never_ends_a_hold(druks_db, monkeypatch):
    urls = _patch_provider(monkeypatch, _ACCEPTED)
    credit = await _get_credit(druks_db, "openrouter/a-model")

    await credit.hold_calls()

    assert not await credit.recheck()
    assert await credit.get_hold_seconds() > 59 * 60
    assert len(urls) == 1


async def test_a_key_that_a_person_saves_again_has_no_hold(druks_db, monkeypatch):
    _patch_provider(monkeypatch, _REFUSED)
    credit = await _get_credit(druks_db, "openrouter/a-model")
    await credit.hold_calls()

    saved_at = credit.api_key.updated_at + timedelta(minutes=1)
    monkeypatch.setattr(Base, "utc_now", staticmethod(lambda: saved_at))
    saved_again = await _get_credit(druks_db, "openrouter/a-model")

    assert await saved_again.get_hold_seconds() == 0


@pytest.mark.parametrize(
    ("model", "answer", "url", "expected"),
    [
        (
            "anthropic/a-model",
            (402, {"type": "error", "error": {"type": "billing_error", "message": "No credit"}}),
            "https://api.anthropic.com/v1/messages",
            CreditAnswer.REFUSED,
        ),
        (
            "openai/a-model",
            (429, {"error": {"message": "Quota", "code": "insufficient_quota"}}),
            "https://api.openai.com/v1/responses",
            CreditAnswer.REFUSED,
        ),
        (
            "openai/a-model",
            (429, {"error": {"message": "Slow down", "code": "rate_limit_exceeded"}}),
            "https://api.openai.com/v1/responses",
            CreditAnswer.UNKNOWN,
        ),
        # Z.AI has a code of its own for a balance that is used up.
        (
            "zai/a-model",
            (429, {"error": {"message": "Insufficient balance", "code": "1113"}}),
            "https://api.z.ai/api/paas/v4/chat/completions",
            CreditAnswer.REFUSED,
        ),
        # Pydantic AI does not know Hetzner, so the address is the one of Druks.
        (
            "hetzner/a-model",
            _REFUSED,
            "https://inference.hetzner.com/v1/chat/completions",
            CreditAnswer.REFUSED,
        ),
    ],
)
async def test_a_check_reads_the_answer_of_each_provider(
    druks_db, monkeypatch, model, answer, url, expected
):
    urls = _patch_provider(monkeypatch, answer)

    assert await (await _get_credit(druks_db, model))._check() == expected
    assert urls == [url]
