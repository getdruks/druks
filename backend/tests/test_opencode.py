import json
import os
import subprocess
from pathlib import Path

import pytest
from druks.accounts.enums import AccountKind
from druks.harnesses import opencode
from druks.harnesses.artifacts import read_cost
from druks.harnesses.base import Harness
from druks.harnesses.datastructures import Manifest
from druks.harnesses.exceptions import (
    HarnessCreditError,
    HarnessError,
    HarnessInvalidOutputError,
    HarnessNotConnectedError,
    HarnessOverloadedError,
    HarnessRateLimitError,
    HarnessTimeoutError,
    HarnessUsageLimitError,
)
from druks.harnesses.opencode import OpenCodeHarness
from druks.harnesses.registry import get_harness
from druks.sandbox.datastructures import HarnessRunResult, HomeCopy, McpServer
from druks.settings import get_settings
from pydantic import BaseModel

# A manifest for a call with no skills.
_MANIFEST = Manifest(model="", harness="", mcp_servers=(), skills=())


_MODEL = OpenCodeHarness.default_model
_API_KEY = "sk-opencode-secret"  # nosec B105


class _Contract(BaseModel):
    answer: str
    count: int


def _harness(effort: str | None = None, continued_session: Path | None = None) -> OpenCodeHarness:
    return OpenCodeHarness(
        model=_MODEL,
        fast_mode=False,
        effort=effort,
        continued_session=continued_session,
    )


def test_class_facts_and_registration() -> None:
    assert get_harness("opencode") is OpenCodeHarness
    assert OpenCodeHarness.command == "opencode"
    assert OpenCodeHarness.provider is None
    assert OpenCodeHarness.billing_options == {"api_key"}
    assert OpenCodeHarness.first_byte_seconds is None
    assert OpenCodeHarness.reply_command == ("opencode", "run", "--standalone")
    assert "_model_discovery_request" not in OpenCodeHarness.__dict__
    assert "_usage_request" not in OpenCodeHarness.__dict__


def _stdout(*, error: dict[str, object] | None = None, cost: float = 0.0) -> bytes:
    """What the wrapper prints: the spend of the session, and the error of its last turn."""
    info = {
        "id": "ses-1",
        "error": error,
        "cost": cost,
        "tokens": {"input": 120, "output": 30, "reasoning": 4, "cache": {"read": 20, "write": 10}},
    }
    return json.dumps({"info": info}).encode()


def _write_result(tmp_path: Path, result: dict) -> None:
    (tmp_path / "run-1").mkdir(exist_ok=True)
    (tmp_path / "run-1" / "output.json").write_text(json.dumps(result))


async def test_build_invocation_uses_env_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = McpServer(
        name="github",
        url="https://api.example.test/mcp",
        bearer_token_env_var="MCP_GITHUB_TOKEN",
        env_headers={"X-Trace-Key": "MCP_TRACE_KEY"},
    )
    schema = {"type": "object", "properties": {"answer": {"type": "string"}}}
    invocation = await _harness().build_invocation(
        Manifest(model="", harness="", mcp_servers=(), skills=("a", "b")),
        prompt="A large prompt stays on stdin.",
        schema=schema,
        run_id="run-1",
        ssh_username="exedev",
        extra_env={"MCP_GITHUB_TOKEN": "mcp-secret", "MCP_TRACE_KEY": "trace-secret"},
        mcp_servers=(server,),
        timeout=60,
    )

    assert invocation.name == "opencode"
    assert invocation.args[:2] == ("sh", "-c")
    wrapper = invocation.args[2]
    run_dir = "/home/exedev/work/runs/run-1"
    assert invocation.stdin == b"A large prompt stays on stdin."
    assert invocation.credentials.home[-1] == HomeCopy(
        ".config/opencode/skills", get_settings().skills_dir, members=("a", "b")
    )
    env = invocation.env
    assert env is not None
    # The key is a placeholder in the VM environment; opencode reads it from there.
    assert "OPENCODE_AUTH_CONTENT" not in env
    assert env["DRUKS_RUN_DIR"] == run_dir
    assert env["DRUKS_SCHEMA_PATH"] == f"{run_dir}/schema.json"
    assert env["DRUKS_RESULT_PATH"] == f"{run_dir}/output.json"
    assert env["DRUKS_DONE_PATH"] == f"{run_dir}/done"
    assert env["DRUKS_PROVIDER"] == "anthropic"
    assert env["DRUKS_MODEL"] == "claude-sonnet-4-6"
    assert env["DRUKS_WORK_ROOT"] == "/home/exedev/work"
    assert env["DRUKS_DEADLINE_SECONDS"] == "55"
    config = json.loads(env["OPENCODE_CONFIG_CONTENT"])
    assert config["enabled_providers"] == ["anthropic"]
    assert config["plugins"] == [f"{run_dir}/druks-output"]
    # Nobody answers in a call: no rule asks, and the question tool is off.
    assert list(config["permission"].items()) == [("*", "allow"), ("question", "deny")]
    assert config["mcp"]["github"]["headers"] == {
        "Authorization": "Bearer {env:MCP_GITHUB_TOKEN}",
        "X-Trace-Key": "{env:MCP_TRACE_KEY}",
    }
    # Druks owns the credential, so opencode must not start its own OAuth.
    assert config["mcp"]["github"]["oauth"] is False
    # With code mode, the agent must write code to call a tool.
    assert config["mcp"]["github"]["codemode"] is False
    assert _API_KEY not in wrapper
    assert "mcp-secret" not in env["OPENCODE_CONFIG_CONTENT"]
    assert "trace-secret" not in env["OPENCODE_CONFIG_CONTENT"]
    syntax = subprocess.run(
        ["sh", "-n", "-c", wrapper],
        check=False,
        capture_output=True,
        text=True,
    )
    assert syntax.returncode == 0, syntax.stderr


async def test_the_call_writes_its_schema_and_plugin_into_the_run_directory(
    tmp_path: Path,
) -> None:
    schema = {"type": "object", "properties": {"answer": {"type": "string"}}}
    invocation = await _harness().build_invocation(
        _MANIFEST, prompt="Run it.", schema=schema, run_id="run-1", ssh_username="exedev"
    )
    run_dir = "/home/exedev/work/runs/run-1"
    wrapper = invocation.args[2]
    writes = wrapper[: wrapper.index("# One structured opencode call")]

    subprocess.run(
        ["sh", "-c", writes.replace(run_dir, str(tmp_path))], check=True, capture_output=True
    )

    assert json.loads((tmp_path / "schema.json").read_text()) == schema
    plugin = Path(opencode.__file__).with_name("opencode_output.ts").read_text()
    assert (tmp_path / "druks-output" / "index.ts").read_text() == plugin


async def test_third_party_invocation_keeps_provider_key_and_model_namespace() -> None:
    harness = OpenCodeHarness(
        model="openrouter/anthropic/claude-sonnet-4",
        fast_mode=False,
        effort=None,
    )

    invocation = await harness.build_invocation(
        _MANIFEST,
        prompt="Run it.",
        schema={"type": "object"},
        run_id="run-openrouter",
        ssh_username="exedev",
    )

    assert invocation.env is not None
    assert "OPENCODE_AUTH_CONTENT" not in invocation.env
    assert invocation.env["DRUKS_PROVIDER"] == "openrouter"
    assert invocation.env["DRUKS_MODEL"] == "anthropic/claude-sonnet-4"


async def test_a_directory_key_reaches_opencode_through_its_variable() -> None:
    identity = {"key_variable": "INFOMANIAK_API_KEY"}
    expected = {"infomaniak": {"options": {"apiKey": "{env:INFOMANIAK_API_KEY}"}}}
    harness = OpenCodeHarness(model="infomaniak/qwen3", fast_mode=False, effort=None)

    invocation = await harness.build_invocation(
        _MANIFEST,
        prompt="Run it.",
        schema={"type": "object"},
        run_id="run-infomaniak",
        ssh_username="exedev",
        identity=identity,
    )
    session = OpenCodeHarness.get_acp_session(
        AccountKind.OPERATOR,
        "infomaniak/qwen3",
        "Be kind.",
        identity,
        "/home/druks",
        "/root/one",
        mcp_servers=[],
    )

    assert invocation.env
    assert json.loads(invocation.env["OPENCODE_CONFIG_CONTENT"])["provider"] == expected
    assert (
        json.loads(session["files"]["/home/druks/.config/opencode/opencode.json"])["provider"]
        == expected
    )


async def test_a_hooked_call_writes_the_hook_and_names_it() -> None:
    invocation = await _harness().build_invocation(
        _MANIFEST,
        prompt="Run it.",
        schema={"type": "object"},
        run_id="run-1",
        ssh_username="exedev",
        hooks=("after_agent",),
    )

    wrapper = invocation.args[2]
    hook = Harness.after_agent_hook_path("/home/exedev/work/runs/run-1")
    assert f"> {hook} || exit $?" in wrapper
    assert invocation.env is not None
    assert invocation.env["DRUKS_AFTER_AGENT"] == hook
    syntax = subprocess.run(
        ["sh", "-n", "-c", wrapper], check=False, capture_output=True, text=True
    )
    assert syntax.returncode == 0, syntax.stderr


# A server of OpenCode 2, and an agent that answers each prompt: it writes turn-<n>.result as
# its result, and the plugin's done file. With the file subagent, the session goes idle once
# while its subagent runs, and the plugin writes the done file at the second wait; with the
# file endless as well, never. A failed turn runs no idle hook, so it writes no done file.
# With the file late, a turn starts after the first wait, which returns at once, and until it
# ends the session reads as before.answer; the turn ends at the second wait.
_FAKE_CURL = r"""#!/bin/sh
method=GET
url=""
body=""
query=""
while [ $# -gt 0 ]; do
  case "$1" in
    -X) method=$2; shift ;;
    -u|-H|--max-time) shift ;;
    --data-urlencode) query="$query&$2"; shift ;;
    --data-binary) body=$(cat); shift ;;
    http*) url=$1 ;;
  esac
  shift
done
cd "$DRUKS_RUN_DIR" || exit 1
path=${url#http://127.0.0.1:4096}
end_turn() {
  turn=$(wc -l < prompts.jsonl | tr -d ' ')
  if [ -e "turn-$turn.result" ]; then cp "turn-$turn.result" "$DRUKS_RESULT_PATH"; fi
  if [ ! -e subagent ] && [ ! -e failed ]; then touch "$DRUKS_DONE_PATH"; fi
}
case "$method $path" in
  "GET /api/model")
    [ -e models.answer ] || exit 22
    if [ -e models.loading ]; then rm models.loading; echo '{"data": []}'; exit 0; fi
    cat models.answer ;;
  "POST /api/session")
    printf '%s\n' "$body" >> created.jsonl
    echo '{"data": {"id": "ses-1"}}' ;;
  "POST /api/experimental/session/import")
    printf '%s\n' "$body" >> imported.jsonl
    printf '%s' "$body" | jq -c '{data: {id: .info.id}}' ;;
  "POST /api/session/"*/model) printf '%s\n' "$body" >> switched.jsonl ;;
  "POST /api/session/"*/prompt)
    printf '%s' "$body" | jq -c --arg path "$path" '. + {path: $path}' >> prompts.jsonl
    rm -f waited ended
    if [ ! -e late ]; then end_turn; fi
    echo '{"data": {"time": {"created": 1000}}}' ;;
  "POST /api/experimental/session/"*/wait)
    echo x >> waits
    if [ -e late ]; then
      if [ -e waited ]; then end_turn; touch ended; else touch waited; fi
    fi
    if [ -e subagent ] && [ ! -e endless ] && [ "$(wc -l < waits)" -ge 2 ]; then
      touch "$DRUKS_DONE_PATH"
    fi
    exit "$(cat wait.status)" ;;
  "POST /api/session/"*/interrupt) touch interrupted; echo '{"interrupted": true}' ;;
  "GET /api/session") cat children.answer ;;
  "GET /api/session/"*/message)
    # Unfiltered, the newest message is the agent's, not the idle message with the error.
    case "$query" in
      *type=idle*) cat idle.answer ;;
      *) echo '{"data": [{"type": "assistant"}]}' ;;
    esac ;;
  "GET /api/experimental/session/"*/export)
    if [ -e killed ]; then kill -9 0; fi
    id=${path#/api/experimental/session/}
    jq -c '{data: .}' "export-${id%/export}.answer" 2>/dev/null || { echo '{}'; exit 22; } ;;
  "GET /api/session/"*)
    if [ -e late ] && [ ! -e ended ]; then cat before.answer; else cat session.answer; fi ;;
  *) echo "unexpected request: $method $path" >&2; exit 2 ;;
esac
"""

_FAKE_OPENCODE = r"""#!/bin/sh
case "$1" in
  serve) echo "server listening on http://127.0.0.1:4096" ;;
esac
"""

_SESSION = {
    "id": "ses-1",
    "cost": 0.75,
    "tokens": {"input": 240, "output": 60, "reasoning": 8, "cache": {"read": 40, "write": 20}},
    "outcome": "succeeded",
    "time": {"busy": 2000, "idle": 3000},
}
_CHILD_SESSION = {
    "id": "ses-2",
    "parentID": "ses-1",
    "cost": 0.5,
    "tokens": {"input": 100, "output": 20, "reasoning": 3, "cache": {"read": 5, "write": 2}},
}
_EXPORT = {"info": _SESSION, "messages": [{"id": "msg-1", "type": "user"}]}
_CHILD_EXPORT = {"info": _CHILD_SESSION, "messages": [{"id": "msg-2", "type": "user"}]}
_SUCCEEDED = {"type": "idle", "outcome": "succeeded"}
_RESULT = {"answer": "done", "count": 3}


async def _run_wrapper(
    tmp_path: Path,
    *,
    results: tuple[dict, ...] = (_RESULT, _RESULT),
    session: dict = _SESSION,
    session_before_turn: dict | None = None,
    idle: dict = _SUCCEEDED,
    wait_status: int = 0,
    effort: str | None = None,
    models: list[dict] | None = None,
    is_loading_models: bool = False,
    has_subagent: bool = False,
    is_endless: bool = False,
    deadline_seconds: int | None = None,
    continued_session: Path | None = None,
    exports: dict[str, dict] | None = None,
    is_killed_at_export: bool = False,
) -> subprocess.CompletedProcess[bytes]:
    invocation = await _harness(effort, continued_session).build_invocation(
        _MANIFEST,
        prompt="Run it.",
        schema={"type": "object"},
        run_id="run-1",
        ssh_username="exedev",
        hooks=("after_agent",),
    )
    assert invocation.env is not None
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "curl").write_text(_FAKE_CURL)
    (tools / "opencode").write_text(_FAKE_OPENCODE)
    (tools / "node").write_text("#!/bin/sh\nexit 127\n")
    for tool in tools.iterdir():
        tool.chmod(0o755)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    hook = run_dir / "hook.sh"
    hook.write_text('cat "$(dirname "$0")/after_agent.answer"')
    (run_dir / "after_agent.answer").write_text("Run the tests.")
    for turn, result in enumerate(results, start=1):
        (run_dir / f"turn-{turn}.result").write_text(json.dumps(result))
    (run_dir / "wait.status").write_text(str(wait_status))
    (run_dir / "session.answer").write_text(json.dumps({"data": session}))
    if session_before_turn:
        (run_dir / "before.answer").write_text(json.dumps({"data": session_before_turn}))
        (run_dir / "late").touch()
    (run_dir / "children.answer").write_text(json.dumps({"data": [_CHILD_SESSION]}))
    (run_dir / "idle.answer").write_text(json.dumps({"data": [idle]}))
    if models:
        (run_dir / "models.answer").write_text(json.dumps({"data": models}))
    if is_loading_models:
        (run_dir / "models.loading").touch()
    if has_subagent:
        (run_dir / "subagent").touch()
    if is_endless:
        (run_dir / "endless").touch()
    if session["outcome"] == "failed":
        (run_dir / "failed").touch()
    if is_killed_at_export:
        (run_dir / "killed").touch()
    if exports is None:
        exports = {"ses-1": _EXPORT, "ses-2": _CHILD_EXPORT}
    for session_id, export in exports.items():
        (run_dir / f"export-{session_id}.answer").write_text(json.dumps(export))
    env = {
        **invocation.env,
        "DRUKS_RUN_DIR": str(run_dir),
        "DRUKS_RESULT_PATH": str(run_dir / "output.json"),
        "DRUKS_DONE_PATH": str(run_dir / "done"),
        "DRUKS_AFTER_AGENT": str(hook),
        "PATH": f"{tools}:{os.environ['PATH']}",
    }
    if continued_session:
        env["DRUKS_CONTINUED_SESSION"] = str(continued_session)
    if deadline_seconds:
        env["DRUKS_DEADLINE_SECONDS"] = str(deadline_seconds)
    # The harness writes its files into the run directory of the box first; this run brings
    # its own.
    wrapper = invocation.args[2]
    wrapper = wrapper[wrapper.index("# One structured opencode call") :]

    # A session of its own, so that a kill of the process group ends only this run.
    return subprocess.run(
        ["sh", "-c", wrapper],
        input=b"Do it.",
        env=env,
        capture_output=True,
        check=False,
        start_new_session=True,
    )


def _read_lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def _parse(
    tmp_path: Path, run: subprocess.CompletedProcess[bytes], harness: OpenCodeHarness | None = None
) -> object:
    """Parse a run of the wrapper with the result file that the box returns."""
    result = tmp_path / "run" / "output.json"
    if result.exists():
        _write_result(tmp_path, json.loads(result.read_text()))
    return (harness or _harness()).parse(
        HarnessRunResult(returncode=run.returncode, stdout=run.stdout, stderr=run.stderr),
        artifact_dir=tmp_path,
        run_id="run-1",
    )


async def test_the_wrapper_sends_each_turn_without_node(tmp_path: Path) -> None:
    run = await _run_wrapper(tmp_path, results=({"answer": "first", "count": 1}, _RESULT))

    assert run.returncode == 0, run.stderr
    run_dir = tmp_path / "run"
    [created] = _read_lines(run_dir / "created.jsonl")
    assert created == {
        "title": "druks",
        "model": {"providerID": "anthropic", "id": "claude-sonnet-4-6"},
        "location": {"directory": "/home/exedev/work"},
    }
    assert _read_lines(run_dir / "prompts.jsonl") == [
        {"text": "Do it.", "path": "/api/session/ses-1/prompt"},
        {"text": "Run the tests.", "path": "/api/session/ses-1/prompt"},
    ]
    # The after-agent message asks for a new result, which replaces the first.
    assert _parse(tmp_path, run) == _RESULT
    assert json.loads((tmp_path / "run-1" / "cost.json").read_text()) == {
        "cost_usd": 1.25,
        "metadata": {
            "provider": "opencode",
            "model": _MODEL,
            "input_tokens": 340,
            "output_tokens": 80,
            "reasoning_tokens": 11,
            "cached_input_tokens": 45,
            "cache_creation_tokens": 22,
        },
    }


async def test_the_after_agent_turn_needs_a_result_of_its_own(tmp_path: Path) -> None:
    run = await _run_wrapper(tmp_path, results=(_RESULT,))

    assert run.returncode == 0, run.stderr
    with pytest.raises(HarnessInvalidOutputError, match="did not write result JSON"):
        _parse(tmp_path, run)


@pytest.mark.parametrize(
    "time",
    [
        # Not started: the turn before, of an earlier call that failed, is the last one.
        {"busy": 500, "idle": 600},
        # Running: idle still holds the end of the turn before.
        {"busy": 2000, "idle": 600},
    ],
)
async def test_the_wrapper_waits_for_a_turn_that_has_not_ended(
    tmp_path: Path, time: dict[str, int]
) -> None:
    before = _SESSION | {"outcome": "failed", "time": time}

    run = await _run_wrapper(tmp_path, session_before_turn=before)

    assert run.returncode == 0, run.stderr
    # Each turn writes its own result: the after-agent turn does not end on the first one's.
    assert _parse(tmp_path, run) == _RESULT


async def test_the_wrapper_waits_for_the_end_of_a_subagent(tmp_path: Path) -> None:
    run = await _run_wrapper(tmp_path, has_subagent=True)

    assert run.returncode == 0, run.stderr
    # The first wait returns while the subagent runs: the session is idle, and its turn
    # succeeded. The after-agent turn waits once more.
    assert (tmp_path / "run" / "waits").read_text().count("x") == 3
    assert _parse(tmp_path, run) == _RESULT


async def test_the_wrapper_saves_the_messages_of_the_session_and_of_its_subagents(
    tmp_path: Path,
) -> None:
    await _run_wrapper(tmp_path)

    lines = _read_lines(tmp_path / "run" / "messages.jsonl")
    assert [line["id"] for line in lines] == ["msg-1", "msg-2"]


@pytest.mark.parametrize(
    ("session", "idle", "returncode"),
    [
        (_SESSION, _SUCCEEDED, 0),
        (
            _SESSION | {"outcome": "failed"},
            {"type": "idle", "outcome": "failed", "error": {"type": "unknown", "message": "x"}},
            1,
        ),
    ],
)
async def test_the_wrapper_saves_the_session_of_the_call(
    tmp_path: Path, session: dict, idle: dict, returncode: int
) -> None:
    run = await _run_wrapper(tmp_path, results=(), session=session, idle=idle)

    assert run.returncode == returncode, run.stderr
    assert json.loads((tmp_path / "run" / "export.json").read_text()) == _EXPORT
    assert not (tmp_path / "run" / "imported.jsonl").exists()
    assert (tmp_path / "run" / "created.jsonl").exists()


async def test_a_failed_turn_fails_the_call_with_its_error(tmp_path: Path) -> None:
    failure = {"type": "provider.auth", "message": "invalid x-api-key", "status": 401}
    run = await _run_wrapper(
        tmp_path,
        results=(),
        session=_SESSION | {"outcome": "failed"},
        idle={"type": "idle", "outcome": "failed", "error": failure},
    )

    assert run.returncode == 1, run.stderr
    # A failed turn writes no done file, and the wrapper sends no after-agent message.
    assert len(_read_lines(tmp_path / "run" / "prompts.jsonl")) == 1
    with pytest.raises(HarnessNotConnectedError, match="invalid x-api-key"):
        _parse(tmp_path, run)


async def test_a_failed_export_leaves_no_session_and_fails_no_call(tmp_path: Path) -> None:
    run = await _run_wrapper(tmp_path, exports={"ses-2": _CHILD_EXPORT})

    assert run.returncode == 0, run.stderr
    assert not (tmp_path / "run" / "export.json").exists()
    lines = _read_lines(tmp_path / "run" / "messages.jsonl")
    assert [line["id"] for line in lines] == ["msg-2"]


def _write_continued(tmp_path: Path, info: dict, messages: list[dict]) -> Path:
    continued = tmp_path / "continued-export.json"
    continued.write_text(json.dumps({"info": info, "messages": messages}))
    return continued


_EARLIER = {
    "id": "ses-0",
    "cost": 0.25,
    "tokens": {"input": 40, "output": 10, "reasoning": 1, "cache": {"read": 4, "write": 2}},
}


async def test_the_wrapper_continues_the_session_of_an_earlier_call(tmp_path: Path) -> None:
    continued = _write_continued(tmp_path, _EARLIER, [{"id": "msg-0", "type": "user"}])
    export = {
        "info": _SESSION | {"id": "ses-0"},
        "messages": [{"id": "msg-0", "type": "user"}, {"id": "msg-1", "type": "user"}],
    }

    run = await _run_wrapper(
        tmp_path,
        session=_SESSION | {"id": "ses-0"},
        continued_session=continued,
        exports={"ses-0": export, "ses-2": _CHILD_EXPORT},
    )

    assert run.returncode == 0, run.stderr
    run_dir = tmp_path / "run"
    [imported] = _read_lines(run_dir / "imported.jsonl")
    assert imported["info"] == _EARLIER
    assert imported["location"] == {"directory": "/home/exedev/work"}
    assert _read_lines(run_dir / "switched.jsonl") == [
        {"model": {"providerID": "anthropic", "id": "claude-sonnet-4-6"}}
    ]
    assert not run_dir.joinpath("created.jsonl").exists()
    prompts = _read_lines(run_dir / "prompts.jsonl")
    assert [prompt["path"] for prompt in prompts] == ["/api/session/ses-0/prompt"] * 2
    assert json.loads(run_dir.joinpath("export.json").read_text()) == export
    lines = _read_lines(run_dir / "messages.jsonl")
    assert [line["id"] for line in lines] == ["msg-1", "msg-2"]
    _parse(tmp_path, run, _harness(continued_session=continued))
    assert read_cost(tmp_path / "run-1") == (
        1.0,
        {
            "provider": "opencode",
            "model": _MODEL,
            "input_tokens": 300,
            "output_tokens": 70,
            "reasoning_tokens": 10,
            "cached_input_tokens": 41,
            "cache_creation_tokens": 20,
        },
    )


async def test_a_call_that_continues_a_session_of_opencode_1_starts_a_new_one(
    tmp_path: Path,
) -> None:
    continued = _write_continued(
        tmp_path,
        _EARLIER | {"version": "1.19.6"},
        [{"info": {"id": "msg-0", "sessionID": "ses-0"}, "parts": []}],
    )

    run = await _run_wrapper(tmp_path, continued_session=continued)

    assert run.returncode == 0, run.stderr
    assert not (tmp_path / "run" / "imported.jsonl").exists()
    assert (tmp_path / "run" / "created.jsonl").exists()
    _parse(tmp_path, run, _harness(continued_session=continued))
    # The new session spent all that the call spent.
    cost_usd, _ = read_cost(tmp_path / "run-1")
    assert cost_usd == 1.25


async def test_a_continued_call_gets_a_copy_of_the_session(tmp_path: Path) -> None:
    continued = tmp_path / "export.json"
    invocation = await _harness(continued_session=continued).build_invocation(
        _MANIFEST,
        prompt="Run it.",
        schema={"type": "object"},
        run_id="run-1",
        ssh_username="exedev",
    )

    assert invocation.credentials.continued_session == HomeCopy(
        "work/runs/run-1/continued-export.json", continued
    )
    assert invocation.env is not None
    assert invocation.env["DRUKS_CONTINUED_SESSION"] == (
        "/home/exedev/work/runs/run-1/continued-export.json"
    )
    assert invocation.env["OPENCODE_DB"] == "/home/exedev/work/runs/run-1/opencode.db"
    assert {"export.json", "output.json"} <= set(invocation.extra_artifact_filenames)


@pytest.mark.parametrize(("is_killed", "returncode"), [(False, 124), (True, -9)])
async def test_the_wrapper_records_the_spend_of_a_call_that_hits_the_deadline(
    tmp_path: Path, is_killed: bool, returncode: int
) -> None:
    run = await _run_wrapper(
        tmp_path,
        results=(),
        has_subagent=True,
        wait_status=28,
        is_killed_at_export=is_killed,
    )

    assert run.returncode == returncode, run.stderr
    assert (tmp_path / "run" / "interrupted").exists()
    with pytest.raises(HarnessTimeoutError):
        _harness().parse(
            HarnessRunResult(
                returncode=returncode,
                stdout=run.stdout,
                stderr=run.stderr,
                timed_out=is_killed,
            ),
            artifact_dir=tmp_path,
            run_id="run-1",
        )
    cost_usd, _ = read_cost(tmp_path / "run-1")
    assert cost_usd == 1.25


async def test_the_deadline_holds_while_a_subagent_runs(tmp_path: Path) -> None:
    # The session is idle while its subagent runs, so each wait returns at once.
    run = await _run_wrapper(
        tmp_path, results=(), has_subagent=True, is_endless=True, deadline_seconds=2
    )

    assert run.returncode == 124, run.stderr
    assert (tmp_path / "run" / "interrupted").exists()
    with pytest.raises(HarnessTimeoutError):
        _parse(tmp_path, run)
    cost_usd, _ = read_cost(tmp_path / "run-1")
    assert cost_usd == 1.25


def _models(variants: list[str]) -> list[dict]:
    provider, _, model = _MODEL.partition("/")
    return [
        {"providerID": "openai", "id": model, "variants": [{"id": "max"}]},
        {"providerID": provider, "id": model, "variants": [{"id": name} for name in variants]},
    ]


@pytest.mark.parametrize(
    ("effort", "models", "variant"),
    [
        ("high", _models(["low", "high", "max"]), "high"),
        ("max", _models(["none", "low", "medium", "high", "xhigh"]), "xhigh"),
        ("low", _models(["high", "max"]), None),
    ],
)
async def test_the_wrapper_opens_the_session_at_the_highest_variant_at_or_below_the_effort(
    tmp_path: Path, effort: str, models: list[dict], variant: str | None
) -> None:
    run = await _run_wrapper(tmp_path, effort=effort, models=models)

    assert run.returncode == 0, run.stderr
    [created] = _read_lines(tmp_path / "run" / "created.jsonl")
    assert created["model"].get("variant") == variant


async def test_the_wrapper_waits_for_the_model_list(tmp_path: Path) -> None:
    run = await _run_wrapper(
        tmp_path, effort="high", models=_models(["high"]), is_loading_models=True
    )

    assert run.returncode == 0, run.stderr
    [created] = _read_lines(tmp_path / "run" / "created.jsonl")
    assert created["model"]["variant"] == "high"


async def test_the_wrapper_fails_when_it_cannot_read_the_variants(tmp_path: Path) -> None:
    run = await _run_wrapper(tmp_path, effort="high")

    assert run.returncode == 22
    assert not (tmp_path / "run" / "created.jsonl").exists()


def test_parse_returns_contract_and_writes_cost_sidecars(tmp_path: Path) -> None:
    _write_result(tmp_path, _RESULT)

    output = _harness().parse(
        HarnessRunResult(returncode=0, stdout=_stdout(), stderr=b""),
        artifact_dir=tmp_path,
        run_id="run-1",
    )

    assert _Contract.model_validate(output) == _Contract(answer="done", count=3)
    assert json.loads((tmp_path / "run-1" / "output.json").read_text()) == _RESULT
    assert json.loads((tmp_path / "run-1" / "cost.json").read_text()) == {
        "cost_usd": 0.0,
        "metadata": {
            "provider": "opencode",
            "model": _MODEL,
            "input_tokens": 120,
            "output_tokens": 30,
            "reasoning_tokens": 4,
            "cached_input_tokens": 20,
            "cache_creation_tokens": 10,
        },
    }


@pytest.mark.parametrize(
    ("stdout", "expected_cost"),
    [
        (b"", None),
        (b"not-json", None),
        (_stdout(error={"message": "no type"}, cost=0.25), 0.25),
        # The agent never called submit_result, also after the reminders.
        (_stdout(cost=0.25), 0.25),
    ],
)
def test_parse_rejects_unusable_stdout(
    tmp_path: Path, stdout: bytes, expected_cost: float | None
) -> None:
    with pytest.raises(HarnessInvalidOutputError):
        _harness().parse(
            HarnessRunResult(returncode=0, stdout=stdout, stderr=b""),
            artifact_dir=tmp_path,
            run_id="run-1",
        )

    cost_usd, _ = read_cost(tmp_path / "run-1")
    assert cost_usd == expected_cost


def test_parse_maps_the_deadline_exit_to_timeout(tmp_path: Path) -> None:
    with pytest.raises(HarnessTimeoutError, match="deadline"):
        _harness().parse(
            HarnessRunResult(returncode=124, stdout=b"", stderr=b"session interrupted\n"),
            artifact_dir=tmp_path,
            run_id="run-1",
        )


@pytest.mark.parametrize(
    ("stdout", "expected_cost"),
    [
        # The turn the kill cut short: its error is the kill's doing.
        (_stdout(error={"type": "aborted", "message": "Step interrupted"}, cost=0.5), 0.5),
        # No usable response: not a retried invalid output.
        (b"", None),
    ],
)
def test_parse_fails_a_killed_run_with_its_timeout(
    tmp_path: Path, stdout: bytes, expected_cost: float | None
) -> None:
    with pytest.raises(HarnessTimeoutError, match="opencode timed out"):
        _harness().parse(
            HarnessRunResult(returncode=143, stdout=stdout, stderr=b"", timed_out=True),
            artifact_dir=tmp_path,
            run_id="run-1",
        )

    cost_usd, _ = read_cost(tmp_path / "run-1")
    assert cost_usd == expected_cost


def test_parse_includes_stderr_when_failed_process_wrote_no_json(tmp_path: Path) -> None:
    with pytest.raises(HarnessInvalidOutputError, match="server failed"):
        _harness().parse(
            HarnessRunResult(returncode=1, stdout=b"", stderr=b"server failed\n"),
            artifact_dir=tmp_path,
            run_id="run-1",
        )


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        ({"type": "provider.auth", "message": "bad key", "status": 401}, HarnessNotConnectedError),
        ({"type": "provider.rate-limit", "message": "Slow down"}, HarnessRateLimitError),
        ({"type": "provider.quota", "message": "No credit left"}, HarnessUsageLimitError),
        ({"type": "provider.free-limit", "message": "Free usage"}, HarnessUsageLimitError),
        ({"type": "provider.go-limit", "message": "OpenCode Go"}, HarnessUsageLimitError),
        ({"type": "provider.budget-limit", "message": "Paused"}, HarnessUsageLimitError),
        ({"type": "provider.internal", "message": "busy", "status": 503}, HarnessOverloadedError),
        ({"type": "provider.timeout", "message": "slow"}, HarnessOverloadedError),
        # The provider's own words need not name the limit, and its type need not either.
        ({"type": "provider.transport", "message": "x", "status": 429}, HarnessRateLimitError),
        ({"type": "unknown", "message": "Too Many Requests"}, HarnessRateLimitError),
        ({"type": "provider.content-filter", "message": "blocked"}, HarnessError),
    ],
)
def test_parse_maps_the_error_of_the_last_turn(
    tmp_path: Path, failure: dict[str, object], expected: type[HarnessError]
) -> None:
    result = HarnessRunResult(returncode=1, stdout=_stdout(error=failure), stderr=b"")

    with pytest.raises(expected) as error:
        _harness().parse(result, artifact_dir=tmp_path, run_id="run-1")

    assert type(error.value) is expected
    assert str(failure["type"]) in str(error.value)


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (
            {
                "type": "provider.quota",
                "message": "Quota exceeded",
                "status": 429,
                "response": {
                    "body": '{"error":{"message":"Your credit balance is exhausted.",'
                    '"type":"insufficient_quota","code":"credit_balance_exhausted"}}'
                },
            },
            HarnessCreditError,
        ),
        (
            {
                "type": "provider.quota",
                "message": "You exceeded your current quota, please check your plan and "
                "billing details.",
                "status": 429,
            },
            HarnessCreditError,
        ),
        (
            {
                "type": "provider.invalid-request",
                "message": "Your credit balance is too low to access the Anthropic API.",
                "status": 400,
            },
            HarnessCreditError,
        ),
        # Most other providers answer used-up credit with a 402, whatever their words.
        (
            {"type": "provider.quota", "message": "Top up your account", "status": 402},
            HarnessCreditError,
        ),
        (
            {
                "type": "provider.quota",
                "message": "Insufficient balance or no resource package. Please recharge.",
                "status": 429,
            },
            HarnessCreditError,
        ),
        # OpenRouter gives a 402 also to too many requests at once.
        (
            {
                "type": "provider.quota",
                "message": "This request would exceed your available credits",
                "status": 402,
                "response": {
                    "body": '{"error":{"code":402,"metadata":{"reason":'
                    '"in_flight_budget_exhausted","limit_source":"openrouter_in_flight_budget"}}}'
                },
            },
            HarnessUsageLimitError,
        ),
        # A quota with no evidence of credit ends by itself, and a spend limit is no credit.
        (
            {"type": "provider.quota", "message": "Quota exceeded", "status": 429},
            HarnessUsageLimitError,
        ),
        (
            {
                "type": "provider.quota",
                "message": "Quota exceeded",
                "status": 429,
                "response": {
                    "body": '{"error":{"message":"The project reached its spend limit.",'
                    '"type":"insufficient_quota","code":"project_spend_limit_exceeded"}}'
                },
            },
            HarnessUsageLimitError,
        ),
        # Google answers a rate limit with the words of OpenAI's legacy message.
        (
            {
                "type": "provider.quota",
                "message": "Quota exceeded",
                "status": 429,
                "response": {
                    "body": '{"error":{"code":429,"message":"You exceeded your current quota, '
                    'please check your plan and billing details.",'
                    '"status":"RESOURCE_EXHAUSTED"}}'
                },
            },
            HarnessUsageLimitError,
        ),
    ],
)
def test_parse_tells_used_up_credit_from_a_quota_that_ends_by_itself(
    tmp_path: Path, failure: dict[str, object], expected: type[HarnessError]
) -> None:
    result = HarnessRunResult(returncode=1, stdout=_stdout(error=failure), stderr=b"")
    harness = OpenCodeHarness(model=_MODEL, fast_mode=False, effort=None)

    with pytest.raises(expected) as error:
        harness.parse(result, artifact_dir=tmp_path, run_id="run-1")

    assert type(error.value) is expected
    assert str(error.value) == f"{failure['type']}: {failure['message']}"
