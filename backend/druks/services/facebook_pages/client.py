from urllib.parse import quote

from druks.services.meta import MetaAccountsClient


class FacebookPagesClient(MetaAccountsClient):
    """The Facebook Pages of the installation, each with its own access token. The account
    of a call is the ID of the Page."""

    name = "Facebook Pages"
    calls = ("send_private_reply", "reply_to_comment")
    uncovered_account_fix = "Install Facebook Pages again as a person who manages the Page."

    async def reply_to_comment(self, account: str, comment_id: str, text: str) -> dict:
        """Answer the comment ``comment_id`` on a post of the Page ``account`` with the
        comment ``text``. Give the ID of the reply as ``message_id``."""
        reply = await self.request(
            "POST",
            f"/{quote(comment_id, safe='')}/comments",
            headers=self.get_headers(account),
            json={"message": text},
        )
        await self.remember_sent(reply["id"])
        return {"message_id": reply["id"]}
