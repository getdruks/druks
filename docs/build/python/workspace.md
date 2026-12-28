---
title: "Prepare a workspace"
---

Use `RepoWorkspace` to clone a repository when Druks prepares a new sandbox. These examples assume a `Checkout` subject with `repo` and `ref`.

```python
from druks.workflows import Workflow
from druks.workspaces import RepoWorkspace

class ReviewSite(Workflow):
    subject = Checkout
    workspace_class = RepoWorkspace

    async def run(self) -> None:
        ...
```

The subject supplies `repo` as `owner/name` and `ref` as a commit, branch or `None` for the default branch. Prompts read `{{ workspace.repo_path }}`. A warm host keeps its working tree. A replacement host clones again.

Drukbox configures git and `gh` with a `GH_TOKEN` placeholder. To include other repositories on the same installation, list them after the subject’s repository in the secret’s `resources`.

`RepoWorkspace` gets a read-only GitHub token by default. For a workspace that pushes, set `github_access = "write"`. If you override `get_secrets`, pass `access=cls.github_access` when requesting the GitHub secret.

`RepoWorkspace.github` defaults to the operator App. To use a different identity, declare a `GithubApp` subclass in your app’s `services` module, set the workspace’s `github` attribute to that class and connect its service card. The issuer limits requests to that identity and its repositories.

## Prepare files after startup

Druks calls `get_secrets(subject)`, `get_mcp_servers(subject)` and `get_skills(subject)` before creating the sandbox. Use the subject alone. An explicit [skill list](/build/python/skills) overrides workspace skills.

Use `prepare()` after boot. Keep each database operation short. Use `get_agent_run_kwargs()` for directory access and `get_env()` for shared variables.

```python
class DeployWorkspace(RepoWorkspace):
    async def prepare(self) -> None:
        await super().prepare()
        await self.host.upload_file(local=DEPLOY_SCRIPT, remote="deploy.sh")
```

## Secrets and MCP servers

Override `get_secrets(subject)` to give the sandbox a secret of its own:

```python
from druks.sandbox import SandboxSecret
from druks.workspaces import Workspace

from .services import BillingApi

class InvoiceWorkspace(Workspace):
    @classmethod
    async def get_secrets(cls, subject) -> list[SandboxSecret]:
        return [
            SandboxSecret(
                name="billing_token",
                secret_id=(await BillingApi.get()).id,
                host="api.billing.example",
            )
        ]
```

The vault row supplies the credential. Drukbox exposes `BILLING_TOKEN` as a placeholder. The [proxy](/operate/credentials) sends the value only to the named host. For `github.com`, Drukbox configures GitHub tools. Without `host`, the name selects a catalog entry.

For a fixed service credential, [list it on the instruction](/build/python/secrets).

Override `get_mcp_servers(subject)` to add a server with its own credential. Here `get_review_actor()` is your app’s lookup for a GitHub identity.

```python
from druks.sandbox import SandboxMcpServer

class BuildWorkspace(RepoWorkspace):
    @classmethod
    async def get_mcp_servers(cls, subject) -> tuple[SandboxMcpServer, ...]:
        actor = await get_review_actor()
        return (
            SandboxMcpServer(
                name="github",
                url="https://api.githubcopilot.com/mcp/",
                secret_id=(await actor.service.get()).id,
                resources=(subject.repo,),
            ),
        )
```

This GitHub MCP server has read access. For tools that write, pass `access="write"` to `SandboxMcpServer`. The server name determines the token placeholder, here `MCP_GITHUB_TOKEN`. A workspace server takes precedence over a registry server with the same name.

- Druks combines workspace servers with enabled servers from the registry.
- Python instructions default to `include_mcp=True`. Set it to `False` to exclude these servers or `None` to include them only for a saved agent.
- `agent_services=` narrows a saved agent’s servers and sign-ins. An empty list excludes all of the saved agent’s services. An unknown name fails before startup. The browser and rig servers remain available.

## Run a command

Call `exec` from `run()` or a step. It runs in the workspace directory with the workspace secrets.

```python
from druks.sandbox import Sandbox
from druks.workflows import FatalError, Workflow
from druks.workspaces import RepoWorkspace

class Lint(Workflow):
    subject = Checkout
    sandbox = Sandbox(setup="sandboxes/lint.sh")
    workspace_class = RepoWorkspace

    async def run(self) -> None:
        result = await self.exec(["ruff", "check", "."], timeout=300)
        if result.returncode:
            raise FatalError(result.stdout)
```

The result is a `subprocess.CompletedProcess`: `returncode`, `stdout`, and `stderr`.

Use `stdin=` for text input and `secrets=` for additional credentials for one command.

```python
result = await self.exec(["python3", "tally.py"], stdin=json.dumps({"rows": rows}))
```

Keep durable state outside the VM. Normally Druks releases it after the command. With `steps_reuse_sandbox = True`, a gate, sleep, different credentials or the end of the run can still release it. See [usage limits](/use/limits).
