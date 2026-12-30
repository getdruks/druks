import asyncio
import subprocess
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Self
from unittest.mock import AsyncMock

import asyncssh
import pytest
from drukbox_sdk import SandboxHost as SandboxHostRecord
from druks.sandbox import host as host_module
from druks.sandbox import layout
from druks.sandbox.exceptions import SandboxDownloadError, SandboxError, SandboxUploadError
from druks.sandbox.host import Host, _stream_local_tar_into, _tee_stream


@dataclass
class _FakeCompletedProcess:
    exit_status: int | None = 0
    # Set (with exit_status=None) to model a signal death, mirroring asyncssh.
    exit_signal: tuple[str, bool, str, str] | None = None
    stdout: str = ""
    stderr: str = ""

    @property
    def returncode(self) -> int | None:
        # Mirrors asyncssh: the exit status, else the negative signal number, else None.
        if self.exit_status is not None:
            return self.exit_status
        if self.exit_signal is not None:
            return -9  # SIGKILL — the OOM case
        return None


class _FakeSFTP:
    def __init__(self) -> None:
        self.puts: list[tuple[str, str, int]] = []
        self.gets: list[tuple[str, str]] = []

    async def put(self, local: str, remote: str, *, block_size: int) -> None:
        self.puts.append((local, remote, block_size))

    async def get(self, remote: str, local: str) -> None:
        self.gets.append((remote, local))

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None


class _FakeStdin:
    """The stdin of a command. As in asyncssh, a write raises ``BrokenPipeError`` after the
    command ended."""

    def __init__(self, *, is_closed: bool) -> None:
        self.is_closed = is_closed
        self.has_eof = False
        self.text = ""

    def write(self, data: str) -> None:
        if self.is_closed:
            raise BrokenPipeError("Channel not open for sending")
        self.text += data

    def write_eof(self) -> None:
        self.has_eof = True


class _FakeProcess:
    def __init__(
        self, command: str, stdin_source: int, result: _FakeCompletedProcess, *, is_closed: bool
    ) -> None:
        self.command = command
        self.stdin_source = stdin_source
        self.stdin = _FakeStdin(is_closed=is_closed)
        self.result = result
        self.waited_with: dict[str, bool | float] = {}

    async def wait(self, *, check: bool, timeout: float) -> _FakeCompletedProcess:
        self.waited_with = {"check": check, "timeout": timeout}
        return self.result


class _FakeConnection:
    def __init__(self) -> None:
        self.sftp = _FakeSFTP()
        self.processes: list[_FakeProcess] = []
        self.run_result = _FakeCompletedProcess()
        # True: each command ends before Druks writes its input.
        self.is_stdin_closed = False
        self.closed = False
        self.wait_closed_called = False

    def start_sftp_client(self) -> _FakeSFTP:
        # The fake ``start_sftp_client`` returns the context manager directly;
        # tests use ``async with``.
        return self.sftp

    async def create_process(self, command: str, *, stdin: int = asyncssh.PIPE) -> _FakeProcess:
        process = _FakeProcess(command, stdin, self.run_result, is_closed=self.is_stdin_closed)
        self.processes.append(process)
        return process

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        self.wait_closed_called = True


@pytest.fixture
def fake_record() -> SandboxHostRecord:
    return SandboxHostRecord(
        id="host-abc",
        name="abc",
        service_account="admin",
        status="active",
        provider="exe.dev",
        image="ghcr.io/.../sandbox:test",
        external_ssh_host="abc.public.exe.xyz",
        external_ssh_port=22,
        ssh_username="root",
        internal_ssh_host="abc.tail-scale.ts.net",
        known_hosts="ssh-ed25519 AAAA test-key\n",
        tailscale_device_id="dev-123",
        private_key=None,
        last_error="",
        created_at="2026-05-28T12:00:00+00:00",
        updated_at="2026-05-28T12:00:00+00:00",
        activated_at="2026-05-28T12:00:02+00:00",
        expires_at=None,
        instance_type=None,
        disk_gb=None,
        egress="all",
    )


@pytest.fixture
def patched_asyncssh(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[AsyncMock, _FakeConnection]:
    fake_conn = _FakeConnection()
    connect_mock = AsyncMock(return_value=fake_conn)
    monkeypatch.setattr("druks.sandbox.host.asyncssh.connect", connect_mock)
    # Also stub ``import_known_hosts`` so we don't need a real
    # OpenSSH-format string — return a sentinel and assert on it.
    monkeypatch.setattr(
        "druks.sandbox.host.asyncssh.import_known_hosts",
        lambda raw: ("known-hosts-sentinel", raw),
    )
    return connect_mock, fake_conn


def test_expires_at_parses_the_record_lease(fake_record: SandboxHostRecord):
    """expires_at reads the record's ISO lease as an aware datetime, None when absent."""
    leased = Host(record=replace(fake_record, expires_at="2026-05-28T12:00:00+00:00"))
    assert leased.expires_at == datetime(2026, 5, 28, 12, 0, tzinfo=UTC)
    assert Host(record=fake_record).expires_at is None


async def test_connect_is_lazy(
    fake_record: SandboxHostRecord,
    patched_asyncssh: tuple[AsyncMock, _FakeConnection],
):
    connect_mock, _ = patched_asyncssh
    Host(record=fake_record)
    connect_mock.assert_not_called()


async def test_first_call_opens_connection_with_record_details(
    fake_record: SandboxHostRecord,
    patched_asyncssh: tuple[AsyncMock, _FakeConnection],
):
    connect_mock, _ = patched_asyncssh
    sandbox = Host(record=replace(fake_record, ssh_username="druks"))

    await sandbox.exec(["true"])

    connect_mock.assert_awaited_once()
    assert connect_mock.await_args is not None
    kwargs = connect_mock.await_args.kwargs
    assert kwargs["host"] == "abc.tail-scale.ts.net"
    assert kwargs["port"] == 22
    assert kwargs["username"] == "druks"
    assert "client_keys" not in kwargs
    # ``known_hosts`` was sourced from the record via the patched
    # ``import_known_hosts`` shim, not passed raw.
    assert kwargs["known_hosts"] == (
        "known-hosts-sentinel",
        "ssh-ed25519 AAAA test-key\n",
    )


async def test_connection_is_reused_across_calls(
    fake_record: SandboxHostRecord,
    patched_asyncssh: tuple[AsyncMock, _FakeConnection],
    tmp_path: Path,
):
    connect_mock, _ = patched_asyncssh
    sandbox = Host(record=fake_record)

    local = tmp_path / "payload"
    local.write_text("(dummy)")

    await sandbox.exec(["echo", "one"])
    await sandbox.exec(["echo", "two"])
    await sandbox.upload_file(local=local, remote="/tmp/x")

    connect_mock.assert_awaited_once()


async def test_concurrent_first_callers_do_not_open_two_connections(
    fake_record: SandboxHostRecord,
    patched_asyncssh: tuple[AsyncMock, _FakeConnection],
):
    connect_mock, _ = patched_asyncssh
    sandbox = Host(record=fake_record)

    await asyncio.gather(
        sandbox.exec(["echo", "1"]),
        sandbox.exec(["echo", "2"]),
        sandbox.exec(["echo", "3"]),
    )

    connect_mock.assert_awaited_once()


async def test_aclose_closes_and_is_idempotent(
    fake_record: SandboxHostRecord,
    patched_asyncssh: tuple[AsyncMock, _FakeConnection],
):
    connect_mock, fake_conn = patched_asyncssh
    sandbox = Host(record=fake_record)

    # Before first use: nothing to close, nothing dialed.
    await sandbox.aclose()
    connect_mock.assert_not_called()

    await sandbox.exec(["true"])
    await sandbox.aclose()

    assert fake_conn.closed is True
    assert fake_conn.wait_closed_called is True

    # Second close: no error, no double wait.
    fake_conn.wait_closed_called = False
    await sandbox.aclose()
    assert fake_conn.wait_closed_called is False


async def test_async_context_manager_closes_on_exception(
    fake_record: SandboxHostRecord,
    patched_asyncssh: tuple[AsyncMock, _FakeConnection],
):
    _, fake_conn = patched_asyncssh

    with pytest.raises(RuntimeError):
        async with Host(
            record=fake_record,
        ) as sandbox:
            await sandbox.exec(["true"])
            raise RuntimeError("body fails")

    assert fake_conn.closed is True


async def test_upload_pushes_via_sftp(
    fake_record: SandboxHostRecord,
    patched_asyncssh: tuple[AsyncMock, _FakeConnection],
    tmp_path: Path,
):
    _, fake_conn = patched_asyncssh
    sandbox = Host(record=fake_record)

    local = tmp_path / "credentials.json"
    local.write_text('{"token": "..."}')
    await sandbox.upload_file(local=local, remote="/creds/anthropic.json")

    assert fake_conn.sftp.puts == [(str(local), "/creds/anthropic.json", 255 * 1024)]


async def test_upload_raises_a_sandbox_upload_error_when_the_connect_or_transfer_fails(
    fake_record: SandboxHostRecord,
    patched_asyncssh: tuple[AsyncMock, _FakeConnection],
    tmp_path: Path,
):
    connect_mock, fake_conn = patched_asyncssh
    local = tmp_path / "plan.pdf"
    local.write_bytes(b"%PDF")

    fake_conn.sftp.put = AsyncMock(side_effect=asyncssh.SFTPConnectionLost("Connection lost"))
    with pytest.raises(SandboxUploadError, match="/work/plan.pdf: SFTPConnectionLost"):
        await Host(record=fake_record).upload_file(local=local, remote="/work/plan.pdf")

    connect_mock.side_effect = ConnectionRefusedError("refused")
    with pytest.raises(SandboxUploadError, match="/work/plan.pdf: ConnectionRefusedError"):
        await Host(record=fake_record).upload_file(local=local, remote="/work/plan.pdf")


async def test_download_fetches_via_sftp_and_creates_parent_dir(
    fake_record: SandboxHostRecord,
    patched_asyncssh: tuple[AsyncMock, _FakeConnection],
    tmp_path: Path,
):
    _, fake_conn = patched_asyncssh
    sandbox = Host(record=fake_record)

    local = tmp_path / "nested" / "subdir" / "out.jsonl"
    await sandbox.download(remote="/work/runs/42/stdout.jsonl", local=local)

    assert fake_conn.sftp.gets == [("/work/runs/42/stdout.jsonl", str(local))]
    assert local.parent.exists()


async def test_exec_oneshot_shell_quotes_argv(
    fake_record: SandboxHostRecord,
    patched_asyncssh: tuple[AsyncMock, _FakeConnection],
):
    _, fake_conn = patched_asyncssh
    sandbox = Host(record=fake_record)

    await sandbox.exec(["git", "commit", "-m", "hello world; rm -rf /"])

    # Each argv element shell-quoted independently — no expansion of the
    # semicolon, no globbing on the slash.
    assert fake_conn.processes[-1].command == "git commit -m 'hello world; rm -rf /'"


async def test_exec_gives_the_command_its_stdin_text_and_then_eof(
    fake_record: SandboxHostRecord,
    patched_asyncssh: tuple[AsyncMock, _FakeConnection],
):
    _, fake_conn = patched_asyncssh
    sandbox = Host(record=fake_record)

    await sandbox.exec(["python3", "tally.py"], stdin='{"rows": []}')

    stdin = fake_conn.processes[-1].stdin
    assert stdin.text == '{"rows": []}'
    assert stdin.has_eof


async def test_exec_returns_the_result_of_a_command_that_ended_before_its_stdin_came(
    fake_record: SandboxHostRecord,
    patched_asyncssh: tuple[AsyncMock, _FakeConnection],
):
    # A script that does not read its input can end before Druks writes it.
    _, fake_conn = patched_asyncssh
    fake_conn.is_stdin_closed = True
    fake_conn.run_result = _FakeCompletedProcess(
        exit_status=3, stdout="partial\n", stderr="config.json: not found\n"
    )
    sandbox = Host(record=fake_record)

    result = await sandbox.exec(["sh", "step.sh"], stdin='{"rows": []}', timeout=12.0)

    assert result.returncode == 3
    assert result.stdout == "partial\n"
    assert result.stderr == "config.json: not found\n"
    assert fake_conn.processes[-1].waited_with == {"check": False, "timeout": 12.0}


async def test_exec_without_stdin_closes_the_stdin_of_the_command(
    fake_record: SandboxHostRecord,
    patched_asyncssh: tuple[AsyncMock, _FakeConnection],
):
    # asyncssh leaves stdin open when it has no text to send. A command that reads stdin
    # to its end then waits until the timeout.
    _, fake_conn = patched_asyncssh
    sandbox = Host(record=fake_record)

    await sandbox.exec(["cat"])

    process = fake_conn.processes[-1]
    assert process.stdin.text == ""
    assert process.stdin_source == asyncssh.DEVNULL


async def test_exec_oneshot_returns_typed_result_with_ok_helper(
    fake_record: SandboxHostRecord,
    patched_asyncssh: tuple[AsyncMock, _FakeConnection],
):
    _, fake_conn = patched_asyncssh
    fake_conn.run_result = _FakeCompletedProcess(
        exit_status=0,
        stdout="abc123\n",
        stderr="",
    )
    sandbox = Host(record=fake_record)

    result = await sandbox.exec(["git", "rev-parse", "HEAD"])

    assert isinstance(result, subprocess.CompletedProcess)
    assert result.returncode == 0
    assert result.stdout == "abc123\n"


async def test_exec_oneshot_nonzero_exit_returns_not_raises(
    fake_record: SandboxHostRecord,
    patched_asyncssh: tuple[AsyncMock, _FakeConnection],
):
    _, fake_conn = patched_asyncssh
    fake_conn.run_result = _FakeCompletedProcess(
        exit_status=2,
        stdout="",
        stderr="rg: backend/missing: No such file or directory\n",
    )
    sandbox = Host(record=fake_record)

    result = await sandbox.exec(["rg", "needle", "backend/missing"])

    assert result.returncode == 2
    assert "No such file" in result.stderr


async def test_exec_signal_killed_command_is_not_ok(
    fake_record: SandboxHostRecord,
    patched_asyncssh: tuple[AsyncMock, _FakeConnection],
):
    # A command killed by a signal (an OOM'd git clone → SIGKILL) has no exit status;
    # it must read as failure, not be coerced to a successful 0.
    _, fake_conn = patched_asyncssh
    fake_conn.run_result = _FakeCompletedProcess(
        exit_status=None,
        exit_signal=("KILL", True, "", ""),
        stdout="",
        stderr="",
    )
    sandbox = Host(record=fake_record)

    result = await sandbox.exec(["sh", "-c", "git clone https://example/big"])

    assert result.returncode != 0


async def test_exec_closed_channel_without_status_is_not_ok(
    fake_record: SandboxHostRecord,
    patched_asyncssh: tuple[AsyncMock, _FakeConnection],
):
    # Channel closed with neither exit status nor signal (asyncssh returncode is None):
    # fall back to the -1 sentinel rather than a success.
    _, fake_conn = patched_asyncssh
    fake_conn.run_result = _FakeCompletedProcess(exit_status=None)
    sandbox = Host(record=fake_record)

    result = await sandbox.exec(["true"])

    assert result.returncode == -1


# The local tar half of upload_dir against a real ``tar -xf -``; the SSH half
# is integration-covered.


class _SubprocessTarSink:
    def __init__(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdin is not None
        self._proc = proc
        self._stdin = proc.stdin

    def write(self, data: bytes) -> None:
        self._stdin.write(data)

    async def drain(self) -> None:
        await self._stdin.drain()

    def write_eof(self) -> None:
        self._stdin.write_eof()


async def _roundtrip_via_tar(
    src: Path,
    dst: Path,
    excludes: tuple[str, ...] = (),
    members: tuple[str, ...] | None = None,
) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    untar = await asyncio.create_subprocess_exec(
        "tar",
        "-xmf",
        "-",
        "-C",
        str(dst),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    sink = _SubprocessTarSink(untar)
    try:
        await _stream_local_tar_into(local=src, excludes=excludes, members=members, writer=sink)
    finally:
        rc = await untar.wait()
    if rc != 0:
        stderr = (await untar.stderr.read()).decode() if untar.stderr else ""
        raise AssertionError(f"untar exited {rc}: {stderr}")


async def test_upload_dir_tar_roundtrip_mirrors_tree(tmp_path: Path):
    src = tmp_path / "src"
    (src / "deep" / "nest").mkdir(parents=True)
    (src / "a.txt").write_text("alpha")
    (src / "deep" / "b.txt").write_text("beta")
    (src / "deep" / "nest" / "c.bin").write_bytes(b"\x00\x01\x02")

    dst = tmp_path / "dst"
    await _roundtrip_via_tar(src, dst)

    assert (dst / "a.txt").read_text() == "alpha"
    assert (dst / "deep" / "b.txt").read_text() == "beta"
    assert (dst / "deep" / "nest" / "c.bin").read_bytes() == b"\x00\x01\x02"


async def test_upload_dir_tar_ships_only_the_members(tmp_path: Path):
    src = tmp_path / "src"
    (src / "alpha").mkdir(parents=True)
    (src / "alpha" / "SKILL.md").write_text("alpha")
    (src / "beta").mkdir()
    (src / "beta" / "SKILL.md").write_text("beta")

    dst = tmp_path / "dst"
    await _roundtrip_via_tar(src, dst, members=("beta",))

    assert sorted(path.name for path in dst.iterdir()) == ["beta"]
    assert (dst / "beta" / "SKILL.md").read_text() == "beta"


async def test_upload_dir_tar_honours_excludes(tmp_path: Path):
    src = tmp_path / "src"
    (src / "plugin" / ".in_use").mkdir(parents=True)
    (src / "plugin" / ".in_use" / "12345").write_text("marker")
    (src / "plugin" / ".in_use" / "67890").write_text("marker")
    (src / "plugin" / ".git").mkdir()
    (src / "plugin" / ".git" / "HEAD").write_text("ref: refs/heads/main")
    (src / "plugin" / "node_modules").mkdir()
    (src / "plugin" / "node_modules" / "lodash.js").write_text("noise")
    (src / "plugin" / "skill.md").write_text("real content")

    dst = tmp_path / "dst"
    await _roundtrip_via_tar(
        src,
        dst,
        excludes=(".in_use", ".git", "node_modules"),
    )

    assert (dst / "plugin" / "skill.md").read_text() == "real content"
    assert not (dst / "plugin" / ".in_use").exists()
    assert not (dst / "plugin" / ".git").exists()
    assert not (dst / "plugin" / "node_modules").exists()


async def test_upload_dir_tar_survives_more_warnings_than_a_pipe_holds(tmp_path: Path, caplog):
    src = tmp_path / "src"
    src.mkdir()
    (src / "kept.txt").write_text("kept")
    # tar -h warns once per dangling link, and 2000 warnings overflow a 64 KiB pipe.
    for index in range(2000):
        (src / f"missing-{index}").symlink_to(tmp_path / "nowhere")

    dst = tmp_path / "dst"
    await _roundtrip_via_tar(src, dst)

    assert (dst / "kept.txt").read_text() == "kept"
    assert "missing-1999" in caplog.text


async def test_write_secret_raises_when_the_remote_write_fails(fake_record):
    # push() now writes the harness OAuth credential through write_secret, so a
    # failed remote write must fail the run, not start the agent unauthenticated.
    sandbox = Host(record=fake_record)

    async def failing_exec(cmd, *, timeout=30.0):
        return subprocess.CompletedProcess(cmd, 1, "", "permission denied")

    sandbox.exec = failing_exec  # type: ignore[method-assign]

    with pytest.raises(SandboxError) as error:
        await sandbox.write_secret(remote="/home/exedev/.codex/auth.json", secret="s3cret-token")

    # The secret must never ride the surfaced error.
    assert "s3cret-token" not in str(error.value)
    assert "permission denied" in str(error.value)


@pytest.mark.parametrize(
    ("buffer_limit", "chunks"),
    [
        (20, [b"first line\nsecond", b" line\nthird line\n"]),
        # The cut lands on a line start: that line is kept whole.
        (11, [b"first line\n", b"third line\n"]),
    ],
)
async def test_tee_stream_trims_the_buffer_to_whole_lines(tmp_path: Path, buffer_limit, chunks):
    async def tail():
        for chunk in chunks:
            yield chunk

    buffer = bytearray()
    await _tee_stream(tail(), tmp_path / "stdout.jsonl", buffer, buffer_limit)

    assert buffer == b"third line\n"
    assert (tmp_path / "stdout.jsonl").read_bytes() == b"".join(chunks)


class _LocalProcess:
    """A command that runs here, in the shape of a process of asyncssh."""

    def __init__(self, process: asyncio.subprocess.Process) -> None:
        self._process = process
        self.stdout = process.stdout

    def terminate(self) -> None:
        self._process.terminate()

    async def wait(self) -> _FakeCompletedProcess:
        # As in asyncssh, the process ends with its stderr.
        stderr = await self._process.stderr.read()
        return _FakeCompletedProcess(exit_status=await self._process.wait(), stderr=stderr)


class _LocalConnection:
    async def create_process(self, command: str, *, encoding: None) -> _LocalProcess:
        return _LocalProcess(
            await asyncio.create_subprocess_shell(
                command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
        )

    async def run(self, command: str, *, stdin: Path, encoding: None) -> _FakeCompletedProcess:
        with stdin.open("rb") as source:
            completed = subprocess.run(command, shell=True, stdin=source, capture_output=True)
        return _FakeCompletedProcess(exit_status=completed.returncode, stderr=completed.stderr)


class _LocalBox(Host):
    """A box whose commands run here."""

    async def _ensure_conn(self) -> _LocalConnection:
        return _LocalConnection()

    async def exec(self, cmd, *, cwd="", timeout=30.0, stdin=""):
        return subprocess.run(cmd, cwd=cwd or None, input=stdin, capture_output=True, text=True)


@pytest.fixture
def local_boxes(tmp_path, monkeypatch, fake_record):
    """Two boxes in turn: the one that a usage limit stopped, then a new one. Each has a
    home of its own. Only the old box has a work root."""
    homes = {"old": tmp_path / "old", "new": tmp_path / "new"}
    (homes["old"] / "work").mkdir(parents=True)
    current = {"home": homes["old"]}
    monkeypatch.setattr(layout, "get_remote_home", lambda _user: str(current["home"]))

    def use(name: str) -> Path:
        """Use the box ``name``. Return its work root."""
        current["home"] = homes[name]
        return homes[name] / "work"

    return _LocalBox(record=fake_record), use


async def test_the_files_of_the_agent_come_back_on_a_new_box(tmp_path, local_boxes):
    box, use = local_boxes
    old = use("old")
    for path, text in [
        ("table.csv", "a,b"),
        ("notes/plan.md", "plan"),
        (".scratch", "x"),
        ("repo/src.py", "pushed"),
        ("related/other/src.py", "pushed"),
        ("runs/call-1/stdout.jsonl", "{}"),
        (".druks-files/call-1/file-1/input.pdf", "pdf"),
    ]:
        (old / path).parent.mkdir(parents=True, exist_ok=True)
        (old / path).write_text(text)
    archive = tmp_path / "artifacts" / "call-1" / "work.tar"

    await box.download_work_files(local=archive)
    new = use("new")
    await box.upload_work_files(local=archive)

    kept = sorted(str(path.relative_to(new)) for path in new.rglob("*") if path.is_file())
    assert kept == [".scratch", "notes/plan.md", "table.csv"]
    assert (new / "table.csv").read_text() == "a,b"


async def test_only_the_files_of_one_agent_of_a_shared_box_come_back(tmp_path, local_boxes):
    box, use = local_boxes
    box.agent_folder = "mine"
    old = use("old")
    for path, text in [
        ("agents/mine/table.csv", "a,b"),
        ("agents/mine/repo/src.py", "pushed"),
        ("agents/mine/.druks-files/call-1/file-1/input.pdf", "pdf"),
        ("agents/other/table.csv", "of another agent"),
        ("repo/src.py", "the one clone"),
        ("runs/call-1/stdout.jsonl", "{}"),
    ]:
        (old / path).parent.mkdir(parents=True, exist_ok=True)
        (old / path).write_text(text)
    archive = tmp_path / "artifacts" / "call-1" / "work.tar"

    await box.download_work_files(local=archive)
    new = use("new")
    await box.upload_work_files(local=archive)

    kept = sorted(str(path.relative_to(new)) for path in new.rglob("*") if path.is_file())
    assert kept == ["agents/mine/table.csv"]


async def test_a_box_with_no_file_of_the_agent_leaves_no_archive(tmp_path, local_boxes):
    box, use = local_boxes
    old = use("old")
    (old / "repo").mkdir()
    (old / "repo" / "src.py").write_text("pushed")
    archive = tmp_path / "artifacts" / "call-1" / "work.tar"

    await box.download_work_files(local=archive)

    assert not archive.exists()


async def test_files_over_the_limit_are_not_saved(tmp_path, local_boxes, monkeypatch):
    box, use = local_boxes
    (use("old") / "table.csv").write_text("a,b")
    monkeypatch.setattr(host_module, "MAX_WORK_ARCHIVE_BYTES", 100)
    archive = tmp_path / "artifacts" / "call-1" / "work.tar"

    with pytest.raises(SandboxDownloadError, match="take more than 100 bytes"):
        await box.download_work_files(local=archive)

    assert not archive.exists()


async def test_a_tar_that_fails_leaves_no_archive(tmp_path, local_boxes):
    box, use = local_boxes
    use("new")
    archive = tmp_path / "artifacts" / "call-1" / "work.tar"

    with pytest.raises(SandboxDownloadError, match="exited 2: .*Cannot open"):
        await box.download_work_files(local=archive)

    assert not archive.exists()
