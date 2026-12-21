import contextlib
import json
import logging
import shlex
from collections.abc import Collection
from pathlib import Path
from typing import Any

from druks.accounts.enums import AccountKind
from druks.sandbox.datastructures import (
    AgentInvocation,
    Credentials,
    HarnessRunResult,
    HomeCopy,
    HomeFile,
    McpServer,
)
from druks.sandbox.layout import get_remote_home, get_runs_root
from druks.sandbox.models import SecretRef
from druks.secrets.models import VaultSecret
from druks.settings import get_settings

from . import exceptions
from .artifacts import call_dir, write_cost
from .base import Harness
from .constants import CLAUDE_DISALLOWED_TOOLS, CLAUDE_STRUCTURED_OUTPUT_INSTRUCTION
from .datastructures import Manifest
from .providers import AnthropicProvider

logger = logging.getLogger(__name__)

_MODEL_USAGE_FIELDS = {
    "input_tokens": "inputTokens",
    "output_tokens": "outputTokens",
    "cache_creation_input_tokens": "cacheCreationInputTokens",
    "cache_read_input_tokens": "cacheReadInputTokens",
}
# Claude Code writes its totals to the session file on lines of this type. A message that
# quotes the marker escapes its quotes, so no other line holds it.
_COST_STATE = b'"type":"cost-state"'


class ClaudeHarness(Harness):
    # Claude streams its rollout as JSONL on stdout
    # (``--output-format stream-json``), so the transcript is the stdout.
    name = "claude"
    provider = AnthropicProvider.id
    billing_options = frozenset({"subscription", "api_key"})
    default_model = "anthropic/claude-opus-4-7"
    command = "claude"
    adapter_command = ("/opt/druks-chat/node_modules/.bin/claude-agent-acp",)
    reply_command = (command, "-p")
    no_ask_mode = "bypassPermissions"
    skills_folder = ".claude/skills"
    session_filename = "session.jsonl"

    @classmethod
    def list_mcp_tools(cls, tool_calls: list[dict], server: str) -> list[tuple[str, dict]]:
        """The adapter reports the name that Claude Code gives the tool in its _meta. The
        ACP schema that the bridge reads events with keeps no other name."""
        prefix = f"mcp__{server}__"
        return [
            (name.removeprefix(prefix), call.get("rawInput", {}))
            for call in tool_calls
            if (name := cls._get_tool_name(call)).startswith(prefix)
        ]

    @classmethod
    def list_web_reads(cls, tool_calls: list[dict]) -> list[str]:
        """WebFetch reads a page, and WebSearch reads the results of a query."""
        reads = []
        for call in tool_calls:
            arguments = call.get("rawInput") or {}
            name = cls._get_tool_name(call)
            if name == "WebFetch":
                reads.append(str(arguments.get("url", "")))
            elif name == "WebSearch":
                reads.append(str(arguments.get("query", "")))
        return reads

    @classmethod
    def list_commands(cls, tool_calls: list[dict]) -> list[str]:
        """Bash and PowerShell run a command."""
        return [
            str((call.get("rawInput") or {}).get("command", ""))
            for call in tool_calls
            if cls._get_tool_name(call) in ("Bash", "PowerShell")
        ]

    @staticmethod
    def _get_tool_name(call: dict) -> str:
        return call.get("_meta", {}).get("claudeCode", {}).get("toolName") or ""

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
        """Chat has no asks, and the model goes in the _meta because the adapter's model
        option takes only the models its CLI lists."""
        model_id = model.partition("/")[2]
        # The CLI records the system prompt on a conversation's first request and sends
        # that record on every resume, so a reloaded session would keep its old instructions.
        options: dict[str, object] = {
            "disallowedTools": ["AskUserQuestion", *CLAUDE_DISALLOWED_TOOLS],
            "model": model_id,
            "extraArgs": {"system-prompt-snapshot": "off"},
        }
        if account_type == AccountKind.OPERATOR:
            options["systemPrompt"] = {"type": "preset", "preset": "claude_code", "append": prompt}
        else:
            options |= {
                "systemPrompt": prompt,
                "tools": [],
                "settingSources": [],
                "strictMcpConfig": True,
            }
        # The bridge saves the session files as soon as a turn ends. Claude Code buffers its
        # transcript, so without an eager flush the files miss the turn.
        env: dict[str, str | None] = {
            "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
            "CLAUDE_CODE_EAGER_FLUSH": "1",
        }
        if identity and include_apps:
            # Claude Code loads a person's connectors only from CLAUDE_CODE_OAUTH_TOKEN, and
            # ANTHROPIC_API_KEY outranks it. The bridge fills the placeholder and removes a
            # variable set to None.
            env |= {
                "CLAUDE_CODE_OAUTH_TOKEN": "${ANTHROPIC_AUTH_TOKEN}",
                "CLAUDE_CODE_OAUTH_SCOPES": " ".join(identity["scopes"]),
                "ANTHROPIC_AUTH_TOKEN": None,
                "ANTHROPIC_API_KEY": None,
            }
        return {
            "meta": {"claudeCode": {"options": options}},
            "env": env,
            "files": {},
            "mode": cls.no_ask_mode,
            "model": model_id,
            "mcpServers": mcp_servers,
            "options": {"model": "model", "effort": "effort", "fast": "fast"},
            "sessionFiles": [
                f"{sandbox_home}/.claude/projects/*/{{sessionId}}.jsonl",
                f"{sandbox_home}/.claude/projects/*/{{sessionId}}",
            ],
        }

    # The CLI dies with the raw API error in the result text ("API Error: 529
    # {…overloaded_error…}"), so "api error: 5" covers 529 and every 5xx; 429
    # and 401 are their own families. A limit message that names a reset is a
    # plan window that ran out, also when it names a spend limit first ("your
    # org's monthly spend limit · … · your session limit resets 2:20pm"), so
    # the reset markers come before the spend markers.
    failure_markers = {
        "limit · resets": exceptions.HarnessUsageLimitError,
        "limit resets": exceptions.HarnessUsageLimitError,
        "spend limit": exceptions.HarnessSpendLimitError,
        "shared budget": exceptions.HarnessSpendLimitError,
        "group's budget": exceptions.HarnessSpendLimitError,
        "individual usage limit": exceptions.HarnessSpendLimitError,
        "session limit": exceptions.HarnessUsageLimitError,
        "usage limit": exceptions.HarnessUsageLimitError,
        "api error: 429": exceptions.HarnessRateLimitError,
        "rejected (429)": exceptions.HarnessRateLimitError,
        "rate limit": exceptions.HarnessRateLimitError,
        "rate_limit": exceptions.HarnessRateLimitError,
        "api error: 401": exceptions.HarnessAuthError,
        "authentication_error": exceptions.HarnessAuthError,
        "failed to authenticate": exceptions.HarnessAuthError,
        "oauth token": exceptions.HarnessAuthError,
        "invalid api key": exceptions.HarnessAuthError,
        "overloaded": exceptions.HarnessOverloadedError,
        "api error: 5": exceptions.HarnessOverloadedError,
    }

    async def build_invocation(
        self,
        manifest: Manifest,
        *,
        prompt: str,
        schema: dict[str, object],
        run_id: str,
        ssh_username: str,
        include_plugins: bool = True,
        add_dirs: tuple[str, ...] = (),
        extra_env: dict[str, str] | None = None,
        mcp_servers: tuple[McpServer, ...] = (),
        identity: dict | None = None,
        include_apps: bool = False,
        timeout: int = Harness.default_timeout,
        hooks: Collection[str] = (),
    ) -> AgentInvocation:
        in_vm_run_dir = f"{get_runs_root(ssh_username)}/{run_id}"
        in_vm_debug = f"{in_vm_run_dir}/debug.log"
        in_vm_session = f"{in_vm_run_dir}/{self.session_filename}"
        settings_hooks: dict[str, object] = {}
        write_hook = ""
        if "after_agent" in hooks:
            # Claude Code ignores a Stop hook in a structured run.
            command = f"sh {self.after_agent_hook_path(in_vm_run_dir)}"
            settings_hooks = {
                "PreToolUse": [
                    {
                        "matcher": "StructuredOutput",
                        "hooks": [{"type": "command", "command": command, "timeout": timeout}],
                    }
                ]
            }
            write_hook = f"{self.write_after_agent_hook(in_vm_run_dir)} && "
        # Prompt rides as stdin (SFTP-uploaded) to avoid the SSH exec
        # channel's per-request size limit.
        claude_argv = [
            *self._command_args(settings_hooks),
            "--print",
            "--output-format",
            "stream-json",
            "--verbose",
            "--json-schema",
            json.dumps(schema),
            "--append-system-prompt",
            CLAUDE_STRUCTURED_OUTPUT_INSTRUCTION,
            "--permission-mode",
            self.no_ask_mode,
            "--debug-file",
            in_vm_debug,
            "--session-id",
            run_id,
            "--disallowedTools",
            *CLAUDE_DISALLOWED_TOOLS,
        ]
        credentials = _get_credentials(manifest, include_plugins=include_plugins)
        if self.continued_session:
            # The box gets a copy of the session, so the call continues it there, whichever
            # box ran it. The fork gives the call a session of its own, under its own id,
            # so a retry continues the same one.
            in_vm_copy = f"{in_vm_run_dir}/continued-{self.session_filename}"
            in_home = in_vm_copy.removeprefix(f"{get_remote_home(ssh_username)}/")
            copy = HomeCopy(in_home, self.continued_session)
            credentials = Credentials(home=(*credentials.home, copy))
            claude_argv += ["--resume", in_vm_copy, "--fork-session"]
        # Grant tool access to the related-repo clones in the VM. Claude scopes
        # file tools to cwd + --add-dir; without these it can't read the
        # siblings even though the prompt names their paths.
        for extra_dir in add_dirs:
            claude_argv += ["--add-dir", extra_dir]
        claude_argv += self._mcp_flags(mcp_servers)
        # The wrapper copies the run's transcript, found by its session id. A
        # killed claude still writes its cost totals there as it exits.
        claude_cmdline = " ".join(shlex.quote(a) for a in claude_argv)
        run_dir_q = shlex.quote(in_vm_run_dir)
        session_q = shlex.quote(in_vm_session)
        # Drukbox delivers the placeholder as ANTHROPIC_AUTH_TOKEN, and Claude Code loads no
        # connectors from there. A run that loads the person's subscription apps needs
        # CLAUDE_CODE_OAUTH_TOKEN, which ANTHROPIC_API_KEY, set by docker-sbx in every box,
        # outranks.
        login = ""
        if identity and include_apps:
            scopes = shlex.quote(" ".join(identity["scopes"]))
            login = (
                "env -u ANTHROPIC_AUTH_TOKEN -u ANTHROPIC_API_KEY "
                'CLAUDE_CODE_OAUTH_TOKEN="$ANTHROPIC_AUTH_TOKEN" '
                f"CLAUDE_CODE_OAUTH_SCOPES={scopes} "
            )
        wrapper = (
            f"mkdir -p {run_dir_q} && "
            f"{write_hook}"
            # The kill stops claude, and the wrapper lives on to copy.
            "trap : TERM && "
            f"{login}"
            f"{claude_cmdline}; "
            "ec=$?; "
            # Quiet: a claude that died before it streamed leaves its reason
            # on the last stderr line.
            f"cp $HOME/.claude/projects/*/{run_id}.jsonl {session_q} 2>/dev/null; "
            "exit $ec"
        )
        return AgentInvocation(
            name="claude",
            args=("sh", "-c", wrapper),
            stdin=prompt.encode("utf-8"),
            credentials=credentials,
            env=extra_env,
            extra_artifact_filenames=("debug.log", self.session_filename),
        )

    def _write_cost(
        self,
        cost_usd: float | None,
        cost_metadata: dict[str, Any] | None,
        *,
        artifact_dir: Path,
        run_id: str,
    ) -> None:
        """Record what the call cost. Claude Code reports the totals of a session since it
        began, so the totals of the session that the call continues come off."""
        if self.continued_session:
            continued_usd, continued = _get_session_cost(self.continued_session)
            if cost_usd and continued_usd:
                cost_usd -= continued_usd
            if cost_metadata and continued:
                counts = _MODEL_USAGE_FIELDS.keys() & cost_metadata.keys() & continued.keys()
                cost_metadata = cost_metadata | {
                    name: cost_metadata[name] - continued[name] for name in counts
                }
        write_cost(artifact_dir / run_id, cost_usd=cost_usd, metadata=cost_metadata)

    def parse(self, result: HarnessRunResult, *, artifact_dir: Path, run_id: str) -> Any:
        try:
            envelope = collapse_claude_stream(result.stdout)
        except exceptions.StreamJsonError as error:
            # A killed claude streams no result event.
            cost_usd, cost_metadata = _get_session_cost(
                artifact_dir / run_id / self.session_filename
            )
            self._write_cost(cost_usd, cost_metadata, artifact_dir=artifact_dir, run_id=run_id)
            # Keep a provider failure when its stream is incomplete. Only a
            # successful malformed response is an output failure.
            self.check_returncode(result)
            transcript = artifact_dir / run_id / "stdout.jsonl"
            raise exceptions.HarnessInvalidOutputError(
                f"claude wrote invalid stream-json. See {transcript}",
            ) from error

        cost_usd, cost_metadata = extract_claude_cost_from_envelope(envelope)
        self._write_cost(cost_usd, cost_metadata, artifact_dir=artifact_dir, run_id=run_id)
        self.check_returncode(result)

        structured: Any = envelope.get("structured_output")
        if structured is None:
            structured = envelope.get("result")
        if isinstance(structured, str):
            with contextlib.suppress(json.JSONDecodeError):
                structured = json.loads(structured)

        output_path = call_dir(artifact_dir, run_id) / "output.json"
        if isinstance(structured, str):
            output_path.write_text(structured)
        else:
            output_path.write_text(
                json.dumps(structured, indent=2, sort_keys=True, default=str),
            )
        return structured

    def _mcp_flags(self, servers: tuple[McpServer, ...]) -> tuple[str, ...]:
        """``--mcp-config`` JSON registering each MCP server for this run.
        Claude expands ``${VAR}`` refs in header values from the run env at
        connect time, so no secret — the bearer or a secret header — ever
        lands in the emitted config; only non-secret values ride inline."""
        if servers:
            entries = {}
            for server in servers:
                headers = server.get_request_headers()
                entry: dict[str, object] = {"type": "http", "url": server.url}
                if headers:
                    entry["headers"] = headers
                entries[server.name] = entry
            return ("--mcp-config", json.dumps({"mcpServers": entries}))
        return ()

    @classmethod
    def get_secret_refs(cls, subscription: VaultSecret) -> list[SecretRef]:
        # The catalog entry puts the placeholder in ANTHROPIC_AUTH_TOKEN, which
        # the CLI sends as a bearer. It never refreshes a token from there.
        return [SecretRef(name=AnthropicProvider.id, secret_id=subscription.id)]

    @classmethod
    def get_after_agent_reply(cls, text: str) -> str:
        if text:
            output = {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": text,
            }
            return json.dumps({"hookSpecificOutput": output})
        return ""

    def _command_args(self, hooks: dict[str, object]) -> tuple[str, ...]:
        args = (self.command,)
        if self.model:
            args = (*args, "--model", self.model_id)
        settings: dict[str, object] = {}
        if self.fast_mode:
            settings["fastMode"] = True
        if hooks:
            settings["hooks"] = hooks
        if settings:
            args = (*args, "--settings", json.dumps(settings))
        if self.effort:
            args = (*args, "--effort", self.effort)
        return args


def _get_credentials(manifest: Manifest, *, include_plugins: bool = True) -> Credentials:
    """The Credentials bundle the runner pushes into the sandbox: the local
    config, plugins, and skills. No credential file: the sandbox holds a
    placeholder for its token or key. ``include_plugins=False`` skips the
    operator's plugin state, for prompts that use no MCP server and would
    otherwise die on a misconfigured plugin."""
    settings = get_settings()
    config_dir = settings.harness_config_root / ClaudeHarness.name
    home: list[HomeFile | HomeCopy] = []
    claude_json = config_dir / ".claude.json"
    if claude_json.is_file():
        # The operator's own MCP servers stay out of the box: Druks delivers
        # every server it manages, and a copied entry could carry a token.
        config = json.loads(claude_json.read_text())
        config.pop("mcpServers", None)
        home.append(HomeFile(".claude.json", json.dumps(config)))
    home += [
        HomeCopy(".claude/settings.json", config_dir / "settings.json"),
        HomeCopy(".claude/CLAUDE.md", config_dir / "CLAUDE.md"),
    ]
    if include_plugins:
        plugins = config_dir / "plugins"
        home += [
            HomeCopy(".claude/plugins/installed_plugins.json", plugins / "installed_plugins.json"),
            HomeCopy(
                ".claude/plugins/known_marketplaces.json", plugins / "known_marketplaces.json"
            ),
            HomeCopy(".claude/plugins/marketplaces", plugins / "marketplaces"),
            HomeCopy(".claude/plugins/cache", plugins / "cache"),
        ]
    home.append(
        HomeCopy(
            ClaudeHarness.skills_folder,
            settings.skills_dir,
            members=manifest.skills,
        )
    )
    return Credentials(home=tuple(home))


def collapse_claude_stream(stdout: bytes) -> dict[str, Any]:
    envelope: dict[str, Any] = {}
    result_seen = False
    parsed_any = False
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        parsed_any = True
        event_type = event.get("type")
        if event_type == "system" and event.get("subtype") == "init":
            model = event.get("model")
            if isinstance(model, str):
                envelope["model"] = model
        elif event_type == "result":
            for key, value in event.items():
                if key == "type":
                    continue
                envelope[key] = value
            result_seen = True
    if not parsed_any:
        raise exceptions.StreamJsonError("claude stream-json contained no parseable events")
    if not result_seen:
        raise exceptions.StreamJsonError("claude stream-json had no 'result' event")
    return envelope


def _get_session_cost(session: Path) -> tuple[float | None, dict[str, Any] | None]:
    """What a session cost since it began: the last totals in its file."""
    lines = session.read_bytes().splitlines() if session.exists() else []
    totals = json.loads(next((line for line in reversed(lines) if _COST_STATE in line), b"{}"))
    return extract_claude_cost_from_envelope(
        {"total_cost_usd": totals.get("totalCostUSD"), "modelUsage": totals.get("modelUsage")}
    )


def extract_claude_cost_from_envelope(
    envelope: dict[str, Any],
) -> tuple[float | None, dict[str, Any] | None]:
    cost = envelope.get("total_cost_usd")
    # ``usage`` counts only the top-level loop; ``modelUsage`` adds subagents.
    model_usage = envelope.get("modelUsage")
    cost_usd: float | None = None
    if isinstance(cost, int | float):
        cost_usd = float(cost)
    metadata: dict[str, Any] = {"provider": "anthropic"}
    if isinstance(model_usage, dict):
        for usage in model_usage.values():
            for key, field in _MODEL_USAGE_FIELDS.items():
                value = usage.get(field)
                if isinstance(value, int):
                    metadata[key] = metadata.get(key, 0) + value
    model = envelope.get("model")
    if isinstance(model, str):
        metadata["model"] = model
    duration_ms = envelope.get("duration_ms")
    if isinstance(duration_ms, int | float):
        metadata["duration_ms"] = duration_ms
    return cost_usd, metadata if (cost_usd is not None or len(metadata) > 1) else None
