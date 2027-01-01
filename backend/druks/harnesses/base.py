import json
import logging
import shlex
import uuid
from abc import ABC, abstractmethod
from collections.abc import Collection
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

from drukbox_sdk import Secret
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.enums import AccountKind
from druks.mcp import models as mcp_models
from druks.mcp.helpers import get_bearer_token_env_var
from druks.sandbox.models import SecretRef
from druks.secrets.models import VaultSecret

from . import exceptions
from .datastructures import (
    AgentInvocation,
    HarnessRunResult,
    Manifest,
)
from .models import ProviderCatalog
from .providers import Provider, get_provider

if TYPE_CHECKING:
    from druks.sandbox.datastructures import McpServer

logger = logging.getLogger(__name__)

_AFTER_AGENT_HOOK = Path(__file__).parent / "hooks" / "druks-after-agent.sh"


class Harness(ABC):
    name: str
    command: ClassVar[str]
    # What this CLI runs on: "subscription", "api_key", or both.
    billing_options: ClassVar[frozenset[str]]
    # The one provider a vendor's CLI is bound to. None for a key-only CLI,
    # which runs whichever provider the model names.
    provider: ClassVar[str | None] = None
    # Whether this CLI runs the providers that an admin adds from Models.dev.
    has_directory_providers: ClassVar[bool] = False
    # The seed for this harness's settings row, ``provider/model``.
    default_model: ClassVar[str]
    # This CLI's terminal-error vocabulary: phrase → the failure it names, the
    # first phrase found in a death's text winning in declaration order; no
    # match stays a bare, never-retried HarnessError. The terminal event has no
    # structured error subtype, so words are the only signal.
    failure_markers: ClassVar[dict[str, type[exceptions.HarnessError]]] = {}
    # The phrases of a provider's answer for an API key whose credit is used up.
    credit_markers: ClassVar[tuple[str, ...]] = (
        "credit balance is too low",
        "credit balance too low",
        "credit_balance_exhausted",
        "insufficient_quota",
        "exceeded your current quota",
    )
    # The phrases of another limit. OpenAI gives the type ``insufficient_quota`` also to a
    # spend limit, and Google words a rate limit as a used-up quota.
    other_limit_markers: ClassVar[tuple[str, ...]] = (
        "spend_limit_exceeded",
        "organization_usage_limit_exceeded",
        "resource_exhausted",
    )
    default_effort: ClassVar[str] = "high"
    default_timeout: ClassVar[int] = 1800
    # Claude's slowest measured cold start is under 60 seconds. This margin
    # covers slow MCP loads, token refresh, and prompt assembly.
    first_byte_seconds: ClassVar[int | None] = 90
    # The argv of the ACP adapter a chat conversation runs on. Empty for a harness without one.
    adapter_command: ClassVar[tuple[str, ...]] = ()
    # Where this CLI finds a person's skills, under the home. Empty for a CLI Druks gives none.
    skills_folder: ClassVar[str] = ""
    # The argv that answers one prompt and exits.
    reply_command: ClassVar[tuple[str, ...]]
    # The file among a call's artifacts that holds its session. A harness that names one can
    # continue a call from that file. Empty for a harness that cannot.
    session_filename: ClassVar[str] = ""

    def __init__(
        self,
        *,
        model: str | None,
        fast_mode: bool,
        effort: str | None,
        continued_session: Path | None = None,
        prices: dict[str, dict] | None = None,
    ) -> None:
        self.model = model
        self.fast_mode = fast_mode
        self.effort = effort
        # The session file of the call that this call continues: its prompt is the next
        # message of that session. None starts a session.
        self.continued_session = continued_session
        # What the provider's models cost, for a CLI that reports tokens and no cost.
        self.prices = prices or {}

    @abstractmethod
    async def build_invocation(self, manifest: Manifest, **kwargs: object) -> AgentInvocation:
        """Assemble this CLI's full invocation (argv, stdin, credentials,
        env) for one prompt. Pure — never touches the live sandbox; the
        sandbox executes the returned invocation."""

    @abstractmethod
    def parse(self, result: HarnessRunResult, *, artifact_dir: Path, run_id: str) -> object:
        """Turn a finished run into the structured payload (and write the
        cost/output sidecars under ``artifact_dir / run_id``). Write any
        available cost sidecar before a run failure raises."""

    @classmethod
    async def get_default_model(cls, session: AsyncSession, credential: VaultSecret | None) -> str:
        """``default_model`` when the catalog of the harness's provider lists it, else the
        catalog's first model. The catalog is the list that ``credential`` reads, or the shared
        list without one. A provider with no catalog keeps ``default_model``."""
        catalog = None
        if credential:
            credential_type = get_provider(cls.provider).get_credential_type(credential)
            catalog = await ProviderCatalog.lookup(session, cls.provider, credential_type)
        if not catalog:
            catalog = await ProviderCatalog.lookup(session, cls.provider)
        if not catalog or cls.default_model in {entry["id"] for entry in catalog.models}:
            return cls.default_model
        return catalog.models[0]["id"]

    @classmethod
    def can_continue(cls, session: Path, identity: dict) -> bool:
        """Whether a call can continue the session in the file ``session``, when ``identity``
        describes the credential that the call runs on."""
        return True

    @classmethod
    def classify_failure(cls, text: str) -> "type[exceptions.HarnessError] | None":
        """The failure ``text`` names, by the first marker found in declaration order, or
        None when none matches. Used-up credit comes first, because the answer that names
        it also has the status of a rate limit. The one place that reads this CLI's
        terminal vocabulary."""
        lowered = text.lower()
        names_credit = any(marker in lowered for marker in cls.credit_markers)
        names_other_limit = any(marker in lowered for marker in cls.other_limit_markers)
        if names_credit and not names_other_limit:
            return exceptions.HarnessCreditError
        for marker, error in cls.failure_markers.items():
            if marker in lowered:
                return error
        return None

    @classmethod
    def check_returncode(cls, result: HarnessRunResult) -> None:
        if result.timed_out:
            raise exceptions.HarnessTimeoutError(f"{cls.name} timed out.")
        if result.returncode != 0:
            detail = _terminal_detail(result)
            message = f"{cls.name} exited with {result.returncode}.{detail}"
            raise (cls.classify_failure(detail) or exceptions.HarnessError)(message)

    @classmethod
    def get_token_usage(
        cls, usage: dict, *, before: dict, prices: dict[str, dict]
    ) -> tuple[float, dict[str, int] | None]:
        """The cost in dollars, at ``prices``, and the tokens by kind that the session files
        gained over a turn, in the shape of ``normalize_token_usage``. None when they gained
        none."""
        raise exceptions.HarnessError(f"{cls.name} prices no session files.")

    @classmethod
    def list_mcp_calls(cls, tool_calls: list[dict], server: str) -> list[tuple[str, dict]]:
        """The tool and the arguments of each call to the MCP server ``server`` among
        ``tool_calls``: the tool calls of a chat reply that this harness wrote, as its ACP
        adapter reported them."""
        raise exceptions.HarnessError(f"{cls.name} has no ACP adapter.")

    @classmethod
    def list_mcp_arguments(cls, tool_calls: list[dict], server: str, tool: str) -> list[dict]:
        """The arguments of each call to ``tool`` of the MCP server ``server`` among
        ``tool_calls``."""
        return [
            arguments for name, arguments in cls.list_mcp_calls(tool_calls, server) if name == tool
        ]

    @classmethod
    def get_web_tool(cls, tool_call: dict) -> str | None:
        """The name of the harness's own web tool, which reads a page or the results of a
        search, that ``tool_call`` called, or None. ``tool_call`` is as ``list_mcp_calls``
        takes it."""
        raise exceptions.HarnessError(f"{cls.name} has no ACP adapter.")

    @classmethod
    def get_acp_session(
        cls,
        account_type: AccountKind,
        model: str,
        prompt: str,
        identity: dict,
        sandbox_home: str,
        conversation_root: str,
        *,
        mcp_servers: list[dict],
        include_apps: bool = False,
    ) -> dict:
        """The ACP session of an ``account_type`` conversation: what the bridge spawns
        the adapter with, the MCP servers it opens the session with, and the session's file
        patterns, as absolute paths. ``mcp_servers`` are the conversation's servers, each a
        name, a URL and headers whose secrets are ${VAR} placeholders."""
        raise exceptions.HarnessError(f"{cls.name} has no ACP adapter.")

    @classmethod
    def accepts(cls, subscription: VaultSecret) -> bool:
        """Whether this CLI runs on the subscription ``subscription``."""
        bound = not cls.provider or cls.provider == subscription.audience_name
        return bound and "subscription" in cls.billing_options

    @classmethod
    def has_provider(cls, provider: Provider) -> bool:
        """The one this CLI is bound to, or any that issues a subscription kind it consumes."""
        if cls.provider:
            return cls.provider == provider.id
        return bool(cls.billing_options & provider.billing_options)

    @classmethod
    def get_secrets(cls, provider: str, key: str) -> dict[str, Secret]:
        """The Drukbox entries a box gets for the pasted key of a registered ``provider``. The
        CLI reads the placeholder from the variable that the entry names."""
        return {provider: get_provider(provider).get_secret(key)}

    @classmethod
    def get_secret_refs(cls, subscription: VaultSecret) -> list[SecretRef]:
        """The secrets a box fetches for the subscription, under the box's
        name for each. Empty for a key-only CLI."""
        return []

    @property
    def model_id(self) -> str:
        """The model as the CLI names it, without the provider namespace."""
        return self.model.partition("/")[2]

    async def get_manifest(
        self,
        session: AsyncSession,
        *,
        mcp_servers: tuple["McpServer", ...],
        skills: Collection[str],
    ) -> Manifest:
        """The capability manifest for one AgentCall: what this harness was
        handed. Presence only — a token records as a boolean, never its value,
        so nothing here needs scrubbing. Identity stays off it — the manifest
        sits in the call dir whose name is the AgentCall id, and that row
        already records which agent ran; the execution record (args, timings,
        exit code) is metadata.json beside it. ``skills`` are the names the
        call receives."""
        # Declared = the enabled registry view; delivered = what actually
        # reached this call (a workspace's server owns its name — see
        # Workspace.get_all_mcp_servers). The delivered server is what
        # this harness ran against, so record its url + env var; fall back to
        # the declared values only for a declared-but-not-delivered entry.
        # token_present reads the delivered shape: it names a bearer or secret
        # header env var iff the box holds an entry behind it.
        declared = {
            server["name"]: server for server in await mcp_models.McpServer.list_enabled(session)
        }
        delivered_by_name = {server.name: server for server in mcp_servers}
        mcp = []
        for name in sorted(declared.keys() | delivered_by_name.keys()):
            server = delivered_by_name.get(name)
            env_var = server.bearer_token_env_var if server else get_bearer_token_env_var(name)
            mcp.append(
                {
                    "name": name,
                    "url": server.url if server else declared[name]["url"],
                    "bearer_token_env_var": env_var,
                    "declared": name in declared,
                    "delivered": name in delivered_by_name,
                    "token_present": bool(
                        server and (server.bearer_token_env_var or server.env_headers)
                    ),
                }
            )
        # The harness ships exactly these skills to the CLI home.
        return Manifest(
            model=self.model or "",
            harness=self.name,
            mcp_servers=tuple(mcp),
            skills=tuple(skills),
        )

    @staticmethod
    def mint_run_id(call_id: str | None) -> str:
        """Identifier for the in-VM ``$get_runs_root/<id>/`` directory.

        Must be unique per call: the helper reuses ``$get_runs_root/<id>/``
        across invocations of the same id, leaves stale ``exit_code``
        behind, and the orchestrator's stat-based ``_is_done()`` poll
        reads it before the new helper can overwrite. Prefer the
        orchestrator-supplied id so the in-VM dir is the canonical row
        reference; fall back to a fresh uuid
        for one-shot callers without parent state.
        """
        return call_id or str(uuid.uuid4())

    @classmethod
    def get_after_agent_reply(cls, text: str) -> str:
        """What the hook prints for ``text``: this CLI's way to take one more turn."""
        return text

    @staticmethod
    def after_agent_hook_path(run_dir: str) -> str:
        return f"{run_dir}/{_AFTER_AGENT_HOOK.name}"

    @classmethod
    def write_after_agent_hook(cls, run_dir: str) -> str:
        """The shell command that writes the hook into ``run_dir``."""
        body = _AFTER_AGENT_HOOK.read_text()
        path = cls.after_agent_hook_path(run_dir)
        write = f"printf %s {shlex.quote(body)} > {shlex.quote(path)}"
        return f"mkdir -p {shlex.quote(run_dir)} && {write}"


def _terminal_detail(result: HarnessRunResult) -> str:
    """The CLI's terminal error ("You've hit your session limit · resets
    5:10pm") rides the stream's last result event; without it the persisted
    failure is a bare exit code and the operator has to dig transcripts.
    A CLI that died before emitting events leaves its reason on stderr,
    so the last non-empty line stands in."""
    for line in reversed(result.stdout.splitlines()[-20:]):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("is_error") and isinstance(event.get("result"), str):
            return f" {event['result'][:300]}"
        message = event.get("message")
        if event.get("type") == "error" and isinstance(message, str) and message:
            return f" {message[:300]}"
        error = event.get("error")
        if isinstance(error, dict):
            error = error.get("message")
        if isinstance(error, str) and error:
            return f" {error[:300]}"
    for line in reversed(result.stderr.decode("utf-8", errors="replace").splitlines()):
        if detail := line.strip():
            return f" {detail[:300]}"
    return ""
