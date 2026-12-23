import hashlib
import json
import time
from datetime import UTC, datetime
from functools import cached_property

from fastapi import HTTPException, status
from fastapi.responses import JSONResponse, Response

from druks.services import ServiceNotConnectedError
from druks.webhooks import Webhook, WebhookEvent, verify_hmac_sha256

from .services import Tiktok

# TikTok leaves the age that a signature can have to the receiver.
SIGNATURE_TOLERANCE_SECONDS = 300


class CommentReceived(WebhookEvent):
    name = "tiktok.comment_received"
    event_label = "Somebody comments on a post of the account in TikTok"
    conversation_key: str
    message_id: str
    network: str
    account: str
    person: str
    direction: str
    author_is_bot: bool
    kind: str
    text: str
    sent_at: datetime
    live_post: str
    post_id: str
    comment_id: str


class HighIntentCommentReceived(WebhookEvent):
    name = "tiktok.high_intent_comment_received"
    event_label = "TikTok marks a comment on a post of the account as high intent"
    conversation_key: str
    message_id: str
    network: str
    account: str
    person: str
    direction: str
    kind: str
    text: str
    sent_at: datetime
    comment_id: str


class TiktokEvents(Webhook):
    provider = "tiktok"
    category = "events"

    async def request_is_authentic(self) -> bool:
        header = self.request.headers.get("tiktok-signature", "")
        signed = {
            key: value for key, _, value in (part.partition("=") for part in header.split(","))
        }
        verify_hmac_sha256(
            f"{signed.get('t', '')}.".encode() + self.raw_body,
            signed.get("s"),
            await self.get_client_secret(),
            prefix="",
        )
        if time.time() - int(signed["t"]) > SIGNATURE_TOLERANCE_SECONDS:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                f"TikTok signed the delivery more than {SIGNATURE_TOLERANCE_SECONDS} seconds "
                "ago. Make sure that the clock of Druks is right.",
            )
        return True

    def get_delivery_key(self) -> str:
        event = "\n".join([self.data["user_openid"], self.data["event"], self.data["content"]])
        return hashlib.sha256(event.encode()).hexdigest()

    def get_action(self) -> str:
        return self.data["event"].replace(".", "_")

    @cached_property
    def content(self) -> dict:
        """The fields of the event, which TikTok sends as JSON in a text."""
        return json.loads(self.data["content"])

    async def on_comment_update(self) -> Response:
        """Publish each new comment that another person writes. Publish the account's
        reply to that comment in the conversation of that person.

        TikTok gives the author an ID that differs from the account ID. Druks reads
        the comment to find out if the account wrote it."""
        if self.content["comment_action"] != "insert" or not await self.is_of_the_card():
            return JSONResponse({"accepted": True})
        account = self.data["user_openid"]
        comment_id, post_id = str(self.content["comment_id"]), str(self.content["video_id"])
        client = await Tiktok.get_client()
        comment = await client.get_comment(account, post_id, comment_id)

        if not comment:
            # TikTok lists no comment that its author deleted.
            self.log_ignored(
                event="comment.update", reason="CommentNotFound", comment_id=comment_id
            )
            return JSONResponse({"accepted": True})

        if comment["owner"]:
            if not (parent_id := self.content.get("parent_comment_id")):
                return JSONResponse({"accepted": True})
            parent = await client.get_comment(account, post_id, str(parent_id))

            if not parent or parent["owner"]:
                return JSONResponse({"accepted": True})
            direction, person = "out", parent["unique_identifier"]
        else:
            direction, person = "in", self.content["unique_identifier"]

        await CommentReceived(
            conversation_key=f"tiktok:{account}:{person}",
            message_id=comment_id,
            network="tiktok",
            account=account,
            person=person,
            direction=direction,
            author_is_bot=direction == "out" and await client.has_sent(comment_id),
            kind="comment",
            text=self.content["text"],
            sent_at=datetime.fromtimestamp(self.content["timestamp"] / 1000, UTC),
            live_post=f"tiktok:{post_id}",
            post_id=post_id,
            comment_id=comment_id,
        ).publish()
        return JSONResponse({"accepted": True})

    async def on_im_receive_high_intent_comment(self) -> Response:
        """Publish a comment of another person that TikTok marks as high intent. Only such a
        comment takes a private reply. The event of TikTok names no post."""
        account, person = self.data["user_openid"], self.content["unique_identifier"]
        if self.content["from_user"]["id"] != account and await self.is_of_the_card():
            await HighIntentCommentReceived(
                conversation_key=f"tiktok:{account}:{person}",
                message_id=str(self.content["comment_id"]),
                network="tiktok",
                account=account,
                person=person,
                direction="in",
                kind="comment",
                text=self.content["comment_text"],
                sent_at=datetime.fromtimestamp(self.content["timestamp"] / 1000, UTC),
                comment_id=str(self.content["comment_id"]),
            ).publish()
        return JSONResponse({"accepted": True})

    async def is_of_the_card(self) -> bool:
        """Whether the event is about the account of the card. TikTok sends the events of
        each account that approved the app."""
        return self.data["user_openid"] == (await Tiktok.get()).identity["business_id"]

    async def get_client_secret(self) -> str:
        try:
            return (await Tiktok.get()).secrets["client_secret"]
        except ServiceNotConnectedError as error:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(error)) from error
