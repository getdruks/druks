from datetime import UTC, datetime

from fastapi.responses import JSONResponse, Response

from druks.services.meta.webhooks import MessageEvent, MetaEvents

from .services import Instagram


class MessageReceived(MessageEvent):
    name = "instagram.message_received"
    event_label = "Somebody comments on a post or writes a message in Instagram"


class InstagramEvents(MetaEvents):
    """Publishes each comment and each message of the Instagram accounts of the card."""

    provider = "instagram"
    category = "events"
    service = Instagram
    # The client secret of the install is the secret of the Meta app.
    app_secret = "client_secret"

    async def on_instagram(self) -> Response:
        client = await Instagram.get_client()
        # One delivery can hold the entries of each account of the Meta app.
        entries = [entry for entry in self.data["entry"] if entry["id"] in client.access_tokens]
        comments = [
            (entry["id"], change["value"])
            for entry in entries
            for change in entry.get("changes", [])
            if change["field"] == "comments"
        ]
        for account, comment in comments:
            person = comment["from"]["id"]
            # Meta leaves out the text of a comment with no text, such as a GIF alone.
            if "text" in comment and person != account:
                # The notification of a comment has no time of the comment.
                written = await client.get_comment(account, comment["id"])
                await MessageReceived(
                    conversation_key=f"instagram:{account}:{person}",
                    message_id=comment["id"],
                    network="instagram",
                    account=account,
                    person=person,
                    direction="in",
                    kind="comment",
                    text=comment["text"],
                    sent_at=datetime.fromisoformat(written["timestamp"]).astimezone(UTC),
                    live_post=f"instagram:{comment['media']['id']}",
                    comment_id=comment["id"],
                ).publish()
        await self.publish_messages(entries, "instagram", MessageReceived)
        return JSONResponse({"accepted": True})
