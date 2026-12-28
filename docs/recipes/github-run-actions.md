---
title: "Start a GitHub Actions workflow"
sidebarTitle: "GitHub · Run an Actions workflow"
---

Give the [GitHub App](/services/github-permissions) **Actions: Read and write** permission. Replace `acme/portal`, `deploy.yml`, `main` and the input with values for your repository. **Calling this function starts a real workflow.**

```python
from druks.services.github import Github

async def deploy(environment: str) -> dict:
    github = await Github.get_client("acme/portal")
    run_id = await github.dispatch_workflow(
        "acme/portal", "deploy.yml", ref="main", inputs={"environment": environment}
    )
    return await github.get_workflow_run("acme/portal", run_id)
```

`dispatch_workflow` returns the GitHub Actions run ID. `get_workflow_run` reads the current state without waiting for completion. Open `html_url` to follow the run. Check `conclusion` when `status` is `completed`.
