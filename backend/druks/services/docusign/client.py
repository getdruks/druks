from urllib.parse import quote

import httpx

from druks.services.client import ServiceClient

from .exceptions import DocusignError


def envelope_path(envelope_id: str) -> str:
    """The API path of the envelope ``envelope_id`` in the account."""
    return f"/envelopes/{quote(envelope_id, safe='')}"


class DocusignClient(ServiceClient):
    """Docusign's API at ``url``, as the user of one sign-in: the account server, or the
    eSignature REST API of one account. Each call sends Docusign's JSON as it is, and returns
    Docusign's answer."""

    name = "Docusign"
    error = DocusignError

    def __init__(self, url: str, access_token: str) -> None:
        self.url = url
        self.headers = {"Authorization": f"Bearer {access_token}"}

    def get_error_message(self, response: httpx.Response) -> str:
        error = response.json()
        return f"{error['errorCode']}: {error['message']}"

    async def create_envelope(self, envelope: dict, *, transaction_id: str) -> dict:
        """Create ``envelope`` as a draft, and return Docusign's answer, which holds its
        ``envelopeId``: ``POST /envelopes``. The envelope names its documents, recipients and
        tabs, or a template and its roles. The client sends it with the status ``created``, so
        Docusign sends it to nobody until ``send_envelope``.

        Docusign keeps ``transaction_id`` on the envelope for seven days. The client first lists
        the envelopes with it, ``GET /envelopes?transaction_ids=``, and returns the one that it
        finds without creating another. So a create that runs again in those days, after an
        uncertain result, returns the first draft."""
        found = await self.request("GET", "/envelopes", params={"transaction_ids": transaction_id})
        # Docusign leaves envelopes out of a list that finds none.
        if envelopes := found.get("envelopes"):
            return envelopes[0]
        body = {**envelope, "status": "created", "transactionId": transaction_id}
        return await self.request("POST", "/envelopes", json=body)

    async def send_envelope(self, envelope_id: str) -> dict:
        """Send the draft envelope ``envelope_id`` to its recipients:
        ``PUT /envelopes/{envelopeId}`` with the status ``sent``. The client first reads the
        envelope, and returns it as it is when it is no longer a draft, so a send that runs
        again after an uncertain result does not send it again."""
        envelope = await self.get_envelope(envelope_id)
        if envelope["status"] != "created":
            return envelope
        return await self.request("PUT", envelope_path(envelope_id), json={"status": "sent"})

    async def get_envelope(self, envelope_id: str) -> dict:
        """The envelope, with the ``status`` that Docusign gives it:
        ``GET /envelopes/{envelopeId}``."""
        return await self.request("GET", envelope_path(envelope_id))

    async def read_document(self, envelope_id: str, document_id: str = "combined") -> bytes:
        """The file of the document ``document_id`` of the envelope:
        ``GET /envelopes/{envelopeId}/documents/{documentId}``. With ``combined``, Docusign
        gives each document of the envelope in one PDF."""
        path = f"{envelope_path(envelope_id)}/documents/{quote(document_id, safe='')}"
        return (await self.send("GET", path)).content
