import time
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from druks.services.microsoft import MicrosoftClient, MicrosoftError

# How many new mails one poll gives. The next poll gives the rest.
POLL_MAILS = 50
# A watcher stops its call after 60 seconds, and the run keeps the old position. A poll asks
# for no page after 40 seconds, so the request under way has 20 seconds to end.
POLL_SECONDS = 40
# A mail can come into a folder some time after Graph received it, and the clock of Graph
# can differ from the clock of Druks. So a round can list a mail that Graph received
# shortly before the round before it started, and the mail is still new.
OVERLAP = timedelta(minutes=5)


class OutlookMailClient(MicrosoftClient):
    """The mail calls of Microsoft Graph. Each call but ``list_new_messages`` sends Graph's
    JSON as it is, and returns Graph's answer. Nothing sends mail but ``send_draft``."""

    calls = ("list_new_messages",)

    async def list_messages(self, folder: str, params: dict | None = None) -> dict:
        """One page of the messages of ``folder``: its id, or a name that Graph knows, such
        as ``inbox``. ``params`` are Graph's query parameters, such as ``{"$top": 25}``."""
        return await self.request(
            "GET", f"/v1.0/me/mailFolders/{quote(folder, safe='')}/messages", params=params
        )

    async def list_message_changes(self, folder: str, params: dict | None = None) -> dict:
        """The first page of Graph's delta of the messages of ``folder``. ``params`` are
        Graph's query parameters, such as ``{"changeType": "created"}``. A page ends with the
        ``@odata.nextLink`` of the next page, or with the ``@odata.deltaLink`` of the changes
        after it. ``get_next_page`` reads both."""
        return await self.request(
            "GET", f"/v1.0/me/mailFolders/{quote(folder, safe='')}/messages/delta", params=params
        )

    async def list_new_messages(
        self, position: dict | None, *, folder: str = "Inbox"
    ) -> tuple[dict, list[dict]]:
        """The position to go on from, and the mails that arrived in ``folder`` after
        ``position``. A mail holds the ``message_id``, the ``conversation_id``, the address of
        the ``sender`` in lower case, the ``subject`` and the ``snippet`` of a message. With
        no position, the call starts from now and gives no mail. It reads pages of the delta
        of the folder until it has ``POLL_MAILS`` mails or reads for ``POLL_SECONDS``, and the
        next position gives the rest. When Graph no longer has the position, the call goes on
        from now.

        Graph lists the read flag of a mail as the mail, and it can list a mail again. So a
        mail is new when Graph received it at or after ``since``, and no round listed it
        before. A position holds the ``link`` to read next, ``since``, the time ``started``
        when the round of the link started, and in ``arrivals`` the time when Graph received
        each mail from ``since`` on that a round listed. A round reads the
        pages from one deltaLink to the next. When it ends, ``since`` moves to the time when
        it started, less ``OVERLAP``, and ``arrivals`` forgets the mails before it."""
        if not position:
            now = datetime.now(UTC).replace(microsecond=0)
            page = await self.list_message_changes(
                folder,
                {
                    "changeType": "created",
                    "$select": "receivedDateTime,conversationId,from,subject,bodyPreview",
                    "$filter": f"receivedDateTime ge {now:%Y-%m-%dT%H:%M:%SZ}",
                },
            )
            # This round lists the mail that Graph received in the second of now, before the
            # position. A later round can list such a mail again, and it is not new.
            arrivals = {}
            while True:
                arrivals |= {
                    message["id"]: message["receivedDateTime"]
                    for message in page["value"]
                    if "receivedDateTime" in message
                }
                if "@odata.deltaLink" in page:
                    return {
                        "link": page["@odata.deltaLink"],
                        "since": now.isoformat(),
                        "started": now.isoformat(),
                        "arrivals": arrivals,
                    }, []
                page = await self.get_next_page(page["@odata.nextLink"])
        stop_at = time.monotonic() + POLL_SECONDS
        since = datetime.fromisoformat(position["since"])
        link = position["link"]
        # The call changes a copy. When it fails, the next try gets the position as it was.
        arrivals = dict(position["arrivals"])
        mails = []
        while True:
            try:
                page = await self.get_next_page(link)
            except MicrosoftError as error:
                # Graph resets a delta with 410. For a position that it no longer keeps, it
                # answers SyncStateNotFound, which its docs spell syncStateNotFound.
                if error.status_code != 410 and error.code.lower() != "syncstatenotfound":
                    raise
                position, _ = await self.list_new_messages(None, folder=folder)
                return position, mails
            for message in page["value"]:
                received = message.get("receivedDateTime")
                # Despite changeType, Graph lists a deletion with no time of arrival.
                if (
                    received
                    and datetime.fromisoformat(received) >= since
                    and message["id"] not in arrivals
                ):
                    arrivals[message["id"]] = received
                    sender = message.get("from") and message["from"]["emailAddress"].get("address")
                    mails.append(
                        {
                            "message_id": message["id"],
                            "conversation_id": message.get("conversationId"),
                            "sender": sender.lower() if sender and "@" in sender else None,
                            "subject": message.get("subject"),
                            "snippet": message.get("bodyPreview"),
                        }
                    )
            if "@odata.deltaLink" in page:
                # Each mail of the next round came into the folder after this round started.
                since = max(since, datetime.fromisoformat(position["started"]) - OVERLAP)
                return {
                    "link": page["@odata.deltaLink"],
                    "since": since.isoformat(),
                    "started": datetime.now(UTC).isoformat(),
                    "arrivals": {
                        message_id: received
                        for message_id, received in arrivals.items()
                        if datetime.fromisoformat(received) >= since
                    },
                }, mails
            link = page["@odata.nextLink"]
            if len(mails) >= POLL_MAILS or time.monotonic() >= stop_at:
                return {**position, "link": link, "arrivals": arrivals}, mails

    async def get_message(self, message_id: str) -> dict:
        return await self.request("GET", f"/v1.0/me/messages/{quote(message_id, safe='')}")

    async def create_reply(self, message_id: str, body: dict) -> dict:
        """Make a draft that answers the sender of ``message_id``, and return it. It sends
        nothing."""
        return await self.request(
            "POST", f"/v1.0/me/messages/{quote(message_id, safe='')}/createReply", json=body
        )

    async def send_draft(self, draft_id: str) -> dict:
        return await self.request("POST", f"/v1.0/me/messages/{quote(draft_id, safe='')}/send")
