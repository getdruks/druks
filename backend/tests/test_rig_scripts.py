import shutil
import subprocess
from pathlib import Path

import pytest

SANDBOX = Path(__file__).resolve().parents[1] / "druks" / "sandbox"
RIG = SANDBOX / "druks-rig.sh"
BIND = SANDBOX / "druks-rig-bind.sh"
COMMIT = ("git", "-c", "user.name=a", "-c", "user.email=a@localhost", "commit", "-q", "-m")


def run(*command: str, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=cwd, env=env, check=False, capture_output=True, text=True)


@pytest.fixture
def boxes(tmp_path: Path):
    """The agent's repository and the rig's, on one machine. `ssh rig` runs the door, as
    tailcat does for each session on a rig."""
    rig = tmp_path / "work" / "repo"
    rig.mkdir(parents=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    ssh = bin_dir / "ssh"
    ssh.write_text(f'#!/bin/sh\nshift\nSSH_ORIGINAL_COMMAND="$*" exec sh {BIND} door\n')
    ssh.chmod(0o755)
    if not shutil.which("flock", path="/usr/bin:/bin"):
        # macOS has no flock. Linux, where the script runs, has it.
        flock = bin_dir / "flock"
        flock.write_text("#!/bin/sh\n")
        flock.chmod(0o755)
    env = {"HOME": str(tmp_path), "PATH": f"{bin_dir}:/usr/bin:/bin"}
    run("git", "init", "-q", str(rig), cwd=tmp_path, env=env)
    box = tmp_path / "box"
    run("git", "init", "-q", str(box), cwd=tmp_path, env=env)
    (box / ".gitignore").write_text("*.cache\n")
    (box / "app.py").write_text("value = 1\n")
    run("git", "add", "--all", cwd=box, env=env)
    run(*COMMIT, "first", cwd=box, env=env)
    return box, rig, env


def test_run_copies_the_work_runs_the_command_and_brings_changes_back(boxes):
    box, rig, env = boxes
    (box / "app.py").write_text("value = 1\n# uncommitted\n")
    (box / "new.txt").write_text("untracked\n")
    command = "cat new.txt; tail -1 app.py; echo formatted >> app.py; echo x > build.cache; exit 3"

    result = run("sh", str(RIG), "run", command, cwd=box, env=env)

    assert result.returncode == 3, result.stderr
    assert result.stdout == "untracked\n# uncommitted\n"
    assert (box / "app.py").read_text() == "value = 1\n# uncommitted\nformatted\n"
    # An ignored file stays on the rig. The agent's index is as it was.
    assert not (box / "build.cache").exists()
    assert (rig / "build.cache").exists()
    status = run("git", "status", "--short", cwd=box, env=env).stdout
    assert status == " M app.py\n?? new.txt\n"
    # The rig's HEAD is a commit. Its status holds nothing that the box lacks.
    assert run("git", "status", "--short", cwd=rig, env=env).stdout == ""
    assert run("git", "rev-parse", "--verify", "--quiet", "HEAD", cwd=rig, env=env).returncode == 0


def test_a_failed_pull_keeps_the_command_s_code_and_the_change_on_the_rig(boxes):
    box, rig, env = boxes
    # The agent edits the file while the command runs. The rig's change then does not apply.
    command = f"echo formatted >> app.py; echo edited > {box}/app.py; exit 3"

    result = run("sh", str(RIG), "run", command, cwd=box, env=env)

    assert result.returncode == 3
    assert "patch does not apply" in result.stderr
    assert (box / "app.py").read_text() == "edited\n"
    # The rig's HEAD stays at the copy. A later pull brings the change again.
    assert run("git", "status", "--short", cwd=rig, env=env).stdout == "M  app.py\n"


def test_push_copies_a_repository_with_no_commit_and_no_index(boxes, tmp_path):
    _, rig, env = boxes
    fresh = tmp_path / "fresh"
    run("git", "init", "-q", str(fresh), cwd=tmp_path, env=env)
    (fresh / "notes.txt").write_text("draft\n")

    result = run("sh", str(RIG), "push", cwd=fresh, env=env)

    assert result.returncode == 0, result.stderr
    assert (rig / "notes.txt").read_text() == "draft\n"


def test_a_second_pull_brings_nothing(boxes):
    box, _, env = boxes
    run("sh", str(RIG), "run", "echo formatted >> app.py", cwd=box, env=env)

    result = run("sh", str(RIG), "pull", cwd=box, env=env)

    assert result.returncode == 0, result.stderr
    assert (box / "app.py").read_text() == "value = 1\nformatted\n"


def test_connect_puts_the_rig_first_in_the_ssh_config_once_and_opens_the_connection(tmp_path):
    ssh = tmp_path / "bin" / "ssh"
    ssh.parent.mkdir()
    ssh.write_text('#!/bin/sh\necho "$*" >> "$HOME/calls"\n')
    ssh.chmod(0o755)
    env = {"HOME": str(tmp_path), "PATH": f"{ssh.parent}:/usr/bin:/bin"}
    (tmp_path / ".druks").mkdir()
    (tmp_path / ".ssh").mkdir()
    (tmp_path / ".ssh" / "config").write_text("Host github.com\n  User git\n")

    run("sh", str(BIND), "connect", "tcpGFwWCC_Tc-RRb", cwd=tmp_path, env=env)
    result = run("sh", str(BIND), "connect", "tcpGFwWCC_Tc-RRb", cwd=tmp_path, env=env)

    assert result.returncode == 0, result.stderr
    druks = tmp_path / ".druks"
    assert (tmp_path / ".ssh" / "config").read_text() == (
        f"Include {druks}/rig_ssh_config\nHost github.com\n  User git\n"
    )
    proxy = f"ProxyCommand {druks}/tailcat --key={druks}/rig.private.json tcpGFwWCC_Tc-RRb 22"
    assert proxy in (druks / "rig_ssh_config").read_text()
    # The second binding first ends the connection of the first one.
    assert (tmp_path / "calls").read_text() == "-O exit rig\nrig true\n" * 2


def test_an_unknown_verb_is_refused(boxes):
    box, _, env = boxes

    result = run("sh", str(RIG), "sync", cwd=box, env=env)

    assert result.returncode == 2
    assert "usage: rig push | rig pull | rig run 'COMMAND'" in result.stderr
