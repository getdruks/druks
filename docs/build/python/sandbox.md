---
title: "Declare a sandbox"
---

To install extra tools, add a setup script to the package and point your workflow’s `sandbox` attribute at it.

```python
from druks.sandbox import Sandbox
from druks.workflows import Workflow

class BuildSite(Workflow):
    sandbox = Sandbox(setup="sandboxes/build.sh")

    async def run(self) -> None:
        ...
```

Save `sandboxes/build.sh` beside the workflow module, relative to its directory. Druks reads the file at import. Drukbox builds the template when needed. The base, toolchain and script contents identify the template.

## What runs first

The [sandbox image](/operate/images) includes the toolchain at `backend/druks/sandbox/toolchain/toolchain.sh`. It supplies git, gh, Node, Claude Code, Codex, OpenCode, Pi and the Pi MCP adapter. The adjacent lockfile pins CLI versions. A custom base can keep tools it already has.

Druks installs the toolchain before the workflow script. A workflow without a script gets the toolchain alone. A [rig](/build/python/rig) needs `install_toolchain=True` to include it.

## Build options

| Input | Use |
| --- | --- |
| `setup` | Relative script path |
| `script` | Script text from another source. Keep `setup` as the source name. |
| `env` | Plain boot variables. Supply [secrets](/build/python/secrets) separately. |
| `machine` | Only a rig can choose one. Workflows use the installation default. |

`await sandbox.build(label=...)` waits for the template. A failed build raises `TemplateUnavailable`. An unknown [machine](/operate/machines) raises `UnknownMachineError`.

[Prepare the workspace](/build/python/workspace) · [Start a run](/build/python/start)
