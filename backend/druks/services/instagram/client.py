from urllib.parse import quote

from druks.services.meta import MetaClient, MetaError


class InstagramClient(MetaClient):
    """The Instagram professional accounts of the installation. ``access_tokens`` holds, by
    the ID of each account, the access token of the Facebook Page that the account is linked
    to. Each request goes with the token of its account, because Meta takes a request of an
    account only with that token."""

    name = "Instagram"
    calls = ("send_private_reply", "reply_to_comment")

    def __init__(self, access_tokens: dict[str, str]) -> None:
        self.access_tokens = access_tokens
        self.headers = {}

    async def send_private_reply(self, account: str, comment_id: str, text: str) -> dict:
        """Send ``text`` in a message to the person who wrote the comment ``comment_id`` on a
        post of the account ``account``: Meta's private reply. Give the ID of the message as
        ``message_id``."""
        sent = await self.request(
            "POST",
            f"/{account}/messages",
            headers=self.get_headers(account),
            json={"recipient": {"comment_id": comment_id}, "message": {"text": text}},
        )
        return {"message_id": sent["message_id"]}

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

    def get_headers(self, account: str) -> dict[str, str]:
        """The headers of a request of the account ``account``, with the access token of its
        Page."""
        if account not in self.access_tokens:
            raise MetaError(
                f"Instagram covers no account {account}. Link the account to a Facebook Page "
                "that you manage, and install Instagram again."
            )
        return {"Authorization": f"Bearer {self.access_tokens[account]}"}
