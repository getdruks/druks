import json
import os
import subprocess
from pathlib import Path

import pytest
from druks.accounts.enums import AccountKind
from druks.harnesses.artifacts import read_cost
from druks.harnesses.base import Harness
from druks.harnesses.datastructures import Manifest
from druks.harnesses.exceptions import (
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
    assert "_model_discovery_request" not in OpenCodeHarness.__dict__
    assert "_usage_request" not in OpenCodeHarness.__dict__


def _response(
    *,
    structured: object = None,
    error: dict[str, object] | None = None,
    cost: float = 0.0,
    has_structured: bool = True,
) -> bytes:
    info: dict[str, object] = {
        "role": "assistant",
        "providerID": "anthropic",
        "modelID": "claude-sonnet-4-5",
        "cost": cost,
        "tokens": {
            "input": 120,
            "output": 30,
            "reasoning": 4,
            "cache": {"read": 20, "write": 10},
        },
    }
    if error:
        info["error"] = error
    elif has_structured:
        info["structured"] = structured
    return json.dumps({"info": info, "parts": []}).encode()


async def test_build_invocation_uses_server_schema_and_env_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = McpServer(
        name="github",
        url="https://api.example.test/mcp",
        bearer_token_env_var="MCP_GITHUB_TOKEN",
        env_headers={"X-Trace-Key": "MCP_TRACE_KEY"},
    )
    invocation = await _harness().build_invocation(
        Manifest(model="", harness="", mcp_servers=(), skills=("a", "b")),
        prompt="A large prompt stays on stdin.",
        schema={"type": "object", "properties": {"answer": {"type": "string"}}},
        run_id="run-1",
        ssh_username="exedev",
        extra_env={"MCP_GITHUB_TOKEN": "mcp-secret", "MCP_TRACE_KEY": "trace-secret"},
        mcp_servers=(server,),
        timeout=60,
    )

    assert invocation.name == "opencode"
    assert invocation.args[:2] == ("sh", "-c")
    wrapper = invocation.args[2]
    for text in (
        "opencode serve",
        "--port 0",
        "listening on",
        "--hostname 127.0.0.1 --port 0",
        "/session?directory=",
        '--data \'{"title": "druks"}\'',
        "/message",
        "json_schema",
        '--max-time "$remaining"',
        "/abort",
    ):
        assert text in wrapper
    assert invocation.stdin == b"A large prompt stays on stdin."
    assert invocation.credentials.home[-1] == HomeCopy(
        ".config/opencode/skills", get_settings().skills_dir, members=("a", "b")
    )
    env = invocation.env
    assert env is not None
    # The key is a placeholder in the VM environment; opencode reads it from there.
    assert "OPENCODE_AUTH_CONTENT" not in env
    assert env["DRUKS_RUN_DIR"].endswith("/run-1")
    assert env["DRUKS_PROVIDER"] == "anthropic"
    assert env["DRUKS_MODEL"] == "claude-sonnet-4-6"
    assert env["DRUKS_DEADLINE_SECONDS"] == "55"
    assert json.loads(env["DRUKS_SCHEMA"]) == {
        "type": "object",
        "properties": {"answer": {"type": "string"}},
    }
    config = json.loads(env["OPENCODE_CONFIG_CONTENT"])
    assert config["enabled_providers"] == ["anthropic"]
    # Nobody answers in a call: no rule asks, and the question tool is off.
    assert list(config["permission"].items()) == [("*", "allow"), ("question", "deny")]
    assert config["mcp"]["github"]["headers"] == {
        "Authorization": "Bearer {env:MCP_GITHUB_TOKEN}",
        "X-Trace-Key": "{env:MCP_TRACE_KEY}",
    }
    # Druks owns the credential, so opencode must not start its own OAuth.
    assert config["mcp"]["github"]["oauth"] is False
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
        AccountKind.OPERATOR, "infomaniak/qwen3", "Be kind.", identity, "/home/druks", "/root/one"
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
    assert wrapper.startswith("mkdir -p /home/exedev/work/runs/run-1 && printf %s ")
    assert f"> {hook} || exit $?" in wrapper
    assert invocation.env is not None
    assert invocation.env["DRUKS_AFTER_AGENT"] == hook
    syntax = subprocess.run(
        ["sh", "-n", "-c", wrapper], check=False, capture_output=True, text=True
    )
    assert syntax.returncode == 0, syntax.stderr


_FAKE_CURL = r"""#!/bin/sh
method=GET
for argument; do case "$argument" in
  POST) method=POST ;;
  *"/provider?"*) cat "$DRUKS_RUN_DIR/provider.answer" || exit 22; exit 0 ;;
  *"/session?"*) touch "$DRUKS_RUN_DIR/opened"; echo '{"id": "ses-1"}'; exit 0 ;;
  *"/children") cat "$DRUKS_RUN_DIR/children.answer"; exit 0 ;;
  *"/message") echo "$argument" >> "$DRUKS_RUN_DIR/posted.txt" ;;
  @*) cat "${argument#@}" >> "$DRUKS_RUN_DIR/sent.jsonl" ;;
esac; done
if [ "$method" = GET ]; then cat "$DRUKS_RUN_DIR/session.answer"; exit 0; fi
case "$*" in */message*)
  cat "$DRUKS_RUN_DIR/message.answer"
  exit "$(cat "$DRUKS_RUN_DIR/message.status")" ;;
esac
echo '{}'
"""

_FAKE_OPENCODE = r"""#!/bin/sh
case "$1" in
  serve) echo listening on http://127.0.0.1:4096 ;;
  import) echo "$2" >> "$DRUKS_RUN_DIR/imported.txt" ;;
  export) if [ -e "$DRUKS_RUN_DIR/killed" ]; then kill -9 "$PPID"; fi
    echo "Exporting session: $2" >&2
    cat "$DRUKS_RUN_DIR/export-$2.answer" 2>/dev/null ||
      { echo "Session not found: $2" >&2; exit 1; } ;;
esac
"""

_SESSION = {
    "id": "ses-1",
    "cost": 0.75,
    "tokens": {"input": 240, "output": 60, "reasoning": 8, "cache": {"read": 40, "write": 20}},
}
_CHILD_SESSION = {
    "id": "ses-2",
    "cost": 0.5,
    "tokens": {"input": 100, "output": 20, "reasoning": 3, "cache": {"read": 5, "write": 2}},
}
_EXPORT = {"info": _SESSION, "messages": [{"info": {"id": "msg-1", "sessionID": "ses-1"}}]}
_CHILD_EXPORT = {
    "info": _CHILD_SESSION,
    "messages": [{"info": {"id": "msg-2", "sessionID": "ses-2"}}],
}


async def _run_wrapper(
    tmp_path: Path,
    *,
    message: bytes,
    message_status: int,
    effort: str | None = None,
    providers: list[dict] | None = None,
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
    (run_dir / "message.answer").write_bytes(message)
    (run_dir / "message.status").write_text(str(message_status))
    (run_dir / "session.answer").write_text(json.dumps(_SESSION))
    (run_dir / "children.answer").write_text(json.dumps([_CHILD_SESSION]))
    if providers is not None:
        (run_dir / "provider.answer").write_text(json.dumps({"all": providers}))
    if is_killed_at_export:
        (run_dir / "killed").touch()
    if exports is None:
        exports = {"ses-1": _EXPORT, "ses-2": _CHILD_EXPORT}
    for session_id, export in exports.items():
        (run_dir / f"export-{session_id}.answer").write_text(json.dumps(export))
    env = {
        **invocation.env,
        "DRUKS_RUN_DIR": str(run_dir),
        "DRUKS_AFTER_AGENT": str(hook),
        "PATH": f"{tools}:{os.environ['PATH']}",
    }
    if continued_session:
        env["DRUKS_CONTINUED_SESSION"] = str(continued_session)
    # The harness writes its hook first; this run brings its own.
    wrapper = invocation.args[2].split(" || exit $?\n", 1)[1]

    return subprocess.run(
        ["sh", "-c", wrapper], input=b"Do it.", env=env, capture_output=True, check=False
    )


async def test_the_wrapper_sends_each_turn_without_node(tmp_path: Path) -> None:
    answer = _response(structured={"answer": "done", "count": 3}, cost=0.25)

    run = await _run_wrapper(tmp_path, message=answer, message_status=0)

    assert run.returncode == 0, run.stderr
    turns = [
        json.loads(line) for line in (tmp_path / "run" / "sent.jsonl").read_text().splitlines()
    ]
    assert [turn["parts"] for turn in turns] == [
        [{"type": "text", "text": "Do it."}],
        [{"type": "text", "text": "Run the tests."}],
    ]
    assert turns[0]["model"]["modelID"] == _MODEL.split("/", 1)[1]
    assert turns[0]["format"] == {"type": "json_schema", "schema": {"type": "object"}}
    output = _harness().parse(
        HarnessRunResult(returncode=0, stdout=run.stdout, stderr=b""),
        artifact_dir=tmp_path,
        run_id="run-1",
    )
    assert output == {"answer": "done", "count": 3}
    cost = json.loads((tmp_path / "run-1" / "cost.json").read_text())
    assert cost == {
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


async def test_the_wrapper_saves_the_messages_of_the_session_and_of_its_subagents(
    tmp_path: Path,
) -> None:
    await _run_wrapper(tmp_path, message=_response(structured={}), message_status=0)

    lines = (tmp_path / "run" / "messages.jsonl").read_text().splitlines()
    assert [json.loads(line)["info"]["sessionID"] for line in lines] == ["ses-1", "ses-2"]


@pytest.mark.parametrize(
    ("message", "returncode"),
    [
        (_response(structured={}), 0),
        (_response(error={"name": "APIError", "data": {"message": "Overloaded"}}), 1),
    ],
)
async def test_the_wrapper_saves_the_session_of_the_call(
    tmp_path: Path, message: bytes, returncode: int
) -> None:
    run = await _run_wrapper(tmp_path, message=message, message_status=0)

    assert run.returncode == returncode, run.stderr
    assert json.loads((tmp_path / "run" / "export.json").read_text()) == _EXPORT
    assert b"Exporting session" not in run.stderr
    assert not (tmp_path / "run" / "imported.txt").exists()
    assert (tmp_path / "run" / "opened").exists()


async def test_a_failed_export_leaves_no_session_and_fails_no_call(tmp_path: Path) -> None:
    run = await _run_wrapper(
        tmp_path,
        message=_response(structured={}),
        message_status=0,
        exports={"ses-2": _CHILD_EXPORT},
    )

    assert run.returncode == 0, run.stderr
    assert not (tmp_path / "run" / "export.json").exists()
    assert b"Session not found" not in run.stderr
    assert "Session not found: ses-1" in (tmp_path / "run" / "export.log").read_text()
    lines = (tmp_path / "run" / "messages.jsonl").read_text().splitlines()
    assert [json.loads(line)["info"]["sessionID"] for line in lines] == ["ses-2"]


async def test_the_wrapper_continues_the_session_of_an_earlier_call(tmp_path: Path) -> None:
    earlier = {
        "id": "ses-0",
        "cost": 0.25,
        "tokens": {"input": 40, "output": 10, "reasoning": 1, "cache": {"read": 4, "write": 2}},
    }
    continued = tmp_path / "continued-export.json"
    continued.write_text(
        json.dumps({"info": earlier, "messages": [{"info": {"id": "msg-0", "sessionID": "ses-0"}}]})
    )
    export = {
        "info": _SESSION | {"id": "ses-0"},
        "messages": [
            {"info": {"id": "msg-0", "sessionID": "ses-0"}},
            {"info": {"id": "msg-1", "sessionID": "ses-0"}},
        ],
    }

    run = await _run_wrapper(
        tmp_path,
        message=_response(structured={"answer": "done", "count": 3}),
        message_status=0,
        continued_session=continued,
        exports={"ses-0": export, "ses-2": _CHILD_EXPORT},
    )

    assert run.returncode == 0, run.stderr
    run_dir = tmp_path / "run"
    assert run_dir.joinpath("imported.txt").read_text().splitlines() == [str(continued)]
    assert not run_dir.joinpath("opened").exists()
    posted = run_dir.joinpath("posted.txt").read_text().splitlines()
    assert posted == ["http://127.0.0.1:4096/session/ses-0/message"] * 2
    assert json.loads(run_dir.joinpath("export.json").read_text()) == export
    lines = run_dir.joinpath("messages.jsonl").read_text().splitlines()
    assert [json.loads(line)["info"]["id"] for line in lines] == ["msg-1", "msg-2"]
    _harness(continued_session=continued).parse(
        HarnessRunResult(returncode=0, stdout=run.stdout, stderr=b""),
        artifact_dir=tmp_path,
        run_id="run-1",
    )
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


async def test_a_continued_call_gets_a_copy_of_the_session(tmp_path: Path) -> None:
    continued = tmp_path / "export.json"
    invocation = await _harness(continued_session=continued).build_invocation(
        _MANIFEST,
        prompt="Run it.",
        schema={"type": "object"},
        run_id="run-1",
        ssh_username="exedev",
    )

    assert invocation.credentials.home[2:] == (
        HomeCopy("work/runs/run-1/continued-export.json", continued),
    )
    assert invocation.env is not None
    assert invocation.env["DRUKS_CONTINUED_SESSION"] == (
        "/home/exedev/work/runs/run-1/continued-export.json"
    )
    assert invocation.env["OPENCODE_DB"] == "/home/exedev/work/runs/run-1/opencode.db"
    assert {"export.json", "export.log"} <= set(invocation.extra_artifact_filenames)


@pytest.mark.parametrize(("is_killed", "returncode"), [(False, 124), (True, -9)])
async def test_the_wrapper_records_the_spend_of_a_call_that_hits_the_deadline(
    tmp_path: Path, is_killed: bool, returncode: int
) -> None:
    run = await _run_wrapper(
        tmp_path, message=b"", message_status=28, is_killed_at_export=is_killed
    )

    assert run.returncode == returncode, run.stderr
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


def _providers(variants: list[str]) -> list[dict]:
    provider, _, model = _MODEL.partition("/")
    return [
        {"id": "openai", "models": {model: {"variants": {"max": {}}}}},
        {"id": provider, "models": {model: {"variants": dict.fromkeys(variants, {})}}},
    ]


@pytest.mark.parametrize(
    ("effort", "providers", "variant"),
    [
        ("high", _providers(["low", "high", "max"]), "high"),
        ("max", _providers(["none", "low", "medium", "high", "xhigh"]), "xhigh"),
        ("low", _providers(["high", "max"]), None),
    ],
)
async def test_the_wrapper_sends_the_highest_variant_at_or_below_the_effort(
    tmp_path: Path, effort: str, providers: list[dict], variant: str | None
) -> None:
    run = await _run_wrapper(
        tmp_path,
        message=_response(structured={}),
        message_status=0,
        effort=effort,
        providers=providers,
    )

    assert run.returncode == 0, run.stderr
    lines = (tmp_path / "run" / "sent.jsonl").read_text().splitlines()
    turns = [json.loads(line) for line in lines]
    sent = {"variant": variant} if variant else {}
    # The after-agent message runs at the same variant.
    assert [{key: turn[key] for key in turn.keys() & {"variant"}} for turn in turns] == [sent, sent]


async def test_the_wrapper_fails_when_it_cannot_read_the_variants(tmp_path: Path) -> None:
    run = await _run_wrapper(
        tmp_path, message=_response(structured={}), message_status=0, effort="high"
    )

    assert run.returncode == 22
    assert not (tmp_path / "run" / "sent.jsonl").exists()


def test_parse_returns_contract_and_writes_cost_sidecars(tmp_path: Path) -> None:
    structured = {"answer": "done", "count": 3}

    output = _harness().parse(
        HarnessRunResult(returncode=0, stdout=_response(structured=structured), stderr=b""),
        artifact_dir=tmp_path,
        run_id="run-1",
    )

    assert _Contract.model_validate(output) == _Contract(answer="done", count=3)
    assert json.loads((tmp_path / "run-1" / "output.json").read_text()) == structured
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
        (
            _response(error={"data": {"message": "missing name"}}, cost=0.25),
            0.25,
        ),
        (_response(cost=0.25, has_structured=False), 0.25),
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
            HarnessRunResult(returncode=124, stdout=b"", stderr=b"session aborted\n"),
            artifact_dir=tmp_path,
            run_id="run-1",
        )


@pytest.mark.parametrize(
    ("stdout", "expected_cost"),
    [
        # The response the kill cut short: its error is the kill's doing.
        (_response(error={"name": "APIError", "data": {"isRetryable": True}}, cost=0.5), 0.5),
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
    ("name", "data", "expected"),
    [
        (
            "ProviderAuthError",
            {"providerID": "anthropic", "message": "bad key"},
            HarnessNotConnectedError,
        ),
        (
            "StructuredOutputError",
            {"message": "schema mismatch", "retries": 0},
            HarnessInvalidOutputError,
        ),
        ("ContextOverflowError", {"message": "too much context"}, HarnessError),
        ("ContentFilterError", {"message": "blocked"}, HarnessError),
        ("MessageOutputLengthError", {}, HarnessError),
        (
            "APIError",
            {"message": "busy", "isRetryable": True},
            HarnessOverloadedError,
        ),
        (
            "APIError",
            {"message": "Slow down", "statusCode": 429, "isRetryable": True},
            HarnessRateLimitError,
        ),
        (
            "APIError",
            {"message": "Rate limit reached for requests", "isRetryable": True},
            HarnessRateLimitError,
        ),
        ("APIError", {"message": "Too Many Requests"}, HarnessRateLimitError),
        ("APIError", {"message": "rate_limit_exceeded"}, HarnessRateLimitError),
        (
            "APIError",
            {
                "message": "Quota exceeded. Check your plan and billing details.",
                "isRetryable": False,
            },
            HarnessUsageLimitError,
        ),
        (
            "APIError",
            {"message": "bad request", "isRetryable": False},
            HarnessError,
        ),
    ],
)
def test_parse_maps_error_union(
    tmp_path: Path,
    name: str,
    data: dict[str, object],
    expected: type[HarnessError],
) -> None:
    result = HarnessRunResult(
        returncode=1,
        stdout=_response(error={"name": name, "data": data}),
        stderr=b"wrapper failed",
    )

    with pytest.raises(expected) as error:
        _harness().parse(result, artifact_dir=tmp_path, run_id="run-1")

    assert type(error.value) is expected
    assert name in str(error.value)
