from urllib.parse import quote

import httpx

from druks.services.client import ServiceClient

from .exceptions import FalError


def request_path(model_id: str, request_id: str) -> str:
    """The path of the request ``request_id`` of the model ``model_id``. fal keeps a request
    under the owner and the app of its model alone, such as ``fal-ai/flux`` for
    ``fal-ai/flux/dev``, and answers HTTP 405 to a path with the endpoint path of the model."""
    owner, app, *_ = model_id.split("/")
    app_path = f"/{quote(owner, safe='')}/{quote(app, safe='')}"
    return f"{app_path}/requests/{quote(request_id, safe='')}"


class FalClient(ServiceClient):
    """fal's API, as one API key. Each call sends fal's JSON as it is, and returns fal's
    answer. A call names a request by its model ID and its request ID. It follows no URL of an
    answer, so the key goes to no host that fal names."""

    name = "fal"
    error = FalError

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}"
        self.headers = {"Authorization": f"Key {api_key}"}

    def get_error_message(self, response: httpx.Response) -> str:
        error = response.json()
        if not isinstance(error, dict):
            return response.reason_phrase

        # A model can echo the prompt or a signed URL in both input and msg.
        match error:
            case {"detail": list(details)}:
                fields = []
                for detail in details:
                    match detail:
                        case {"type": str(kind), "loc": list(location)}:
                            fields.append(f"{'.'.join(map(str, location))}: {kind}")
                        case {"type": str(kind)}:
                            fields.append(kind)
                reason = ", ".join(fields) or response.reason_phrase
            case {"error": {"type": str(kind)}} | {"error_type": str(kind)}:
                reason = kind
            case {"status": str(status)}:
                reason = status
            case _:
                reason = response.reason_phrase
        request_id = error.get("request_id") or response.headers.get("x-fal-request-id")
        return f"{reason} (request {request_id})" if request_id else reason

    async def submit_request(self, model_id: str, model_input: dict) -> dict:
        """Put a request of the model ``model_id`` on ``model_input`` in fal's queue, and return
        it at once, with its ``request_id``, before the model runs: ``POST /{model_id}``.
        ``model_id`` is the ID of the model, with its endpoint path, such as
        ``fal-ai/flux/dev``. ``model_input`` is the input of the model, such as
        ``{"prompt": "A lighthouse at dawn"}``. fal takes no idempotency key, so a submit that
        runs again queues a second request."""
        return await self.request("POST", f"/{quote(model_id, safe='/')}", json=model_input)

    async def get_request_status(
        self, model_id: str, request_id: str, *, logs: bool = False
    ) -> dict:
        """The status of the request ``request_id`` of ``model_id``, ``IN_QUEUE``,
        ``IN_PROGRESS`` or ``COMPLETED``, with the ``error`` of a request that failed:
        ``GET /{owner}/{app}/requests/{request_id}/status``. With ``logs``, the status holds
        the logs of the runner, which fal gives only to the owner of the model."""
        return await self.request(
            "GET", f"{request_path(model_id, request_id)}/status", params={"logs": int(logs)}
        )

    async def get_request_result(self, model_id: str, request_id: str) -> dict:
        """The output of the request ``request_id`` of ``model_id``, once it is ``COMPLETED``:
        ``GET /{owner}/{app}/requests/{request_id}``. A request that failed or that a cancel
        stopped raises FalError, and so does a result that fal no longer keeps."""
        return await self.request("GET", request_path(model_id, request_id))

    async def cancel_request(self, model_id: str, request_id: str) -> dict:
        """Cancel the request ``request_id`` of ``model_id``:
        ``PUT /{owner}/{app}/requests/{request_id}/cancel``. fal answers ``{"status": "OK"}``
        when it removed the request from the queue, and ``{"status": "CANCELLATION_REQUESTED"}``
        when the request runs and can still complete. A request that has ended raises FalError
        with HTTP 400 and ``ALREADY_COMPLETED``."""
        return await self.request("PUT", f"{request_path(model_id, request_id)}/cancel")
