import json
import shutil
import subprocess
from pathlib import Path

import pytest
from druks.harnesses import codex
from druks.harnesses.codex import CodexHarness, read_codex_cost_from_jsonl
from druks.harnesses.datastructures import Manifest
from druks.sandbox.datastructures import HarnessRunResult, HomeCopy

_PRICES = {
    "gpt-5": {"input": 1.0, "output": 8.0, "cache_read": 0.1},
    "gpt-5-mini": {"input": 0.25, "output": 2.0, "cache_read": 0.025},
    "gpt-5.5": {"input": 1.25, "output": 10.0, "cache_read": 0.125},
}


def test_read_from_jsonl_handles_event_msg_payload_wrapper(tmp_path: Path) -> None:
    """Regression: newer codex builds wrap token_count events as
    ``{"type":"event_msg","payload":{"type":"token_count","info":{...}}}``.
    The parser must read ``info`` from the nested payload, not the
    top-level event."""
    path = tmp_path / "codex-session.jsonl"
    event = {
        "timestamp": "2026-06-07T14:41:03.746Z",
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {
                "model": "gpt-5.5",
                "total_token_usage": {
                    "input_tokens": 42045,
                    "cached_input_tokens": 2432,
                    "output_tokens": 738,
                    "reasoning_output_tokens": 263,
                    "total_tokens": 42783,
                },
            },
        },
    }
    path.write_text(json.dumps(event) + "\n")

    cost, metadata = read_codex_cost_from_jsonl(path, model="gpt-5.5", prices=_PRICES)

    # 39,613 uncached x $1.25 + 2,432 cached x $0.125 + 738 output x $10, per million.
    # The 263 reasoning tokens are part of the 738 output tokens, so they bill once.
    assert cost == 0.0572
    assert metadata
    assert metadata["input_tokens"] == 42045
    assert metadata["output_tokens"] == 738
    assert metadata["reasoning_output_tokens"] == 263


def _write_token_count_event(path: Path, model: str) -> None:
    event = {
        "timestamp": "2026-06-07T14:41:03.746Z",
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {
                "model": model,
                "total_token_usage": {
                    "input_tokens": 1_000_000,
                    "cached_input_tokens": 0,
                    "output_tokens": 1_000_000,
                    "reasoning_output_tokens": 0,
                    "total_tokens": 2_000_000,
                },
            },
        },
    }
    path.write_text(json.dumps(event) + "\n")


def test_a_dated_model_has_the_price_of_its_model(tmp_path: Path) -> None:
    path = tmp_path / "codex-session.jsonl"
    _write_token_count_event(path, "gpt-5-mini-2026-01-01")

    cost, metadata = read_codex_cost_from_jsonl(path, model=None, prices=_PRICES)

    # 1M uncached input at $0.25 + 1M output at $2.00, per-million.
    assert cost == 2.25
    assert metadata
    assert metadata["input_per_million_usd"] == 0.25
    assert metadata["cached_input_per_million_usd"] == 0.025
    assert metadata["output_per_million_usd"] == 2.0


def test_a_model_without_a_price_records_its_tokens_and_no_cost(tmp_path: Path) -> None:
    path = tmp_path / "codex-session.jsonl"
    # The name starts with the name of a model that has a price.
    _write_token_count_event(path, "gpt-5-codex")

    cost, metadata = read_codex_cost_from_jsonl(path, model=None, prices=_PRICES)

    assert cost is None
    assert metadata
    assert metadata["total_tokens"] == 2_000_000


def _parse_codex_call(tmp_path: Path, stdout: bytes, continued_session: Path | None = None) -> dict:
    call_dir = tmp_path / "call"
    call_dir.mkdir(exist_ok=True)
    (call_dir / "output.json").write_text("{}")
    # _tee_stream writes the whole stream to stdout.jsonl beside the call's files.
    (call_dir / "stdout.jsonl").write_bytes(stdout)
    harness = CodexHarness(
        model="openai/gpt-5.5",
        fast_mode=False,
        effort=None,
        continued_session=continued_session,
        prices=_PRICES,
    )
    harness.parse(
        HarnessRunResult(returncode=0, stdout=stdout, stderr=b""),
        artifact_dir=tmp_path,
        run_id="call",
    )
    return json.loads((call_dir / "cost.json").read_text())


def test_parse_prices_turn_completed_without_a_session_file(tmp_path: Path) -> None:
    turn = {
        "type": "turn.completed",
        "usage": {
            "input_tokens": 1_000_000,
            "cached_input_tokens": 0,
            "output_tokens": 1_000_000,
            "reasoning_output_tokens": 0,
        },
    }
    stdout = b'{"type":"turn.started"}\n' + json.dumps(turn).encode() + b"\n"

    cost = _parse_codex_call(tmp_path, stdout)

    # 1M uncached input at $1.25 + 1M output at $10.00, per-million.
    assert cost["cost_usd"] == 11.25
    assert cost["metadata"]["input_tokens"] == 1_000_000
    assert cost["metadata"]["output_tokens"] == 1_000_000


def test_parse_falls_back_to_the_session_file_without_turn_completed(tmp_path: Path) -> None:
    (tmp_path / "call").mkdir()
    _write_token_count_event(tmp_path / "call" / "codex-session.jsonl", "gpt-5.5")
    stdout = b'{"type":"turn.failed","error":{"message":"stream disconnected"}}\n'

    cost = _parse_codex_call(tmp_path, stdout)

    assert cost["cost_usd"] == 11.25


def test_a_continued_call_records_only_its_own_tokens(tmp_path: Path) -> None:
    continued = tmp_path / "codex-session.jsonl"
    _write_token_count_event(continued, "gpt-5.5")
    turn = {
        "type": "turn.completed",
        "usage": {"input_tokens": 3_000_000, "cached_input_tokens": 0, "output_tokens": 3_000_000},
    }

    cost = _parse_codex_call(tmp_path, json.dumps(turn).encode() + b"\n", continued)

    # 2M uncached input at $1.25 + 2M output at $10.00, per-million.
    assert cost["cost_usd"] == 22.5
    assert cost["metadata"]["input_tokens"] == 2_000_000
    assert cost["metadata"]["output_tokens"] == 2_000_000


def _compact(event: dict) -> str:
    return json.dumps(event, separators=(",", ":"))


def _session_meta(thread_id: str, parent_thread_id: str) -> str:
    spawn = {"parent_thread_id": parent_thread_id, "depth": 1}
    payload = {"id": thread_id, "source": {"subagent": {"thread_spawn": spawn}}}
    return _compact({"type": "session_meta", "payload": payload})


def _turn_context(model: str) -> str:
    return _compact({"type": "turn_context", "payload": {"model": model}})


def _token_count(tokens: int) -> str:
    usage = {"input_tokens": tokens, "cached_input_tokens": 0, "output_tokens": tokens}
    payload = {"type": "token_count", "info": {"total_token_usage": usage}}
    return _compact({"type": "event_msg", "payload": payload})


_MAIN_TURN = (
    b'{"type":"thread.started","thread_id":"main"}\n'
    b'{"type":"turn.completed","usage":{"input_tokens":1000000,'
    b'"cached_input_tokens":0,"output_tokens":1000000}}\n'
)


def test_parse_adds_a_subagent_priced_at_its_own_model(tmp_path: Path) -> None:
    (tmp_path / "call").mkdir()
    (tmp_path / "call" / "subagents.jsonl").write_text(
        "\n".join(
            [
                _session_meta("child", parent_thread_id="main"),
                _turn_context("gpt-5-mini"),
                _token_count(1_000_000),
            ]
        )
        + "\n"
    )

    cost = _parse_codex_call(tmp_path, _MAIN_TURN)

    # $11.25 for the main thread at gpt-5.5, plus 1M input at $0.25 and
    # 1M output at $2.00 for the subagent at gpt-5-mini.
    assert cost["cost_usd"] == 13.5
    assert cost["metadata"]["input_tokens"] == 2_000_000
    assert cost["metadata"]["output_tokens"] == 2_000_000


def test_parse_records_no_cost_when_a_subagent_has_no_price(tmp_path: Path) -> None:
    (tmp_path / "call").mkdir()
    (tmp_path / "call" / "subagents.jsonl").write_text(
        "\n".join(
            [
                _session_meta("child", parent_thread_id="main"),
                _turn_context("gpt-unlisted"),
                _token_count(1_000_000),
            ]
        )
        + "\n"
    )

    cost = _parse_codex_call(tmp_path, _MAIN_TURN)

    assert cost["cost_usd"] is None
    assert cost["metadata"]["input_tokens"] == 2_000_000


def test_parse_skips_a_subagent_of_another_call(tmp_path: Path) -> None:
    (tmp_path / "call").mkdir()
    (tmp_path / "call" / "subagents.jsonl").write_text(
        "\n".join(
            [
                _session_meta("child", parent_thread_id="main"),
                _turn_context("gpt-5.5"),
                _token_count(1_000),
                _session_meta("stranger", parent_thread_id="other"),
                _turn_context("gpt-5.5"),
                _token_count(1_000_000),
            ]
        )
        + "\n"
    )

    cost = _parse_codex_call(tmp_path, _MAIN_TURN)

    # $11.25 for the main thread, plus 1,000 input at $1.25 and 1,000 output
    # at $10.00 per million for the subagent.
    assert cost["cost_usd"] == 11.26125
    assert cost["metadata"]["input_tokens"] == 1_001_000


def test_parse_adds_a_subagent_when_stdout_lost_its_first_event(tmp_path: Path) -> None:
    call_dir = tmp_path / "call"
    call_dir.mkdir()
    (call_dir / "output.json").write_text("{}")
    (call_dir / "subagents.jsonl").write_text(
        "\n".join(
            [
                _session_meta("child", parent_thread_id="main"),
                _turn_context("gpt-5-mini"),
                _token_count(1_000_000),
            ]
        )
        + "\n"
    )
    (call_dir / "stdout.jsonl").write_bytes(_MAIN_TURN)
    turn_completed = _MAIN_TURN.splitlines(keepends=True)[1]

    CodexHarness(model="openai/gpt-5.5", fast_mode=False, effort=None, prices=_PRICES).parse(
        HarnessRunResult(returncode=0, stdout=turn_completed, stderr=b""),
        artifact_dir=tmp_path,
        run_id="call",
    )

    cost = json.loads((call_dir / "cost.json").read_text())
    assert cost["cost_usd"] == 13.5
    assert cost["metadata"]["input_tokens"] == 2_000_000


def _run_wrapper(args: tuple[str, ...], call_dir: Path, home: Path, fake_codex: Path) -> None:
    """Run the wrapper as the sandbox does, with its stdout in the directory of the call."""
    call_dir.mkdir(parents=True, exist_ok=True)
    with (call_dir / "stdout.jsonl").open("wb") as stdout:
        subprocess.run(
            args,
            input=b"",
            stdout=stdout,
            env={"HOME": str(home), "PATH": f"{fake_codex.parent}:/usr/bin:/bin"},
            check=True,
        )


async def test_the_wrapper_sends_subagent_usage_beside_the_session(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(codex, "get_runs_root", lambda _: str(tmp_path / "runs"))
    sessions = tmp_path / "home" / ".codex" / "sessions" / "2026" / "11" / "10"
    main = [_compact({"type": "session_meta", "payload": {"id": "main", "source": "exec"}})]
    child = [
        _session_meta("child", parent_thread_id="main"),
        _turn_context("gpt-5.5"),
        _token_count(1),
        _compact({"type": "response_item", "payload": {"type": "message"}}),
        _turn_context("gpt-5-mini"),
        _token_count(2),
    ]
    fake_codex = tmp_path / "bin" / "codex"
    fake_codex.parent.mkdir()
    fake_codex.write_text(
        "#!/bin/sh\n"
        f"mkdir -p {sessions}\n"
        f"cat > {sessions}/rollout-main.jsonl <<'EOF'\n" + "\n".join(main) + "\nEOF\n"
        f"cat > {sessions}/rollout-child.jsonl <<'EOF'\n" + "\n".join(child) + "\nEOF\n"
        # The session of a call from an after-agent hook, in the same box.
        f"echo '{{}}' > {sessions}/rollout-nested.jsonl\n"
        """echo '{"type":"thread.started","thread_id":"main"}'\n"""
    )
    fake_codex.chmod(0o755)
    invocation = await CodexHarness(
        model="openai/gpt-5.5", fast_mode=False, effort=None
    ).build_invocation(
        Manifest(model="", harness="", mcp_servers=(), skills=()),
        prompt="hello",
        schema={"type": "object"},
        run_id="call",
        ssh_username="exedev",
    )

    call_dir = tmp_path / "runs" / "call"
    _run_wrapper(invocation.args, call_dir, tmp_path / "home", fake_codex)

    assert (call_dir / "codex-session.jsonl").read_text().splitlines() == main
    assert (call_dir / "subagents.jsonl").read_text().splitlines() == [
        child[0],
        child[4],
        child[5],
    ]


_SESSION_ID = "019b2a4e-6f8e-7c11-9a3e-5d2f4c7b8a90"
_EARLIER_CALL = [
    _compact(
        {
            "type": "session_meta",
            "payload": {"id": _SESSION_ID, "timestamp": "2026-12-17T03:39:48.697Z"},
        }
    ),
    _turn_context("gpt-5.5"),
]
_NEXT_TURN = _turn_context("gpt-5.5-next")


@pytest.mark.parametrize(
    ("creator", "identity", "continues"),
    [
        ({"creator_account_id": "account-1"}, {"account_id": "account-1"}, True),
        ({"creator_account_id": "account-1"}, {"account_id": "account-2"}, False),
        # The billing moved from the subscription to an API key, and back.
        ({"creator_account_id": "account-1"}, {}, False),
        ({}, {"account_id": "account-1"}, False),
        ({}, {}, True),
    ],
)
def test_a_session_continues_only_on_the_account_that_made_it(
    tmp_path: Path, creator: dict, identity: dict, continues: bool
) -> None:
    session = tmp_path / "codex-session.jsonl"
    meta = {"type": "session_meta", "payload": {"id": _SESSION_ID, **creator}}
    session.write_text(_compact(meta) + "\n")

    assert CodexHarness.can_continue(session, identity) is continues


async def _run_continued_call(tmp_path: Path, monkeypatch) -> tuple[list[str], list[str]]:
    """Run the wrapper of a call that continues ``_EARLIER_CALL``, with a Codex that appends a
    turn to the file of the session that it finds by name. Return Codex's arguments and the
    session that the call saved."""
    home = tmp_path / "home"
    monkeypatch.setattr(codex, "get_remote_home", lambda _: str(home))
    monkeypatch.setattr(codex, "get_runs_root", lambda _: str(home / "work" / "runs"))
    saved = tmp_path / "codex-session.jsonl"
    saved.write_text("\n".join(_EARLIER_CALL) + "\n")
    fake_codex = tmp_path / "bin" / "codex"
    fake_codex.parent.mkdir()
    fake_codex.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$@\" > {tmp_path}/args\n"
        f"rollout=$(find \"$HOME/.codex/sessions\" -name '*-{_SESSION_ID}.jsonl')\n"
        f"echo '{_NEXT_TURN}' >> \"$rollout\"\n"
        f"""echo '{{"type":"thread.started","thread_id":"{_SESSION_ID}"}}'\n"""
    )
    fake_codex.chmod(0o755)
    invocation = await CodexHarness(
        model="openai/gpt-5.5", fast_mode=False, effort=None, continued_session=saved
    ).build_invocation(
        Manifest(model="", harness="", mcp_servers=(), skills=()),
        prompt="hello",
        schema={"type": "object"},
        run_id="call",
        ssh_username="exedev",
    )
    copy = invocation.credentials.continued_session
    assert copy == HomeCopy("work/runs/call/continued-codex-session.jsonl", saved)
    (home / copy.path).parent.mkdir(parents=True)
    shutil.copy(saved, home / copy.path)

    call_dir = home / "work" / "runs" / "call"
    _run_wrapper(invocation.args, call_dir, home, fake_codex)

    session = call_dir / "codex-session.jsonl"
    return (tmp_path / "args").read_text().splitlines(), session.read_text().splitlines()


async def test_a_continued_call_resumes_the_session_in_a_new_box(
    tmp_path: Path, monkeypatch
) -> None:
    args, session = await _run_continued_call(tmp_path, monkeypatch)

    assert args[-3:] == ["resume", _SESSION_ID, "-"]
    assert session == [*_EARLIER_CALL, _NEXT_TURN]
    sessions = tmp_path / "home" / ".codex" / "sessions"
    assert list(sessions.rglob("*.jsonl")) == [
        sessions / f"rollout-2026-12-17T03-39-48-{_SESSION_ID}.jsonl"
    ]


async def test_a_continued_call_replaces_the_file_that_the_box_holds(
    tmp_path: Path, monkeypatch
) -> None:
    # The box ran the session before, on its own clock, and a call that failed added a turn.
    held = tmp_path / "home" / ".codex" / "sessions" / "2026" / "12" / "17"
    held.mkdir(parents=True)
    held_file = held / f"rollout-2026-12-17T09-09-48-{_SESSION_ID}.jsonl"
    held_file.write_text("\n".join([*_EARLIER_CALL, _turn_context("failed")]) + "\n")

    _, session = await _run_continued_call(tmp_path, monkeypatch)

    assert session == [*_EARLIER_CALL, _NEXT_TURN]
    assert list(held.parents[2].rglob("*.jsonl")) == [held_file]
