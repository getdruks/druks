import json
from importlib import import_module
from urllib.parse import parse_qsl, urlparse

import httpx
import pytest
from conftest import connect_service, install_service
from druks.db import db_session
from druks.manifests.check import check_manifests
from druks.registry import service_registry
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.testing import asgi_client, configure_app_for_test, make_settings

API = "https://business-api.tiktok.com/open_api/v1.3"
ACCOUNT = "_000abPL1cJIdVefgDhGijkl2mFn3AB0abY4"
APP_ID = "7043848340043202562"
SECRET = "tiktok-app-secret"
TOKEN = "act.tiktok-access-token"
COMMENT = "7247303576418566913"
POST = "7203946942097902849"
CARD = {"business_id": ACCOUNT, "client_id": APP_ID}
# A public reply and a private one to a new comment.
WORKFLOW_FILE = """
apiVersion: druks/v1
kind: Workflow
name: answer-a-comment
runs:
  onEvent:
    tiktok.comment_received: {}
inputs:
  - {name: account, type: text}
  - {name: post_id, type: text}
  - {name: comment_id, type: text}
steps:
  - name: answer_in_private
    call: tiktok.send_private_reply
    with:
      account: "{{ workflow.account }}"
      comment_id: "{{ workflow.comment_id }}"
      text: We sent you the price list.
    outputs:
      - {name: reply_id, type: text}
  - name: answer_in_public
    call: tiktok.reply_to_comment
    with:
      account: "{{ workflow.account }}"
      post_id: "{{ workflow.post_id }}"
      comment_id: "{{ workflow.comment_id }}"
      text: Look in your messages.
"""


def granted(**grant) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "code": 0,
            "message": "OK",
            "request_id": "202612200905020102451591650189C78",
            "data": {
                "access_token": TOKEN,
                "expires_in": 86400,
                "open_id": ACCOUNT,
                "refresh_token": "rft.tiktok-refresh-token",
                "refresh_token_expires_in": 31536000,
                "scope": "user.info.basic,comment.list,comment.list.manage",
                "token_type": "Bearer",
                **grant,
            },
        },
    )


def answered(data: dict) -> httpx.Response:
    return httpx.Response(200, json={"code": 0, "message": "OK", "request_id": "r-1", "data": data})


@pytest.fixture
def tiktok(declared_services, druks_db):
    # No app of the suite uses TikTok, so only the tests that need it declare it.
    module = import_module("druks.services.tiktok")
    service_registry.register(module.Tiktok)
    # The check of a Workflow file reads the events of the webhook.
    import_module("druks.services.tiktok.webhooks")
    return module


@pytest.fixture
async def client(tiktok):
    await install_service(
        "tiktok", access_token=TOKEN, identity=CARD, secrets={"client_secret": SECRET}
    )
    return await tiktok.Tiktok.get_client()


async def install(tmp_path) -> tuple[str, httpx.Response]:
    """The address of the consent of TikTok, and the page of the callback of Druks."""
    settings = make_settings(tmp_path, urls={"endpoint": "https://druks.example"})
    async with asgi_client(configure_app_for_test(settings=settings)) as http:
        consent = (await http.get("/api/oauth/tiktok/install")).headers["location"]
        state = dict(parse_qsl(urlparse(consent).query))["state"]
        page = await http.get("/api/oauth/callback/", params={"state": state, "code": "c-1"})
    return consent, page


async def test_the_install_exchanges_the_code_and_a_refresh_renews_the_grant(
    tiktok, tiktok_api, tmp_path
):
    await connect_service(
        "tiktok", identity={"client_id": APP_ID}, secrets={"client_secret": SECRET}
    )
    tiktok_api.answers = [
        granted(access_token="act.first", refresh_token="rft.first"),
        granted(access_token="act.renewed", refresh_token="rft.renewed"),
    ]

    consent, page = await install(tmp_path)
    client = await tiktok.Tiktok.get_client()

    assert consent.startswith(f"https://www.tiktok.com/v2/auth/authorize/?client_key={APP_ID}&")
    query = dict(parse_qsl(urlparse(consent).query))
    assert (query["scope"], query["redirect_uri"]) == (
        "user.info.basic,comment.list,comment.list.manage,message.list.read,message.list.send",
        "https://druks.example/api/oauth/callback/",
    )
    # The setup step shows the address that the sign-in sends.
    assert tiktok.Tiktok.get_callback_url() == query["redirect_uri"]
    assert page.status_code == 200
    # The install keeps the ID that TikTok gives the app for the account.
    assert (await tiktok.Tiktok.get()).identity == CARD

    exchange, renewal = tiktok_api.requests
    assert (str(exchange.url), json.loads(exchange.content)) == (
        f"{API}/tt_user/oauth2/token/",
        {
            "client_id": APP_ID,
            "client_secret": SECRET,
            "grant_type": "authorization_code",
            "auth_code": "c-1",
            "redirect_uri": "https://druks.example/api/oauth/callback/",
        },
    )
    assert (str(renewal.url), json.loads(renewal.content)) == (
        f"{API}/tt_user/oauth2/refresh_token/",
        {
            "client_id": APP_ID,
            "client_secret": SECRET,
            "grant_type": "refresh_token",
            "refresh_token": "rft.first",
        },
    )
    assert client.headers == {"Access-Token": "act.renewed"}
    grant = await VaultSecret.get_service_grant(db_session(), Audience.service("tiktok"))
    assert (grant.secrets, grant.scopes) == (
        {"refresh_token": "rft.renewed"},
        ["user.info.basic", "comment.list", "comment.list.manage"],
    )


async def test_a_private_reply_sends_the_text_to_the_author_of_the_comment(client, tiktok_api):
    tiktok_api.answers = [answered({"message": {"message_id": "m-1"}})]

    assert await client.send_private_reply(ACCOUNT, COMMENT, "We sent you the price list.") == {
        "reply_id": "m-1"
    }

    [request] = tiktok_api.requests
    assert (request.method, str(request.url), request.headers["Access-Token"]) == (
        "POST",
        f"{API}/business/message/send/",
        TOKEN,
    )
    assert json.loads(request.content) == {
        "business_id": ACCOUNT,
        "direct_reply": {"reply_type": "COMMENT_REPLY", "comment_reply": {"comment_id": COMMENT}},
        "message_type": "TEXT",
        "text": {"body": "We sent you the price list."},
    }


async def test_a_public_reply_answers_the_comment_on_its_post(client, tiktok_api):
    tiktok_api.answers = [answered({"comment_id": "r-1", "video_id": POST})]

    assert await client.reply_to_comment(ACCOUNT, POST, COMMENT, "Look in your messages.") == {
        "reply_id": "r-1"
    }

    [request] = tiktok_api.requests
    assert (request.method, str(request.url), request.headers["Access-Token"]) == (
        "POST",
        f"{API}/business/comment/reply/create/",
        TOKEN,
    )
    assert json.loads(request.content) == {
        "business_id": ACCOUNT,
        "video_id": POST,
        "comment_id": COMMENT,
        "text": "Look in your messages.",
    }


async def test_a_refusal_in_an_answer_with_http_200_raises_the_reason_of_tiktok(
    tiktok, client, tiktok_api
):
    refusal = "The comment is older than 48 hours."
    tiktok_api.answers = [
        httpx.Response(200, json={"code": 40002, "message": refusal, "request_id": "r-2"})
    ]

    with pytest.raises(tiktok.TiktokError) as refused:
        await client.send_private_reply(ACCOUNT, COMMENT, "We sent you the price list.")

    assert str(refused.value) == (
        f"TikTok answered POST {API}/business/message/send/ with code 40002: {refusal}"
    )


def test_a_step_of_a_workflow_file_can_call_each_reply(tiktok, tmp_path):
    workflow_file = tmp_path / "answer-a-comment.yaml"
    workflow_file.write_text(WORKFLOW_FILE)

    check_manifests([workflow_file])
