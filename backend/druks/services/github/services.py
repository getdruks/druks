import asyncio
import functools
import logging
from dataclasses import replace
from datetime import datetime
from urllib.parse import quote

import httpx
from githubkit import GitHub
from githubkit.exception import RequestError, RequestFailed
from githubkit.retry import RETRY_SERVER_ERROR
from pydantic import BaseModel, Field, SecretStr

from druks.database import get_session
from druks.sandbox import repo as checkout
from druks.sandbox.datastructures import SandboxSecret
from druks.sandbox.host import Host
from druks.secrets.datastructures import Audience
from druks.secrets.exceptions import MissingSecretError
from druks.secrets.models import VaultSecret
from druks.services import Service, ServiceConnectError, auth
from druks.services.base import Connection
from druks.services.exceptions import ServiceNotConnectedError, ServiceStoppedError

from . import client as github
from . import exceptions

logger = logging.getLogger(__name__)

# The lookup makes three calls, each with its own timeout and retries, and a chat turn
# can wait on it.
_BOT_LOOKUP_TIMEOUT = 10.0


class GithubApp(Service):
    """A GitHub App that Druks acts as. Its private key mints a token per installation,
    kept in the vault, and GitHub's page for the App installs it on an account."""

    abstract = True
    # Drukbox knows this host: a token for it reaches git and gh.
    host = "github.com"

    class Settings(BaseModel):
        app_id: str = Field(title="App ID")

    class Authentication(auth.Authentication):
        jwt = auth.Jwt()
        # The App installs through the sign-in door. People sign in through it only where
        # a service names the identity key, as ``Github`` does.
        sign_in = auth.SignIn(
            authorization_endpoint="https://github.com/login/oauth/authorize",
            token_endpoint="https://github.com/login/oauth/access_token",
        )

        @classmethod
        async def get_install_endpoint(cls) -> str:
            row = await cls.service.get()
            return (
                f"https://github.com/apps/{quote(row.identity['slug'], safe='')}/installations/new"
            )

        @classmethod
        async def complete_install(cls, tokens: dict) -> None:
            await cls.service.save_installations()

        @classmethod
        def is_grant_revoked(cls, response: httpx.Response) -> bool:
            # GitHub answers a dead refresh token with a 200.
            return response.json().get("error") == "bad_refresh_token"

        @classmethod
        async def issue_token(
            cls,
            resources: tuple[str, ...] = (),
            *,
            name: str = "",
            access: str = "",
            sign_in: VaultSecret | None = None,
        ) -> tuple[str, datetime | None]:
            """The token of the App for the repositories of ``resources``, or the token
            of the person of ``sign_in`` for the first of them, as ``issue_person_token``
            gives it. The token only reads, unless ``access`` is ``write``. A ``sign_in``
            with ``write`` and no resource gives the token of the sign-in."""
            if sign_in and access == "write" and not resources:
                client = await cls.service.get_oauth_client()
                return await client.get_access_token(sign_in.session, connection=sign_in)
            if not resources:
                raise MissingSecretError(
                    "GitHub issues a token for repositories. This entry names none."
                )
            row = await cls.service.get()
            app = cls.service._app_client(row)
            first, *others = resources
            try:
                installation = await app.get_installation(first)
            except exceptions.GitHubAppNotInstalledError as error:
                raise MissingSecretError(str(error)) from error
            owner, _, repo_name = first.partition("/")
            permissions = installation.permissions.model_dump(exclude_unset=True)
            if access != "write":
                # GitHub has these two only as ``write``.
                permissions = {
                    key: "read" for key in permissions if key not in ("workflows", "profile")
                }
            if sign_in:
                return await cls.issue_person_token(
                    sign_in,
                    first,
                    access=access,
                    installation_id=installation.id,
                    permissions=permissions,
                )
            names = [repo_name]
            for repo in others:
                repo_owner, repo_name = repo.split("/", 1)
                # An installation is on one account, so a repo of another owner is never in it.
                if repo_owner.lower() != owner.lower():
                    continue
                if installation.repository_selection == "selected":
                    try:
                        await app.get_installation(repo)
                    except exceptions.GitHubAppNotInstalledError:
                        continue
                names.append(repo_name)
            names.sort()
            try:
                return await VaultSecret.get_or_mint_token(
                    row.session,
                    Audience.resource(
                        cls.service.slug, "installation", installation.id, access or "read", *names
                    ),
                    on_miss=functools.partial(
                        app.create_installation_token,
                        installation.id,
                        names,
                        permissions=None if access == "write" else permissions,
                    ),
                )
            except RequestFailed as error:
                if error.response.status_code == 422:
                    if "permission" in error.response.text.lower():
                        raise MissingSecretError(
                            "GitHub refused a token permission. Check the permissions of "
                            f"the App installed on '{owner}'."
                        ) from error
                    raise MissingSecretError(
                        "GitHub refused a token for "
                        f"{', '.join(f'{owner}/{repo_name}' for repo_name in names)}. GitHub has "
                        "no repository under one of these names. Remove the renamed or deleted "
                        "repository from the project."
                    ) from error
                raise

        @classmethod
        async def issue_person_token(
            cls,
            sign_in: VaultSecret,
            resource: str,
            *,
            access: str,
            installation_id: int,
            permissions: dict[str, str],
        ) -> tuple[str, datetime | None]:
            """The token of the person of ``sign_in`` for ``resource``, a repository or an
            owner that the installation ``installation_id`` of the App covers, at the
            level ``access``. GitHub limits the token to ``permissions``."""
            row = await cls.service.get()
            client = await cls.service.get_oauth_client()
            url = row.identity.get("url", github.GITHUB_API_URL).rstrip("/")
            owner, _, repo_name = resource.partition("/")
            limits = {"target": owner, "permissions": permissions}
            if repo_name:
                limits["repositories"] = [repo_name]

            async def create_person_token() -> tuple[str, datetime | None]:
                scoped_token = await client.exchange_access_token(
                    sign_in, f"{url}/applications/{client.client_id}/token/scoped", **limits
                )
                if expires_at := scoped_token.get("expires_at"):
                    return scoped_token["token"], datetime.fromisoformat(expires_at)
                return scoped_token["token"], None

            try:
                return await VaultSecret.get_or_mint_token(
                    sign_in.session,
                    Audience.oauth(sign_in.id, installation_id, access, resource),
                    on_miss=create_person_token,
                )
            except httpx.HTTPStatusError as error:
                # GitHub refuses the token with one of these. A new request changes
                # nothing. A limit is no refusal: GitHub sends it as a 429, or as a 403
                # with one of these headers.
                status = error.response.status_code
                headers = error.response.headers
                is_limit = status == 403 and (
                    "retry-after" in headers or headers.get("x-ratelimit-remaining") == "0"
                )
                if status in (403, 404, 422) and not is_limit:
                    raise MissingSecretError(
                        f"GitHub refused a token of the person for '{resource}' at the "
                        f"level '{access}'. Check that the person can reach it, that the "
                        f"App installed on '{owner}' covers it, and that the person did "
                        "not revoke the App at GitHub."
                    ) from error
                raise

    @classmethod
    def get_manifest(cls, *, endpoint: str, webhook_base: str) -> dict:
        """The App to create, for GitHub's create-from-manifest page. The install returns
        through the sign-in door, so every App names it."""
        return {
            **cls.manifest,
            "url": endpoint,
            "redirect_url": f"{endpoint}{cls.get_create_url()}/callback",
            "callback_urls": [f"{endpoint}/api/oauth/callback"],
            # GitHub sends the installer back through the sign-in door with a code.
            "request_oauth_on_install": True,
        }

    @classmethod
    async def save_installations(cls) -> None:
        """Put the accounts that have the App on the card, as GitHub lists them now."""
        row = await cls.get()
        accounts = await cls._app_client(row).list_installation_accounts(cached=False)
        row.identity = {**row.identity, "installations": list(accounts)}

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        client = github.GitHubAppClient(
            app_id=settings.app_id,
            private_key=settings.private_key.get_secret_value(),
        )
        refusal = "GitHub did not accept these credentials — check the App ID and PEM key."
        try:
            slug = await client.get_authenticated_app_slug()
            accounts = await client.list_installation_accounts(cached=False)
        except RequestFailed as error:
            if error.response.status_code == 401:
                raise ServiceStoppedError(refusal) from error
            raise ServiceConnectError(refusal) from error
        except Exception as error:  # noqa: BLE001 — any auth/parse failure is a rejected paste
            logger.warning("GitHub service-identity connect rejected: %s", type(error).__name__)
            raise ServiceConnectError(refusal) from error
        return {"slug": slug, "installations": list(accounts)}

    @classmethod
    async def get_app_client(cls) -> github.GitHubAppClient:
        """The App client of the connected App's vault row."""
        return cls._app_client(await cls.get())

    @classmethod
    async def get_sandbox_secret(
        cls, resources: tuple[str, ...] = (), *, access: str, sign_in_id: str | None = None
    ) -> SandboxSecret:
        """The entry that gives a box its GitHub token for the repositories of
        ``resources``, at the level ``access``: the token of the App, or the token of the
        person of the sign-in ``sign_in_id``. GitHub makes a read-only token of a person
        for one owner. With no repository, that owner is the one account that the App is
        installed on. ``GitHubOwnerUnknownError`` when the App is on no account, or on
        more than one."""
        if sign_in_id and access == "read" and not resources:
            app = await cls.get_app_client()
            resources = await app.list_installation_accounts(cached=False)
            if len(resources) != 1:
                raise exceptions.GitHubOwnerUnknownError(resources)
        return SandboxSecret(
            name=cls.slug,
            secret_id=sign_in_id or (await cls.get()).id,
            resources=resources,
            host=cls.host,
            access=access,
        )

    @classmethod
    async def get_bot_git_author(cls) -> tuple[str, str]:
        """Name and email for commits made as the App's bot user — the
        ``<id>+<slug>[bot]@users.noreply.github.com`` convention, the same identity a
        squash-merge advertises. The row keeps the bot's user id once GitHub names it."""
        row = await cls.get()
        user_id = row.identity.get("bot_user_id")
        if not user_id:
            async with asyncio.timeout(_BOT_LOOKUP_TIMEOUT):
                user_id = await cls._app_client(row).get_bot_user_id()
            row.identity = {**row.identity, "bot_user_id": user_id}
        bot_name = f"{row.identity['slug']}[bot]"
        return bot_name, f"{user_id}+{bot_name}@users.noreply.github.com"

    @classmethod
    async def prepare_sandbox(cls, host: Host, connection: Connection) -> None:
        """Make the App's bot user the author of the box's commits. A sign-in also gets
        the co-author line of its GitHub user. The App's own row credits nobody."""
        try:
            author = await cls.get_bot_git_author()
        except (
            ServiceNotConnectedError,
            exceptions.GitHubAppNotActiveError,
            RequestError,
            TimeoutError,
        ) as error:
            # The box works without the bot as author, and the next turn or call asks again.
            logger.warning("Sandbox %s has no bot author: %s", host.id, error)
            return
        co_author = None
        if connection.account_id:
            co_author = cls.get_user_git_author(connection)
        await checkout.set_box_git_identity(host, author, co_author)

    @staticmethod
    def get_user_git_author(connection: Connection) -> tuple[str, str]:
        """Name and email that credit the GitHub user of a sign-in. GitHub links the
        ``<id>+<login>@users.noreply.github.com`` address to that user."""
        login = connection.row.identity["login"]
        return login, f"{connection.row.identity['subject']}+{login}@users.noreply.github.com"

    @classmethod
    async def get_client(cls, owner_or_repo: str) -> github.GitHubClient:
        """The client of the installation that covers a repository or an account, with
        the token the vault keeps for it. The installation is looked up on each call, so
        an App reinstall mints for the new one."""
        row = await cls.get()
        app = cls._app_client(row)
        installation_id = (await app.get_installation(owner_or_repo)).id
        token, _ = await VaultSecret.get_or_mint_token(
            row.session,
            Audience.resource(cls.slug, "installation", installation_id),
            on_miss=functools.partial(app.create_installation_token, installation_id),
        )
        return github.GitHubClient(token, app_id=row.identity["app_id"], slug=row.identity["slug"])

    @classmethod
    async def get_repository(cls, repo: str) -> dict:
        """The repository ``owner/name`` as GitHub answers it: through the installation
        that covers it, or else with no token, which reaches a public repository. The
        read with no token also serves an installation that has no GitHub App.
        ``RepositoryNotFoundError`` when neither read finds it."""
        try:
            client = await cls.get_client(repo)
        except ServiceNotConnectedError:
            app = ""
        except exceptions.GitHubAppNotInstalledError as error:
            app = error.app
        else:
            return await client.get_repository(repo)
        try:
            return await github.get_public_repository(repo)
        except RequestFailed as error:
            if error.response.status_code != 404:
                raise
            raise exceptions.RepositoryNotFoundError(repo, app=app) from error

    @classmethod
    async def get_head_commit(cls, repo: str) -> tuple[str, bool]:
        """The sha of the head commit of the default branch of ``repo``, read as
        ``get_repository`` reads, and whether the GitHub App covers the repository."""
        try:
            client = await cls.get_client(repo)
        except ServiceNotConnectedError:
            app = ""
        except exceptions.GitHubAppNotInstalledError as error:
            app = error.app
        else:
            return await client.get_head_commit(repo), True
        try:
            return await github.get_public_head_commit(repo), False
        except RequestFailed as error:
            if error.response.status_code != 404:
                raise
            raise exceptions.RepositoryNotFoundError(repo, app=app) from error

    @classmethod
    async def is_head(cls, repo: str, commit: str) -> bool:
        """Whether ``commit`` is still the head of the default branch of ``repo``. False
        when GitHub does not give the head: a run that starts reads it again, and fails
        with the reason."""
        try:
            head, _ = await cls.get_head_commit(repo)
        except (exceptions.RepositoryNotFoundError, RequestFailed, RequestError):
            return False
        return head == commit

    @classmethod
    async def revoke_tokens(cls, owner_or_repo: str) -> None:
        """Revoke every token the vault keeps for the installation that covers a
        repository or an account, so the next fetch mints a new one. GitHub can refuse
        a token before its expiry, and the vault would serve it until then."""
        row = await cls.get()
        installation_id = (await cls._app_client(row).get_installation(owner_or_repo)).id
        # The issuer reads the vault in its own session, so this commits on its own.
        async with get_session(row.session.bind) as own:
            await VaultSecret.revoke_tokens(
                own, Audience.resource(cls.slug, "installation", installation_id)
            )
            await own.commit()

    @staticmethod
    def _app_client(row: VaultSecret) -> github.GitHubAppClient:
        return github.GitHubAppClient(
            app_id=row.identity["app_id"],
            private_key=row.secrets["private_key"],
            app_url=row.identity.get("url", github.GITHUB_API_URL),
            slug=row.identity["slug"],
        )


class Github(GithubApp):
    """The GitHub App that Druks acts as, and that people sign in to Druks through. A
    person's sign-in through it links their GitHub account to their Druks account."""

    title = "GitHub"
    description = "Reads your repositories, and opens pull requests."
    docs = "https://docs.druks.ai/services/github#install-the-github-app"
    mcp_host = "api.githubcopilot.com"

    class Settings(GithubApp.Settings):
        webhook_secret: SecretStr = Field(
            default=SecretStr(""),
            title="Webhook secret",
            description="Leave it empty for an App that has no webhook.",
        )

    class Authentication(GithubApp.Authentication):
        # A fresh sign-in by the same GitHub user updates their row.
        sign_in = replace(
            GithubApp.Authentication.sign_in,
            identity_key="subject",
            access={"read": (), "write": ()},
        )

        @classmethod
        def get_authority(cls) -> str:
            return github.GITHUB_AUTHORITY

        @classmethod
        async def get_identity(cls, access_token: str) -> dict:
            """The person behind a user token, keyed the way ``Account.lookup`` finds them."""
            async with GitHub(
                access_token,
                base_url=github.GITHUB_API_URL,
                timeout=github.DEFAULT_TIMEOUT,
                auto_retry=RETRY_SERVER_ERROR,
            ) as client:
                person = (await client.rest.users.async_get_authenticated()).parsed_data
            return {
                "authority": cls.get_authority(),
                "subject": str(person.id),
                "login": person.login,
            }

    # What the created App is: the single operator identity documented in
    # docs/services/github-permissions.md — keep the two in step.
    manifest = {
        "name": "druks",
        "description": (
            "Druks receives repository events and writes branches, pull requests, and comments."
        ),
        "public": False,
        "default_events": [
            "check_run",
            "check_suite",
            "issue_comment",
            "issues",
            "pull_request",
            "pull_request_review",
            "pull_request_review_comment",
            "push",
            "repository",
            "status",
            "workflow_run",
        ],
        "default_permissions": {
            "metadata": "read",
            "contents": "write",
            "pull_requests": "write",
            "issues": "write",
            "checks": "write",
            "statuses": "write",
            "workflows": "write",
            "actions": "write",
            "repository_creation": "write",
            "administration": "read",
            "discussions": "read",
            "vulnerability_alerts": "read",
            "security_events": "read",
            "members": "read",
            "emails": "read",
        },
    }

    @classmethod
    def get_manifest(cls, *, endpoint: str, webhook_base: str) -> dict:
        manifest = super().get_manifest(endpoint=endpoint, webhook_base=webhook_base)
        # GitHub refuses a webhook that the internet cannot reach. Druks is reachable only
        # behind a TLS edge, so a plain-HTTP address, such as a local install's, gets none.
        if webhook_base.startswith("https://"):
            manifest["hook_attributes"] = {
                "url": f"{webhook_base}/_external/github/events/",
                "active": True,
            }
        else:
            # GitHub refuses an App that subscribes to events without a hook URL.
            del manifest["default_events"]
        return manifest
