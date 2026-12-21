from urllib.parse import quote

import httpx

from druks.services.client import ServiceClient

from .exceptions import ForgejoError


def repo_path(repo: str, *parts: str) -> str:
    """The API path of ``parts`` in the repository ``repo``, such as ``acme/skills``, with each
    part quoted, so that no value reaches another path of Forgejo."""
    owner, name = repo.split("/")
    return "/repos/" + "/".join(quote(part, safe="") for part in (owner, name, *parts))


class ForgejoClient(ServiceClient):
    """The REST API of one Forgejo host, as one access token. Each call returns Forgejo's
    answer."""

    name = "Forgejo"
    error = ForgejoError

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}/api/v1"
        self.headers = {"Authorization": f"token {api_key}"}

    def get_error_message(self, response: httpx.Response) -> str:
        return response.json()["message"]

    async def get_repo(self, repo: str) -> dict:
        """The repository, with its ``default_branch``: ``GET /repos/{owner}/{repo}``."""
        return await self.request("GET", repo_path(repo))

    async def download_tarball(self, repo: str) -> bytes:
        """The gzipped tarball of the default branch of the repository:
        ``GET /repos/{owner}/{repo}/archive/{branch}.tar.gz``."""
        branch = (await self.get_repo(repo))["default_branch"]
        response = await self.send("GET", repo_path(repo, "archive", f"{branch}.tar.gz"))
        return response.content
