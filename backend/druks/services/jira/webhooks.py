import hashlib
import hmac

from fastapi import HTTPException, status
from fastapi.responses import JSONResponse, Response

from druks.services import ServiceNotConnectedError
from druks.services.tickets import TicketTransitioned
from druks.webhooks import Webhook

from . import services


class JiraEvents(Webhook):
    provider = "jira"
    category = "events"

    async def request_is_authentic(self) -> bool:
        try:
            webhook_secret = (await services.Jira.get()).secrets["webhook_secret"]
        except ServiceNotConnectedError as error:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "Jira is not connected. Connect it in Settings → Connections → Services.",
            ) from error
        provided = self.request.headers.get("x-druks-webhook-token") or ""
        if hmac.compare_digest(provided, webhook_secret):
            return True
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid Jira webhook token.")

    def get_action(self) -> str:
        return "issue_event"

    def get_delivery_key(self) -> str:
        # Automation sends no delivery id. A retry sends the same body, so its digest is
        # the dedup key. A new transition changes the body.
        return hashlib.sha256(self.raw_body).hexdigest()[:16]

    def get_actor_id(self) -> str:
        # The Automation rule of the operator names the person who moved the ticket. A rule
        # without the header is set up wrong, and the audit log of the rule shows the 400.
        if actor_id := self.request.headers.get("x-jira-initiator"):
            return actor_id
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Put {{initiator.accountId}} in the x-jira-initiator header.",
        )

    async def on_issue_event(self) -> Response:
        # The Automation rule of the operator writes this body, not Jira. Druks accepts
        # one shape: the "Issue data" payload, with the REST issue JSON under ``issue``.
        # Any other body gets a 400, which the audit log of the rule shows.
        issue = self.data.get("issue")
        if not isinstance(issue, dict):
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "Body must carry the Jira issue JSON under 'issue'.",
            )
        fields = issue["fields"]
        issue_status = fields["status"]
        key = issue["key"]
        base_url = (await services.Jira.get()).identity["base_url"]
        # An unassigned issue has a null assignee. Privacy settings can hide the email.
        assignee = fields["assignee"] or {}
        await TicketTransitioned(
            source="jira",
            # The "Jira format" body of Automation writes the id as a number. The REST API
            # writes it as text, and a ticket id is text everywhere else in Druks.
            ticket_id=str(issue["id"]),
            identifier=key,
            status=issue_status["name"],
            title=fields["summary"],
            url=f"{base_url.rstrip('/')}/browse/{key}",
            project_name=fields["project"]["name"],
            labels=fields["labels"],
            team=None,
            actor_id=self.get_actor_id(),
            assignee_id=assignee.get("accountId"),
            assignee_email=assignee.get("emailAddress"),
            assignee_name=assignee.get("displayName"),
        ).publish()
        return JSONResponse({"accepted": True})
