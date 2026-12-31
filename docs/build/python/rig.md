---
title: "Request a separate test machine"
---

A rig is a separate sandbox for commands such as a test suite. You can give it a larger machine. The agent keeps its usual machine.

**The agent can run any command on the rig.** A prompt does not restrict those commands.

Set `workspace_class = NightWatchWorkspace` on your workflow and `allow_rig=True` on the instruction.

```python
from druks.apps import App
from druks.sandbox import Sandbox
from druks.schemas import InstructionOutput
from druks.workflows import Instruction
from druks.workspaces import RepoWorkspace

class Fix(InstructionOutput):
    summary: str

class NightWatchWorkspace(RepoWorkspace):
    rig = Sandbox(setup="sandboxes/rig.sh")

    @classmethod
    async def get_rig(cls, subject):
        return cls.rig

class NightWatch(App):
    name = "night_watch"

    fix = Instruction(prompt="night_watch/fix.md", contract=Fix, allow_rig=True)
```

`get_rig` returns a `Sandbox`, or `None` for a subject with no rig. `setup`, `script`, and
`env` work as they do for a workflow's sandbox. Druks builds the image when a call with
`allow_rig=True` starts, once for each version of the script. `machine` names the
[machine](/operate/machines) of the rig, which gives its size. Without it, the rig
runs on the default machine. Each installation names its own machines, so read the name
from configuration, as Software Factory reads `rig.machine` from a repository. Do not
write it in code. For a name that the installation does not declare, a call with
`allow_rig=True` fails with `UnknownMachineError`, which lists the machines.

Druks creates the rig when the agent calls `provision_rig`. Each run can have one rig. One agent call can use it at a time. Druks connects the agent’s sandbox to the empty rig. Tell the agent what to copy and run.

```markdown
Call provision_rig. Start the database with `~/rig run 'docker compose up -d'`. Then run
the test suite with `~/rig run 'make test'`.
```

On its own sandbox the agent has `ssh rig '<command>'` and three commands that copy work:

- `~/rig push` sends the repository to the rig, uncommitted and untracked files included.
- `~/rig pull` brings back the files that a command changed.
- `~/rig run '<command>'` pushes, runs the command on the rig, and pulls.

Ignored files stay where they are. Thus, the caches that a command builds stay on the
rig. On the rig, the repository is one commit at a detached `HEAD`, with no history and
no tags.

The rig has no access to workspace secrets. It cannot initiate a connection to the agent’s sandbox. Druks removes the rig when the run waits at a gate or a sleep, and when the run
ends.

Both sandboxes download the pinned `tailcat` release from GitHub for the tunnel. The first
contact between them goes through Tailscale's public relays. Each sandbox needs outbound
internet access. It also needs `curl`, `git`, `jq`, and `ssh`, which the platform images
have.
