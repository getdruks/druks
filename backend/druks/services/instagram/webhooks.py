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
            if change["field"] == "comments" and "text" in change["value"]
        ]
        for account, comment in comments:
            direction, person = "in", comment["from"]["id"]

            if person == account:
                if not (parent_id := comment.get("parent_id")):
                    continue
                parent = await client.get_comment(account, parent_id, fields="from")
                direction, person = "out", parent["from"]["id"]

                if person == account:
                    continue

            # The notification of a comment has no time of the comment.
            written = await client.get_comment(account, comment["id"], fields="timestamp")
            await MessageReceived(
                conversation_key=f"instagram:{account}:{person}",
                message_id=comment["id"],
                network="instagram",
                account=account,
                person=person,
                direction=direction,
                author_is_bot=direction == "out" and await client.has_sent(comment["id"]),
                kind="comment",
                text=comment["text"],
                sent_at=datetime.fromisoformat(written["timestamp"]).astimezone(UTC),
                live_post=client.get_live_post_key(comment["media"]["id"]),
                comment_id=comment["id"],
            ).publish()
        await self.publish_messages(entries, "instagram", MessageReceived, client)
        return JSONResponse({"accepted": True})
