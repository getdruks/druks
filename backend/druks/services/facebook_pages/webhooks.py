from datetime import UTC, datetime

from fastapi.responses import JSONResponse, Response

from druks.services.meta.webhooks import MessageEvent, MetaEvents

from .services import FacebookPages


class MessageReceived(MessageEvent):
    name = "facebook_pages.message_received"
    event_label = "Somebody comments on a post or writes a message to a Facebook Page"


class FacebookPagesEvents(MetaEvents):
    """Publishes each new comment on a post and each message of the Pages of the card."""

    provider = "facebook_pages"
    category = "events"
    service = FacebookPages
    # The client secret of the install is the secret of the Meta app.
    app_secret = "client_secret"

    async def on_page(self) -> Response:
        client = await FacebookPages.get_client()
        # One delivery can hold the entries of each Page of the Meta app.
        entries = [entry for entry in self.data["entry"] if entry["id"] in client.access_tokens]
        comments = [
            (entry["id"], change["value"])
            for entry in entries
            for change in entry.get("changes", [])
            if change["field"] == "feed"
            and change["value"]["item"] == "comment"
            and change["value"]["verb"] == "add"
            and "message" in change["value"]
        ]
        for account, comment in comments:
            direction, person = "in", comment["from"]["id"]

            if person == account:
                parent_id = comment.get("parent_id")

                if not parent_id or parent_id == comment["post_id"]:
                    continue
                parent = await client.get_comment(account, parent_id, fields="from")
                # Meta can hide the author's ID if the app lacks access to the profile.
                direction, person = "out", parent.get("from", {}).get("id")

                if not person or person == account:
                    continue

            await MessageReceived(
                conversation_key=f"facebook:{account}:{person}",
                message_id=comment["comment_id"],
                network="facebook",
                account=account,
                person=person,
                direction=direction,
                author_is_bot=direction == "out" and await client.has_sent(comment["comment_id"]),
                kind="comment",
                text=comment["message"],
                sent_at=datetime.fromtimestamp(comment["created_time"], UTC),
                live_post=f"facebook:{comment['post_id'].rpartition('_')[2]}",
                comment_id=comment["comment_id"],
            ).publish()
        await self.publish_messages(entries, "facebook", MessageReceived, client)
        return JSONResponse({"accepted": True})
