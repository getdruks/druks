from urllib.parse import quote

from druks.services.meta import MetaAccountsClient


class InstagramClient(MetaAccountsClient):
    """The Instagram professional accounts of the installation, each with the access token of
    the Facebook Page that the account is linked to."""

    name = "Instagram"
    calls = ("send_private_reply", "reply_to_comment")
    uncovered_account_fix = (
        "Link the account to a Facebook Page that you manage, and install Instagram again."
    )

    async def reply_to_comment(self, account: str, comment_id: str, text: str) -> dict:
        """Answer the comment ``comment_id`` on a post of the account ``account`` with the
        comment ``text``. Give the ID of the reply as ``message_id``."""
        reply = await self.request(
            "POST",
            f"/{quote(comment_id, safe='')}/replies",
            headers=self.get_headers(account),
            json={"message": text},
        )
        return {"message_id": reply["id"]}

    async def get_comment(self, account: str, comment_id: str) -> dict:
        """The comment ``comment_id`` on a post of the account ``account``, with its
        ``timestamp``."""
        return await self.request(
            "GET",
            f"/{quote(comment_id, safe='')}",
            headers=self.get_headers(account),
            params={"fields": "timestamp"},
        )
