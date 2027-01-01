"""The signature of each message between core and the app server."""

import hashlib
import hmac
import time

from starlette import types
from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import Request
from starlette.responses import JSONResponse

PROTOCOL = "2"
PROTOCOL_HEADER = "Druks-Protocol"
SIGNATURE_HEADER = "Druks-Signature"
HEALTH_PATH = "/_druks/health"
MAX_AGE_SECONDS = 5 * 60


def _get_digest(secret: bytes, signed_at: str, method: str, path: str, body: bytes) -> str:
    message = f"{signed_at}\n{method}\n{path}\n".encode() + body
    return hmac.new(secret, message, hashlib.sha256).hexdigest()


def sign(secret: bytes, method: str, path: str, body: bytes) -> str:
    """The ``Druks-Signature`` of a message that leaves now. ``path`` is the path as the
    request sends it, with its percent-encoding. A response signs the method and the path
    of its request."""
    signed_at = str(int(time.time()))
    return f"t={signed_at},s={_get_digest(secret, signed_at, method, path, body)}"


def is_valid_signature(signature: str, secret: bytes, method: str, path: str, body: bytes) -> bool:
    """Whether ``signature`` is the signature of this message, from the last five minutes."""
    fields = dict(field.partition("=")[::2] for field in signature.split(","))
    signed_at = fields.get("t", "")
    expected = _get_digest(secret, signed_at, method, path, body)
    # The time is text of the caller until the digest proves it.
    return (
        hmac.compare_digest(fields.get("s", "").encode(), expected.encode())
        and abs(time.time() - int(signed_at)) <= MAX_AGE_SECONDS
    )


class SignatureMiddleware:
    """Let only the requests of core through, and sign each answer to them. An answer to
    any other request has no signature: a caller could send a signed answer back as a
    request of core, because both sign the same parts."""

    def __init__(self, app: types.ASGIApp, secret: bytes) -> None:
        self.app = app
        self.secret = secret

    async def __call__(self, scope: types.Scope, receive: types.Receive, send: types.Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        method = scope["method"]
        path = scope["raw_path"].decode("ascii")
        headers = Headers(scope=scope)
        signature = headers.get(SIGNATURE_HEADER)
        body = await Request(scope, receive).body()

        refusal = None
        if not signature and (method, path) == ("GET", HEALTH_PATH):
            # drukbox asks for the health with no signature, and takes only 200 as ready.
            refusal = JSONResponse({})
        elif not signature:
            refusal = JSONResponse({"detail": "The request has no signature."}, 401)
        elif headers.get(PROTOCOL_HEADER) != PROTOCOL:
            refusal = JSONResponse({"detail": f"The app server speaks protocol {PROTOCOL}."}, 400)
        elif not is_valid_signature(signature, self.secret, method, path, body):
            refusal = JSONResponse({"detail": "The signature is wrong or too old."}, 401)
        if refusal:
            refusal.headers[PROTOCOL_HEADER] = PROTOCOL
            await refusal(scope, receive, send)
            return

        is_body_read = False

        async def receive_again() -> types.Message:
            nonlocal is_body_read
            if is_body_read:
                return await receive()
            is_body_read = True
            return {"type": "http.request", "body": body, "more_body": False}

        start: types.Message = {}
        chunks = []

        async def send_signed(message: types.Message) -> None:
            nonlocal start
            if message["type"] == "http.response.start":
                start = message
                return
            chunks.append(message.get("body", b""))
            if message.get("more_body"):
                return
            answer = b"".join(chunks)
            signed = MutableHeaders(scope=start)
            signed[PROTOCOL_HEADER] = PROTOCOL
            signed[SIGNATURE_HEADER] = sign(self.secret, method, path, answer)
            await send(start)
            await send({"type": "http.response.body", "body": answer})

        await self.app(scope, receive_again, send_signed)
