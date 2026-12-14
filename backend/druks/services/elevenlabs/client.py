from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import quote

import httpx

from druks.services.client import ServiceClient

from .exceptions import ElevenlabsError

# The most voices that ElevenLabs gives in one page of a list.
PAGE_SIZE = 100


class ElevenlabsClient(ServiceClient):
    """ElevenLabs' API for one workspace key. Speech calls return audio and a request ID."""

    name = "ElevenLabs"
    error = ElevenlabsError

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}"
        self.headers = {"xi-api-key": api_key}

    def get_error_message(self, response: httpx.Response) -> str:
        detail = response.json()["detail"]
        if isinstance(detail, list):
            # Validation messages can include the text that the caller submitted.
            fields = []
            for error in detail:
                match error:
                    case {"type": str(kind), "loc": list(location)}:
                        fields.append(f"{'.'.join(map(str, location))}: {kind}")
            return ", ".join(fields) or response.reason_phrase
        return f"{detail.get('code') or detail['status']}: {detail['message']}"

    def get_error(self, response: httpx.Response, message: str) -> ElevenlabsError:
        code = ""
        request_id = response.headers.get("request-id", "")
        try:
            detail = response.json()["detail"]
        except (ValueError, KeyError):
            detail = {}
        if isinstance(detail, dict):
            code = detail.get("code") or detail.get("status", "")
            request_id = detail.get("request_id") or request_id
        return ElevenlabsError(
            message, status_code=response.status_code, code=code, request_id=request_id
        )

    async def list_voices(self, params: dict | None = None) -> list[dict]:
        """The voices of each page of the list that ``params``, ElevenLabs' query parameters,
        find, such as ``{"voice_type": "personal"}``: ``GET /v2/voices``. Each voice holds the
        ``voice_id`` that ``create_speech`` takes. The call follows ``next_page_token`` while
        ``has_more`` is true. It asks for no ``total_count``, which slows ElevenLabs' answer."""
        params = {**(params or {}), "page_size": PAGE_SIZE, "include_total_count": False}
        page = await self.request("GET", "/v2/voices", params=params)
        voices = page["voices"]
        while page["has_more"]:
            params = {**params, "next_page_token": page["next_page_token"]}
            page = await self.request("GET", "/v2/voices", params=params)
            voices += page["voices"]
        return voices

    async def list_models(self) -> list[dict]:
        """The models of ElevenLabs: ``GET /v1/models``. A model that makes speech has
        ``can_do_text_to_speech``, and takes at most ``maximum_text_length_per_request``
        characters in one request."""
        return await self.request("GET", "/v1/models")

    async def create_speech(
        self,
        voice_id: str,
        text: str,
        options: dict | None = None,
        *,
        model_id: str,
        output_format: str,
    ) -> dict:
        """The audio of ``text`` in the voice ``voice_id``, from the model ``model_id``, in
        ``output_format``, such as ``"mp3_44100_128"``: ``POST /v1/text-to-speech/{voice_id}``.
        ``options`` holds the other fields of ElevenLabs' body, such as ``voice_settings``.
        The answer holds the bytes of the audio in ``audio``, and the ``request_id`` that
        ElevenLabs gave the request. ElevenLabs takes no idempotency key: a call that runs
        again makes the audio again, and spends credits again."""
        response = await self.send(
            "POST",
            f"/v1/text-to-speech/{quote(voice_id, safe='')}",
            params={"output_format": output_format},
            json={**(options or {}), "text": text, "model_id": model_id},
        )
        # A missing header must not lose audio that ElevenLabs has charged for.
        return {"audio": response.content, "request_id": response.headers.get("request-id", "")}

    @asynccontextmanager
    async def stream_speech(
        self,
        voice_id: str,
        text: str,
        options: dict | None = None,
        *,
        model_id: str,
        output_format: str,
    ) -> AsyncIterator[tuple[str, AsyncIterator[bytes]]]:
        """The request ID and audio chunks of one generation. Read them inside the block."""
        async with self.stream(
            "POST",
            f"/v1/text-to-speech/{quote(voice_id, safe='')}/stream",
            params={"output_format": output_format},
            json={**(options or {}), "text": text, "model_id": model_id},
        ) as response:
            yield response.headers.get("request-id", ""), response.aiter_bytes()
