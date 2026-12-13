from urllib.parse import quote

import httpx

from druks.services.client import ServiceClient

from .exceptions import ReplicateError


class ReplicateClient(ServiceClient):
    """Replicate's API, as one API token. Each call sends Replicate's JSON as it is, and
    returns Replicate's answer, a prediction. The client names a prediction by its id, and
    follows no URL of an answer, so the token goes only to the host of the card."""

    name = "Replicate"
    error = ReplicateError

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}/v1"
        self.headers = {"Authorization": f"Bearer {api_key}"}

    def get_error_message(self, response: httpx.Response) -> str:
        return response.json()["detail"]

    async def create_prediction(self, version: str, model_input: dict) -> dict:
        """Start the model ``version`` on ``model_input``, and return the prediction at once,
        before the model runs: ``POST /v1/predictions``. ``version`` is ``owner/name`` for an
        official model, and ``owner/name:version_id`` or the ``version_id`` alone for each
        other model. ``model_input`` is the input of the model, such as
        ``{"prompt": "A lighthouse at dawn"}``. A create that runs again starts a second
        prediction."""
        return await self.request(
            "POST", "/predictions", json={"version": version, "input": model_input}
        )

    async def get_prediction(self, prediction_id: str) -> dict:
        """The prediction ``prediction_id``, with its status and its output:
        ``GET /v1/predictions/{prediction_id}``."""
        return await self.request("GET", f"/predictions/{quote(prediction_id, safe='')}")

    async def cancel_prediction(self, prediction_id: str) -> dict:
        """Cancel the prediction ``prediction_id``, and return it:
        ``POST /v1/predictions/{prediction_id}/cancel``. Replicate cancels a prediction that
        is running."""
        return await self.request("POST", f"/predictions/{quote(prediction_id, safe='')}/cancel")
