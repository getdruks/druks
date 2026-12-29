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
    McpServer,
)
from druks.sandbox.layout import get_remote_home, get_runs_root, get_work_root
from druks.settings import get_settings
from druks.user_settings.datastructures import list_efforts_down_from

from . import exceptions
from .artifacts import call_dir, write_cost
from .base import Harness
from .datastructures import Manifest
from .subprocess import read_result_json

logger = logging.getLogger(__name__)

_ABORT_MARGIN_SECONDS = 5
_WRAPPER = (Path(__file__).parent / "opencode_wrapper.sh").read_text()
_PLUGIN = (Path(__file__).parent / "opencode_output.ts").read_text()
_ERROR_TYPES = {
    "provider.auth": exceptions.HarnessNotConnectedError,
    "provider.rate-limit": exceptions.HarnessRateLimitError,
    "provider.quota": exceptions.HarnessUsageLimitError,
    # The limits of OpenCode's own provider, which a key of that provider reaches.
    "provider.free-limit": exceptions.HarnessUsageLimitError,
    "provider.go-limit": exceptions.HarnessUsageLimitError,
    "provider.budget-limit": exceptions.HarnessUsageLimitError,
    "provider.internal": exceptions.HarnessOverloadedError,
    "provider.timeout": exceptions.HarnessOverloadedError,
}


def _get_provider_config(provider: str, identity: dict) -> dict:
    """OpenCode takes a key from the environment only for a provider with one variable.
    The key of a directory provider names its variable in ``identity``."""
    if key_variable := identity.get("key_variable"):
        return {"provider": {provider: {"options": {"apiKey": f"{{env:{key_variable}}}"}}}}
    return {}


def _get_spend(info: dict) -> dict[str, Any]:
    tokens = info["tokens"]
    return {
        "cost_usd": float(info["cost"]),
        "input_tokens": tokens["input"],
        "output_tokens": tokens["output"],
        "reasoning_tokens": tokens["reasoning"],
        "cached_input_tokens": tokens["cache"]["read"],
        "cache_creation_tokens": tokens["cache"]["write"],
    }


class OpenCodeHarness(Harness):
    name = "opencode"
    billing_options = frozenset({"api_key"})
    has_directory_providers = True
    default_model = "anthropic/claude-sonnet-4-6"
    command = "opencode"
    # The wrapper prints nothing until the session ends. It owns an earlier deadline, so it
    # can interrupt the OpenCode session cleanly.
    first_byte_seconds = None
    adapter_command = (command, "acp")
    # Without --standalone, `run` uses the background service of OpenCode when one is up,
    # with the database of that service.
    reply_command = (command, "run", "--standalone")
    skills_folder = ".config/opencode/skills"
    session_filename = "export.json"
    # OpenCode runs the keys of many providers. Most answer used-up credit with the status
    # 402, "Payment Required". The words are for an answer with another status, and for a
    # chat turn.
    credit_markers = (
        *Harness.credit_markers,
        "http 402",
        "insufficient balance",
        "insufficient credits",
    )
    # OpenRouter also answers 402 when too many requests run at once. That ends by itself.
    other_limit_markers = (*Harness.other_limit_markers, "in_flight_budget")
    # A call reads the type of OpenCode's error. A chat turn carries only the message of the
    # provider's error: the adapter drops its HTTP status. OpenCode writes "Authentication
    # required" for a refused key and "Quota exceeded" for a used-up quota. A bare "429" is no
    # marker: it also matches a count such as 14290 tokens.
    failure_markers = {
        "authentication required": exceptions.HarnessAuthError,
        "quota": exceptions.HarnessUsageLimitError,
        "rate limit": exceptions.HarnessRateLimitError,
        "rate_limit": exceptions.HarnessRateLimitError,
        "too many requests": exceptions.HarnessRateLimitError,
    }

    @classmethod
    def list_mcp_calls(cls, tool_calls: list[dict], server: str) -> list[tuple[str, dict]]:
        """The adapter reports no name. Its title is the name that OpenCode gives the tool."""
        prefix = f"{server}_"
        return [
            (title.removeprefix(prefix), call.get("rawInput", {}))
            for call in tool_calls
            if (title := call.get("title") or "").startswith(prefix)
        ]

    @classmethod
    def get_web_tool(cls, tool_call: dict) -> str | None:
        """The adapter gives webfetch the kind fetch. websearch keeps its name as its
        title."""
        if tool_call.get("kind") == "fetch":
            return "webfetch"
        if tool_call.get("title") == "websearch":
            return "websearch"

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
        """The adapter reads no _meta: the config rides OPENCODE_CONFIG_CONTENT, and a mode
        is an agent. A database under the conversation root keeps its session apart. The model
        and the key's variable ride the global config file, which the naming call reads too.
        OpenCode calls a server that ACP names through its code tool, whose title names no
        tool, so the servers ride the config, where code mode is off. The bridge fills their
        placeholders, as in every env value."""
        config_schema = "https://opencode.ai/config.json"
        # OpenCode replaces a model that its model list lacks with a model of its own hosted
        # provider, which needs no key. With one provider enabled, every call stays on the
        # configured key. OpenCode rewrites a global config file that has no $schema.
        provider = model.partition("/")[0]
        global_config = {
            "$schema": config_schema,
            "enabled_providers": [provider],
            "model": model,
            **_get_provider_config(provider, identity),
        }
        files = {f"{sandbox_home}/.config/opencode/opencode.json": json.dumps(global_config)}
        mcp = {
            server["name"]: {
                "type": "remote",
                "url": server["url"],
                "headers": server["headers"],
                # Druks owns the credential of each server; OpenCode starts no OAuth for one.
                "oauth": False,
                "codemode": False,
            }
            for server in mcp_servers
        }
        config: dict[str, object] = {"$schema": config_schema, "mcp": mcp}
        if account_type == AccountKind.OPERATOR:
            files[f"{conversation_root}/instructions.md"] = prompt
            config |= {
                "instructions": [f"{conversation_root}/instructions.md"],
                "permission": "allow",
            }
            mode = "build"
        else:
            # A subagent runs as an agent of its own, with every tool: these rules do not reach it.
            denied = (
                "edit",
                "bash",
                "read",
                "glob",
                "grep",
                "list",
                "webfetch",
                "websearch",
                "task",
            )
            permission = json.dumps(dict.fromkeys(denied, "deny"))
            agent = f"---\nmode: primary\npermission: {permission}\n---\n{prompt}\n"
            files[f"{conversation_root}/.opencode/agents/druks.md"] = agent
            mode = "druks"
        return {
            "meta": {},
            "env": {
                "OPENCODE_CONFIG_CONTENT": json.dumps(config, sort_keys=True),
                "OPENCODE_DB": f"{conversation_root}/opencode.db",
            },
            "files": files,
            "mode": mode,
            "model": model,
            "mcpServers": [],
            "options": {"model": "model", "effort": "effort"},
            "sessionFiles": [f"{conversation_root}/opencode.db*"],
        }

    async def build_invocation(
        self,
        manifest: Manifest,
        *,
        prompt: str,
        schema: dict[str, object],
        run_id: str,
        ssh_username: str,
        # The directory that the agent works in. Empty for the work root of the box.
        work_root: str = "",
        include_plugins: bool = True,
        add_dirs: tuple[str, ...] = (),
        extra_env: dict[str, str] | None = None,
        mcp_servers: tuple[McpServer, ...] = (),
        identity: dict | None = None,
        include_apps: bool = False,
        timeout: int = Harness.default_timeout,
        hooks: Collection[str] = (),
    ) -> AgentInvocation:
        mcp = {}
        for server in mcp_servers:
            headers = dict(server.headers)
            if server.bearer_token_env_var:
                headers["Authorization"] = f"Bearer {{env:{server.bearer_token_env_var}}}"
            for header, env_var in server.env_headers.items():
                headers[header] = f"{{env:{env_var}}}"
            entry: dict[str, object] = {
                "type": "remote",
                "url": server.url,
                "enabled": True,
                # As in get_acp_session: the agent calls each tool by its name.
                "codemode": False,
            }
            if headers:
                entry["headers"] = headers
            if server.bearer_token_env_var or server.env_headers:
                # Druks owns this server's credential; opencode starts no OAuth for it.
                entry["oauth"] = False
            mcp[server.name] = entry

        provider, _, model = self.model.partition("/")
        run_dir = f"{get_runs_root(ssh_username)}/{run_id}"
        schema_path = f"{run_dir}/schema.json"
        # OpenCode loads a local plugin from a folder.
        plugin_dir = f"{run_dir}/druks-output"
        schema_body = json.dumps(schema, sort_keys=True)
        writes = [
            f"mkdir -p {shlex.quote(plugin_dir)}",
            f"printf %s {shlex.quote(schema_body)} > {shlex.quote(schema_path)}",
            f"printf %s {shlex.quote(_PLUGIN)} > {shlex.quote(f'{plugin_dir}/index.ts')}",
        ]
        env = {
            **(extra_env or {}),
            "DRUKS_RUN_DIR": run_dir,
            # A database of its own: on a box that runs every call of a run, an import leaves
            # the messages of a session that the database holds, such as a failed call's.
            "OPENCODE_DB": f"{run_dir}/opencode.db",
            # One enabled provider, as in get_acp_session.
            "OPENCODE_CONFIG_CONTENT": json.dumps(
                {
                    "$schema": "https://opencode.ai/config.json",
                    "enabled_providers": [provider],
                    "mcp": mcp,
                    "plugins": [plugin_dir],
                    # Nobody answers a question in a call. OpenCode's own defaults ask, and
                    # the question tool waits for a person; the last matching rule wins.
                    "permission": {"*": "allow", "question": "deny"},
                    **_get_provider_config(provider, identity or {}),
                },
                sort_keys=True,
            ),
            "DRUKS_SCHEMA_PATH": schema_path,
            "DRUKS_RESULT_PATH": f"{run_dir}/output.json",
            "DRUKS_DONE_PATH": f"{run_dir}/done",
            "DRUKS_PROVIDER": provider,
            "DRUKS_MODEL": model,
            "DRUKS_EFFORTS": json.dumps(list_efforts_down_from(self.effort)),
            "DRUKS_WORK_ROOT": work_root or get_work_root(ssh_username),
            "DRUKS_DEADLINE_SECONDS": str(max(1, timeout - _ABORT_MARGIN_SECONDS)),
        }
        if "after_agent" in hooks:
            writes.append(self.write_after_agent_hook(run_dir))
            env["DRUKS_AFTER_AGENT"] = self.after_agent_hook_path(run_dir)
        wrapper = "".join(f"{write} || exit $?\n" for write in writes) + _WRAPPER
        home = (
            HomeCopy(
                ".config/opencode/AGENTS.md",
                get_settings().harness_config_root / self.name / "AGENTS.md",
            ),
            HomeCopy(self.skills_folder, get_settings().skills_dir, members=manifest.skills),
        )
        copy = None
        if self.continued_session:
            in_vm_copy = f"{run_dir}/continued-{self.session_filename}"
            in_home = in_vm_copy.removeprefix(f"{get_remote_home(ssh_username)}/")
            copy = HomeCopy(in_home, self.continued_session)
            env["DRUKS_CONTINUED_SESSION"] = in_vm_copy
        return AgentInvocation(
            name=self.name,
            args=("sh", "-c", wrapper),
            stdin=prompt.encode("utf-8"),
            credentials=Credentials(home=home, continued_session=copy),
            env=env,
            extra_artifact_filenames=(
                "opencode.log",
                "messages.jsonl",
                self.session_filename,
                "output.json",
            ),
        )

    def parse(self, result: HarnessRunResult, *, artifact_dir: Path, run_id: str) -> Any:
        try:
            info = json.loads(result.stdout)["info"]
            spend = _get_spend(info)
            # OpenCode counts the spend of a session since it began. The wrapper starts a new
            # session for a call that continues a session of OpenCode 1.
            if self.continued_session:
                continued = json.loads(self.continued_session.read_text())["info"]
                if continued["id"] == info["id"]:
                    before = _get_spend(continued)
                    spend = {name: spend[name] - before[name] for name in spend}
            cost_usd = spend.pop("cost_usd")
            metadata = {"provider": self.name, "model": self.model, **spend}
            output_dir = call_dir(artifact_dir, run_id)
            write_cost(output_dir, cost_usd=cost_usd, metadata=metadata)
            # The kill caused whatever opencode reports after it.
            if result.timed_out:
                self.check_returncode(result)
            if result.returncode == 124:
                raise exceptions.HarnessTimeoutError(
                    "opencode hit the agent deadline; the session was interrupted."
                )
            if failure := info["error"]:
                detail = f"{failure['type']}: {failure['message']}"
                # OpenCode keeps the provider's answer beside its own message. Only that
                # answer tells used-up credit from a quota that ends by itself.
                answer = failure.get("response", {}).get("body", "")
                status = failure.get("status")
                reason = self.classify_failure(f"{detail} HTTP {status} {answer}")
                if reason is exceptions.HarnessCreditError:
                    raise reason(detail)
                if failure["type"] in _ERROR_TYPES:
                    raise _ERROR_TYPES[failure["type"]](detail)
                if limit := self.classify_failure(detail):
                    raise limit(detail)
                # The provider's own words need not name the limit.
                if status == 429:
                    raise exceptions.HarnessRateLimitError(detail)
                raise exceptions.HarnessError(detail)
            self.check_returncode(result)
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            if result.timed_out:
                self.check_returncode(result)
            if result.returncode == 124:
                raise exceptions.HarnessTimeoutError(
                    "opencode hit the agent deadline; the session was interrupted."
                ) from error
            try:
                self.check_returncode(result)
            except exceptions.HarnessError as process_error:
                raise exceptions.HarnessInvalidOutputError(str(process_error)) from error
            raise exceptions.HarnessInvalidOutputError(
                "opencode wrote no usable response.",
            ) from error

        output_path = output_dir / "output.json"
        payload = read_result_json(output_path, name=self.name)
        output_path.write_text(json.dumps(payload, indent=2, sort_keys=True))
        return payload
