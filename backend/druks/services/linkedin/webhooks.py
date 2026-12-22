import hashlib
import hmac
import uuid
from datetime import UTC, datetime

from fastapi import HTTPException, status
from fastapi.responses import JSONResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from druks.services import ServiceNotConnectedError
from druks.webhooks import Webhook, WebhookEvent, verify_hmac_sha256
from druks.webhooks.deliveries import mark_delivery, release_delivery

from .client import LinkedinClient
from .exceptions import LinkedinError
from .services import Linkedin


class CommentReceived(WebhookEvent):
    name = "linkedin.comment_received"
    event_label = "Somebody comments on a post of the Page in LinkedIn"
    conversation_key: str
    message_id: str
    network: str
    account: str
    person: str
    direction: str
    kind: str
    text: str
    sent_at: datetime
    live_post: str
    comment_id: str


class LinkedinEvents(Webhook):
    provider = "linkedin"
    category = "events"

    async def respond(self, session: AsyncSession) -> Response:
        # LinkedIn can send a notification again in another delivery, so the handler claims
        # each notification, not the delivery. A delivery that fails, in its handler or its
        # commit, releases them, so that the retry of LinkedIn publishes its comments.
        self.claimed_notifications: list[str] = []
        try:
            return await super().respond(session)
        except BaseException:
            for notification_id in self.claimed_notifications:
                await release_delivery(self.provider, notification_id)
            raise

    async def respond_to_check(self) -> Response:
        challenge = self.request.query_params.get("challengeCode", "")
        try:
            uuid.UUID(challenge)
        except ValueError as error:
            # A check that signed any string would sign "hmacsha256=" and a forged body.
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, "The challengeCode is not a UUID."
            ) from error
        return JSONResponse(
            {
                "challengeCode": challenge,
                "challengeResponse": hmac.new(
                    (await self.get_client_secret()).encode(), challenge.encode(), hashlib.sha256
                ).hexdigest(),
            }
        )

    async def request_is_authentic(self) -> bool:
        verify_hmac_sha256(
            b"hmacsha256=" + self.raw_body,
            self.request.headers.get("x-li-signature"),
            await self.get_client_secret(),
            prefix="",
        )
        return True

    def get_action(self) -> str:
        return self.data["type"].lower()

    async def on_organization_social_action_notifications(self) -> Response:
        client = await Linkedin.get_client()
        account = client.organization.rpartition(":")[2]
        notifications = [
            notification
            for notification in self.data.get("notifications", [])
            if notification["action"] in ("COMMENT", "ADMIN_COMMENT")
            and notification["organizationalEntity"] == client.organization
        ]
        for notification in notifications:
            notification_id = str(notification["notificationId"])
            if not await mark_delivery(self.provider, notification_id):
                continue
            self.claimed_notifications.append(notification_id)
            # LinkedIn can leave out the decorated comment, so Druks reads the comment.
            comment = await self.get_comment(
                client, notification, notification["generatedActivity"]
            )
            if not comment:
                continue
            direction, actor = "in", comment["actor"]

            if actor == client.organization:
                if not (parent_urn := comment.get("parentComment")):
                    continue
                parent = await self.get_comment(client, notification, parent_urn)
                if not parent or parent["actor"] == client.organization:
                    continue
                direction, actor = "out", parent["actor"]
            elif notification["action"] == "ADMIN_COMMENT":
                # An admin who writes as a member does not speak for the Page.
                continue
            person = actor.rpartition(":")[2]
            post = notification.get("decoratedSourcePost", {}).get("entity")
            await CommentReceived(
                conversation_key=f"linkedin:{account}:{person}",
                message_id=comment["id"],
                network="linkedin",
                account=account,
                person=person,
                direction=direction,
                kind="comment",
                text=comment["message"]["text"],
                sent_at=datetime.fromtimestamp(comment["created"]["time"] / 1000, UTC),
                live_post=f"linkedin:{post}" if post else "",
                comment_id=comment["id"],
            ).publish()
        return JSONResponse({"accepted": True})

    async def get_comment(
        self, client: LinkedinClient, notification: dict, comment_urn: str
    ) -> dict | None:
        """The comment or its parent, or None if the author deleted it."""
        try:
            return await client.get_comment(comment_urn)
        except LinkedinError as error:
            if error.status_code != 404:
                raise
            # LinkedIn answers 404 for a deleted comment on each retry.
            self.log_ignored(
                event=notification["action"],
                reason="CommentNotFound",
                notification_id=str(notification["notificationId"]),
            )

    async def get_client_secret(self) -> str:
        try:
            return (await Linkedin.get()).secrets["client_secret"]
        except ServiceNotConnectedError as error:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(error)) from error
