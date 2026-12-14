from collections.abc import AsyncIterable

import httpx

from druks.services.client import ServiceClient

from .exceptions import DeepgramError


class DeepgramClient(ServiceClient):
    """Deepgram's API, as one API key of a project. A transcription sends Deepgram's query
    parameters as they are, and returns Deepgram's answer as it is: the transcript, the words
    with their times, confidence and speakers, and Deepgram's ``request_id`` in ``metadata``.
    A transcription that runs again sends the recording again, and Deepgram charges for it
    again."""

    name = "Deepgram"
    error = DeepgramError
    # Deepgram stops a transcription after 10 minutes, or 20 minutes with Whisper, and then
    # answers HTTP 504.
    timeout = httpx.Timeout(1210.0, connect=5.0)

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}"
        self.headers = {"Authorization": f"Token {api_key}"}

    def get_error_message(self, response: httpx.Response) -> str:
        error = response.json()
        if "category" in error:
            # Deepgram answers some errors, such as for JSON that it cannot read, with a
            # category and details.
            reason = f"{error['category']}: {error['message']} {error['details']}"
        else:
            reason = f"{error['err_code']}: {error['err_msg']}"
        return f"{reason} (request ID {error['request_id']})"

    async def transcribe_url(self, url: str, params: dict | None = None) -> dict:
        """Deepgram's transcription of the recording that Deepgram fetches from ``url``:
        ``POST /v1/listen``. ``params`` are Deepgram's query parameters, such as
        ``{"model": "nova-3", "language": "en", "punctuate": True, "diarize_model": "latest"}``."""
        return await self.request("POST", "/v1/listen", params=params, json={"url": url})

    async def transcribe_file(
        self, content: bytes | AsyncIterable[bytes], params: dict | None = None
    ) -> dict:
        """Deepgram's transcription of the recording ``content``, its bytes or an async
        iterable of its bytes, which the client streams: ``POST /v1/listen``. ``params`` are
        Deepgram's query parameters, as for ``transcribe_url``."""
        # Deepgram finds the format of a recording in its bytes, and reads a body as the JSON
        # of a URL only with the type application/json.
        return await self.request(
            "POST",
            "/v1/listen",
            params=params,
            headers={"Content-Type": "application/octet-stream"},
            content=content,
        )
