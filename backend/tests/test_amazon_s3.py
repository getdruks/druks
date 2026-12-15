from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import pytest
from aiobotocore.session import get_session
from druks.registry import service_registry
from druks.services import ServiceConnectError
from pydantic import ValidationError

# The access key of AWS's examples.
KEY_ID = "AKIAIOSFODNN7EXAMPLE"
SECRET = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
REGION = "eu-central-1"


def pasted(amazon_s3, region: str = REGION, **values):
    """The values that an operator pastes on the card."""
    return amazon_s3.AmazonS3.settings_model(
        access_key_id=KEY_ID, region=region, api_key=SECRET, **values
    )


@pytest.fixture
def amazon_s3(declared_services):
    # No app of the suite uses Amazon S3, so only the tests that need it declare it.
    module = import_module("druks.services.amazon_s3")
    service_registry.register(module.AmazonS3)
    return module


@pytest.fixture
def aws(amazon_s3, monkeypatch):
    """AWS: each call takes the status and the body that ``answers`` holds for its operation,
    and sends no request."""
    fake = SimpleNamespace(calls=[], answers={})

    def answer(model, **kwargs):
        fake.calls.append(model.name)
        status, body = fake.answers[model.name]
        return SimpleNamespace(status_code=status), body

    session = get_session()
    session.register("before-call.*.*", answer)
    services = import_module("druks.services.amazon_s3.services")
    monkeypatch.setattr(services, "get_session", lambda: session)
    return fake


async def test_the_card_checks_the_access_key_with_get_caller_identity(amazon_s3, aws):
    aws.answers["GetCallerIdentity"] = (200, {"Account": "111122223333"})

    assert await amazon_s3.AmazonS3.verify(pasted(amazon_s3)) == {}
    assert aws.calls == ["GetCallerIdentity"]


async def test_the_card_refuses_a_key_that_aws_does_not_accept(amazon_s3, aws):
    aws.answers["GetCallerIdentity"] = (403, {"Error": {"Code": "InvalidClientTokenId"}})

    with pytest.raises(ServiceConnectError, match="InvalidClientTokenId"):
        await amazon_s3.AmazonS3.verify(pasted(amazon_s3))


async def test_the_card_refuses_temporary_credentials_that_have_expired(amazon_s3, aws):
    aws.answers["GetCallerIdentity"] = (403, {"Error": {"Code": "ExpiredToken"}})

    with pytest.raises(ServiceConnectError, match="ExpiredToken"):
        await amazon_s3.AmazonS3.verify(pasted(amazon_s3, session_token="session-token"))


def test_the_card_refuses_a_region_that_is_not_a_region_code(amazon_s3):
    with pytest.raises(ValidationError, match="code of an AWS Region"):
        pasted(amazon_s3, region="s3.eu-central-1.amazonaws.com")


async def test_the_client_signs_with_the_access_key_and_the_region_of_the_card(
    amazon_s3, monkeypatch
):
    card = SimpleNamespace(
        identity={"access_key_id": KEY_ID, "region": REGION}, secrets={"api_key": SECRET}
    )
    monkeypatch.setattr(amazon_s3.AmazonS3, "get", AsyncMock(return_value=card))

    async with await amazon_s3.AmazonS3.get_client() as s3:
        url = await s3.generate_presigned_url(
            "get_object", Params={"Bucket": "reports", "Key": "weekly.csv"}, ExpiresIn=300
        )

    query = parse_qs(urlsplit(url).query)
    credential = query["X-Amz-Credential"][0]
    assert credential.startswith(f"{KEY_ID}/")
    assert credential.endswith(f"/{REGION}/s3/aws4_request")
    assert "X-Amz-Security-Token" not in query


async def test_the_client_signs_with_the_session_token_of_temporary_credentials(
    amazon_s3, monkeypatch
):
    card = SimpleNamespace(
        identity={"access_key_id": KEY_ID, "region": REGION},
        secrets={"api_key": SECRET, "session_token": "session-token"},
    )
    monkeypatch.setattr(amazon_s3.AmazonS3, "get", AsyncMock(return_value=card))

    async with await amazon_s3.AmazonS3.get_client() as s3:
        url = await s3.generate_presigned_url(
            "get_object", Params={"Bucket": "reports", "Key": "weekly.csv"}, ExpiresIn=300
        )

    assert parse_qs(urlsplit(url).query)["X-Amz-Security-Token"] == ["session-token"]
