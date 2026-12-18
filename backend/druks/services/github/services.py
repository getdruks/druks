import asyncio
import functools
import logging
from dataclasses import replace
from datetime import datetime
from typing import Any
from urllib.parse import quote

import httpx
from githubkit import GitHub
from githubkit.exception import GraphQLFailed, RequestError, RequestFailed
from githubkit.retry import RETRY_SERVER_ERROR
from pydantic import BaseModel, Field, SecretStr

from druks.database import get_session
from druks.sandbox import repo as checkout
from druks.sandbox.host import Host
from druks.secrets.datastructures import Audience
from druks.secrets.exceptions import MissingSecretError
from druks.secrets.models import VaultSecret
from druks.services import Service, ServiceConnectError, auth
from druks.services.base import Connection
from druks.services.exceptions import ServiceNotConnectedError

from . import client as github
from . import exceptions

logger = logging.getLogger(__name__)

# The lookup makes three calls, each with its own timeout and retries, and a chat turn
# can wait on it.
_BOT_LOOKUP_TIMEOUT = 10.0
# Each agent call waits for the read of the facts, so a slow GitHub must not hold it. A
# page of a hundred repositories takes GitHub about 3 seconds, and the checks of a hundred
# about 8.
_FACTS_TIMEOUT = 30.0
# The lookup of each installation of the App and the token that Druks mints for it.
_TOKENS_TIMEOUT = 15.0
# The repositories that a read lists, and those whose branch and checks it reads: the most
# recently pushed of those that it lists.
_REPOSITORIES_LISTED = 500
_REPOSITORIES_READ = 100
_NOT_READ = "Repositories that Druks did not read"
_INSTALLATIONS_NOT_READ = "Installations that Druks could not read"


class GithubApp(Service):
    """A GitHub App that Druks acts as. Its private key mints a token per installation,
    kept in the vault, and GitHub's page for the App installs it on an account."""

    abstract = True
    # Drukbox knows this host: a token for it reaches git and gh.
    host = "github.com"
    agent_facts = {"slug": "GitHub App", "installations": "installed on"}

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
        async def complete_install(cls, tokens: dict[str, Any]) -> None:
            client = await cls.service.get_app_client()
            accounts = await client.list_installation_accounts(cached=False)
            row = await cls.service.get()
            row.identity = {**row.identity, "installations": list(accounts)}

        @classmethod
        def is_grant_revoked(cls, response: httpx.Response) -> bool:
            # GitHub answers a dead refresh token with a 200.
            return response.json().get("error") == "bad_refresh_token"

        @classmethod
        async def issue_token(
            cls, resources: tuple[str, ...] = (), *, name: str = ""
        ) -> tuple[str, datetime | None]:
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
            owner, repo_name = first.split("/", 1)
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
                    Audience.resource(cls.service.slug, "installation", installation.id, *names),
                    on_miss=functools.partial(
                        app.create_installation_token, installation.id, names
                    ),
                )
            except RequestFailed as error:
                if error.response.status_code == 422:
                    raise MissingSecretError(
                        "GitHub refused a token for "
                        f"{', '.join(f'{owner}/{repo_name}' for repo_name in names)}. GitHub has "
                        "no repository under one of these names. Remove the renamed or deleted "
                        "repository from the project."
                    ) from error
                raise

    @classmethod
    def get_manifest(cls, *, endpoint: str, webhook_base: str) -> dict[str, Any]:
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
    async def verify(cls, settings: BaseModel) -> dict[str, Any]:
        client = github.GitHubAppClient(
            app_id=settings.app_id,
            private_key=settings.private_key.get_secret_value(),
        )
        try:
            slug = await client.get_authenticated_app_slug()
        except Exception as error:  # noqa: BLE001 — any auth/parse failure is a rejected paste
            logger.warning("GitHub service-identity connect rejected: %s", type(error).__name__)
            raise ServiceConnectError(
                "GitHub did not accept these credentials — check the App ID and PEM key."
            ) from error
        return {"slug": slug}

    @classmethod
    async def get_app_client(cls) -> github.GitHubAppClient:
        """The App client of the connected App's vault row."""
        return cls._app_client(await cls.get())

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
    async def get_facts(cls, connection: Connection) -> dict[str, str | list[str]]:
        """Each repository that ``connection`` reaches, by its full name, the most recently
        pushed first, with its default branch and the checks required to merge into it. A
        person's sign-in reads with the person's token, through each installation of the App
        that they reach. The App's own row reads with the token of each installation.
        ``GitHubUnavailableError`` when GitHub refuses every installation or every check,
        so that the facts read before stay."""
        card = await cls.get()
        if connection.account_id:
            # The refresh has no time limit: a refresh cut short can lose the new refresh
            # token that GitHub gave.
            client = github.GitHubClient(
                await connection.get_access_token(),
                app_id=card.identity["app_id"],
                slug=card.identity["slug"],
            )
            async with asyncio.timeout(_FACTS_TIMEOUT):
                installation_ids = await client.list_user_installation_ids()
                return await cls._read_repositories(
                    [(client, installation_id) for installation_id in installation_ids],
                    refused=0,
                )
        clients = []
        refused = 0
        async with asyncio.timeout(_TOKENS_TIMEOUT):
            app = cls._app_client(card)
            # A suspended installation gets no token.
            for account in await app.list_installation_accounts(is_suspended_listed=False):
                try:
                    clients.append((await cls.get_client(account), 0))
                except (exceptions.GitHubAppNotInstalledError, RequestError) as error:
                    logger.warning("Druks reads no facts of %s: %s", account, type(error).__name__)
                    refused += 1
        async with asyncio.timeout(_FACTS_TIMEOUT):
            return await cls._read_repositories(clients, refused=refused)

    @staticmethod
    async def _read_repositories(
        reads: list[tuple[github.GitHubClient, int]], *, refused: int
    ) -> dict[str, str | list[str]]:
        """The facts of the repositories that each client of ``reads`` lists for its
        installation, past ``refused`` installations that gave no token. The counts of the
        installations and the repositories that Druks did not read come first."""
        listed = []
        for client, installation_id in reads:
            if len(listed) >= _REPOSITORIES_LISTED:
                break
            try:
                repos = await client.list_repos(
                    installation_id, limit=_REPOSITORIES_LISTED - len(listed)
                )
            except RequestError as error:
                logger.warning("Druks lists no repositories of GitHub: %s", type(error).__name__)
                refused += 1
                continue
            listed.extend((client, repo) for repo in repos)
        if refused and not listed:
            raise exceptions.GitHubUnavailableError("GitHub listed no repository.")
        listed.sort(key=lambda item: item[1]["pushed_at"], reverse=True)
        chosen = listed[:_REPOSITORIES_READ]
        not_read = len(listed) - len(chosen)
        required = {}
        # The token of an installation reads the checks of only that installation's repositories.
        for client in dict.fromkeys(client for client, _ in chosen):
            node_ids = [repo["node_id"] for reader, repo in chosen if reader is client]
            try:
                required |= await client.list_required_checks(node_ids)
            except (GraphQLFailed, RequestError) as error:
                logger.warning("Druks reads no checks of GitHub: %s", type(error).__name__)
                not_read += len(node_ids)
        if chosen and not required:
            raise exceptions.GitHubUnavailableError("GitHub gave the checks of no repository.")
        facts = {}
        if refused:
            facts[_INSTALLATIONS_NOT_READ] = str(refused)
        if len(listed) >= _REPOSITORIES_LISTED:
            # GitHub can list more repositories than Druks did.
            facts[_NOT_READ] = f"{not_read} or more"
        elif not_read:
            facts[_NOT_READ] = str(not_read)
        for _, repo in chosen:
            name = repo["full_name"]
            if name not in required:
                continue
            if not required[name]:
                facts[name] = "empty, with no default branch"
                continue
            branch, checks = required[name]
            if checks:
                facts[name] = f"default branch {branch}; required checks: {', '.join(checks)}"
            else:
                facts[name] = f"default branch {branch}; no required checks"
        return facts

    @classmethod
    def get_reached_facts(
        cls, facts: dict[str, str | list[str]], resources: tuple[str, ...]
    ) -> dict[str, str | list[str]]:
        """The facts of the repositories of ``resources`` that the box's token reaches. As
        ``issue_token`` mints it, the token reaches only the repositories of the owner of
        the first one. When Druks read only some of the row's repositories or installations,
        ``_NOT_READ`` counts those of ``resources`` that it did not read. When it read them all, a
        repository that the facts do not name is in no installation, and the token does
        not reach it."""
        if not resources:
            return facts
        owner = resources[0].split("/", 1)[0].lower()
        reached = {
            resource.lower() for resource in resources if resource.split("/", 1)[0].lower() == owner
        }
        told = {name: value for name, value in facts.items() if name.lower() in reached}
        not_read = len(reached) - len(told)
        if not_read and (_NOT_READ in facts or _INSTALLATIONS_NOT_READ in facts):
            return {_NOT_READ: str(not_read), **told}
        return told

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
        # PEM plaintext exists only here, feeding the auth strategy.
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
    description = (
        "The GitHub App druks acts as. Create it from here, or paste an existing "
        "App's credentials from the GitHub developer settings page."
    )
    mcp_host = "api.githubcopilot.com"
    is_in_people_map = True

    class Settings(GithubApp.Settings):
        webhook_secret: SecretStr = Field(
            default=SecretStr(""),
            title="Webhook secret",
            description="Leave it empty for an App that has no webhook.",
        )

    class Authentication(GithubApp.Authentication):
        # A fresh sign-in by the same GitHub user updates their row.
        sign_in = replace(GithubApp.Authentication.sign_in, identity_key="subject")

        @classmethod
        def get_authority(cls) -> str:
            return github.GITHUB_AUTHORITY

        @classmethod
        async def get_identity(cls, access_token: str) -> dict[str, Any]:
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
    # docs/configuration.md — keep the two in step.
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
    def get_manifest(cls, *, endpoint: str, webhook_base: str) -> dict[str, Any]:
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
