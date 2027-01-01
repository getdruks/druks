"""The webhooks of the apps in the app server: the answer to each question of core about a
delivery."""

import base64
from datetime import timedelta
from functools import cache

from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from druks import registry
from druks.api.dependencies import SessionDep, commit_before_response
from druks.api.errors import add_error_handlers
from druks.apps import App
from druks.durable.engine import step_session
from druks.exceptions import PermissionDenied
from druks.settings import get_settings
from druks.webhooks import Webhook
from druks.webhooks.constants import DELIVERY_SEEN_SECONDS

from . import calls, schemas
from .api import dump_headers, send_to_api
from .models import Receipt


async def answer_webhook(request: schemas.WebhookRequest) -> dict:
    """The answer of a webhook to one question of core. ``is_handled`` says that the handler
    ran and its writes are saved. A repeat of such a call gets the same answer, with the
    actions that remain."""
    webhook_call = calls.WebhookCall.from_request(request)
    saved_answer = await _get_saved_answer(request.id)
    if not saved_answer:
        answer = await send_to_api(get_webhook_api(), request, webhook_call)
        # Of two calls for one delivery that run together, one saves its answer.
        saved_answer = await _get_saved_answer(request.id)
        if not saved_answer:
            return answer | {"is_handled": False}
    return saved_answer | {"is_handled": True, "actions": await webhook_call.list_actions()}


async def _get_saved_answer(request_id: str) -> dict | None:
    async with step_session() as session:
        if receipt := await Receipt.get_for_request(session, request_id):
            return receipt.result


@cache
def get_webhook_api() -> FastAPI:
    """One route that answers for each webhook of the apps."""
    api = FastAPI(
        openapi_url=None, dependencies=[Depends(commit_before_response, scope="function")]
    )
    add_error_handlers(api)
    api.add_api_route("/{path:path}", _run_webhook, methods=["GET", "POST"])
    return api


async def _run_webhook(http_request: Request, session: SessionDep) -> Response:
    request = calls.current_route_call.get().request
    webhook = registry.webhook_registry.get(request.webhook)(
        http_request, request.path_values, get_settings()
    )
    webhook.raw_body = request.body
    match request.asks:
        case "address_check":
            return await webhook.respond_to_check()
        case "delivery":
            return JSONResponse(await _identify_delivery(webhook, is_managed=request.is_managed))
    # The check can keep what it found on the webhook, such as the connection of the sender,
    # and each question of core gets a webhook of its own.
    if not (request.is_managed or await webhook.request_is_authentic()):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "The webhook signature is not correct.")
    if request.asks == "duplicate":
        return await webhook.on_duplicate()
    try:
        response = await webhook._handle()
    except PermissionDenied as error:
        await session.rollback()
        response = webhook._refuse(error)
    # ast-grep-ignore: rule-3 -- a handler can return any value, and FastAPI makes it JSON.
    if not isinstance(response, Response):
        response = JSONResponse(jsonable_encoder(response))
    if request.delivery.key:
        saved_answer = {
            "status": response.status_code,
            "headers": dump_headers(response.raw_headers),
            "body": base64.b64encode(response.body).decode(),
        }
        # It commits with the writes of the handler, so a second call repeats none of them.
        session.add(
            Receipt.make_for_request(
                request.id,
                name="webhook",
                result=saved_answer,
                lifetime=timedelta(seconds=DELIVERY_SEEN_SECONDS),
            )
        )
    return response


async def _identify_delivery(webhook: Webhook, *, is_managed: bool) -> dict:
    """What core needs before it claims the delivery."""
    try:
        is_authentic = is_managed or await webhook.request_is_authentic()
    except HTTPException as error:
        return {
            "refusal": {
                "status_code": error.status_code,
                "detail": error.detail,
                "headers": error.headers,
            }
        }
    if is_authentic:
        return {
            "is_authentic": True,
            "key": webhook.get_delivery_key(),
            "actor_id": webhook.get_actor_id(),
        }
    return {"is_authentic": False}


def describe_webhooks(app: type[App]) -> list[dict]:
    """The webhooks in the package of ``app``. Those of a service of Druks stay in web."""
    return [
        {"name": name, "provider": webhook.provider, "path": webhook.path}
        for name, webhook in registry.webhook_registry._items.items()
        if name.startswith(f"{app.package}.")
    ]
