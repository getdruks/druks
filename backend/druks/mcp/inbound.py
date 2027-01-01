from jsonschema import Draft202012Validator
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.models import PersonalAccessToken
from druks.api.exceptions import InvalidToolArguments
from druks.mcp import constants
from druks.mcp.enums import AllowedTools, Toolkit
from druks.mcp.exceptions import MissingEndpointError
from druks.sandbox.datastructures import SandboxMcpServer
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret
from druks.settings import get_settings


def check_arguments(tool: str, parameters: dict, arguments: dict) -> None:
    properties = parameters["properties"]
    problems = [
        f"unknown argument {name!r}" for name in sorted(arguments.keys() - properties.keys())
    ]
    problems += [
        f"missing argument {name!r}" for name in parameters["required"] if name not in arguments
    ]
    validator = Draft202012Validator(parameters)
    problems += [
        f"argument {name!r} cannot be null"
        for name in sorted(arguments.keys() & properties.keys())
        # ast-grep-ignore: truthiness -- Zero, false and an empty text are values.
        if arguments[name] is None and not validator.evolve(schema=properties[name]).is_valid(None)
    ]
    if problems:
        raise InvalidToolArguments(tool, reason="; ".join(problems))


def get_druks_mcp_server(*, allowed_tools: tuple[str, ...]) -> SandboxMcpServer:
    """Druks' own `/mcp` as a workspace's server, at the address a box reaches."""
    settings = get_settings()
    if settings.sandbox.proxy_url and not settings.urls.mcp_url:
        url = constants.PROXY_MCP_URL
    else:
        url = get_druks_mcp_url()
    return SandboxMcpServer(name=constants.DRUKS_SERVER_NAME, url=url, allowed_tools=allowed_tools)


def get_druks_mcp_url() -> str:
    """Druks' own `/mcp` at the address that the calls server dials."""
    urls = get_settings().urls
    if urls.mcp_url or urls.webhook_base:
        return urls.mcp_url or f"{urls.webhook_base}/mcp"
    raise MissingEndpointError(constants.DRUKS_SERVER_NAME)


async def get_druks_account_token(
    session: AsyncSession,
    account_id: str,
    allowed_tools: AllowedTools,
    *,
    name: str = constants.DRUKS_SERVER_NAME,
    scoped_to: str | None = None,
) -> VaultSecret:
    """Get this account's key with this name, or mint it when the key is missing, no
    longer active, or allows other tools. A replaced key is revoked. A key
    ``scoped_to`` a box acts only in the chats of that box. Its name ends with the
    scope, so each box holds a key of its own."""
    if scoped_to:
        name = f"{name}.{scoped_to}"
    audience = Audience.mcp(name)
    # A key row with no tool list allows the whole API.
    allowed = None if allowed_tools is Toolkit.ALL else list(allowed_tools)
    row = await VaultSecret.lookup(
        session, SecretKind.STATIC, audience, account_id, constants.BEARER_HEADER
    )
    if row:
        held_token = await PersonalAccessToken.get_for_prefix(session, row.identity["token_prefix"])
        if held_token and held_token.status == "active" and held_token.allowed_tools == allowed:
            return row
        if held_token:
            await held_token.revoke()
    minted, token = await PersonalAccessToken.create(
        session,
        account_id=account_id,
        name=f"{name} MCP",
        allowed_tools=allowed,
        scoped_to=scoped_to,
    )
    return await VaultSecret.store(
        session,
        SecretKind.STATIC,
        audience,
        # A header row holds the verbatim header value; the box adds no prefix.
        secrets={"value": f"{constants.BEARER_PREFIX}{token}"},
        identity={"token_prefix": minted.token_prefix},
        account_id=account_id,
        header=constants.BEARER_HEADER,
    )
