---
title: "Post a GitHub check from Python"
sidebarTitle: "GitHub · Post a check"
---

Give the [GitHub App](/services/github-permissions) **Checks: Read and write** permission. In this example, supply your own `lint` function. It must return findings with a file path, line number and message.

```python
from druks.services.github import Github
from druks.signals import subscribe

@subscribe("github.pr_synchronized", is_fork=False, author_can_write=True)
async def check_the_head(*, repo: str, head_sha: str, **_: object) -> None:
    findings = await lint(repo, head_sha)
    github = await Github.get_client(repo)
    await github.post_check_run(
        repo,
        head_sha=head_sha,
        name="night-watch",
        status="completed",
        conclusion="failure" if findings else "success",
        title=f"{len(findings)} findings",
        summary="One annotation per finding.",
        annotations=[
            {
                "path": finding.path,
                "start_line": finding.line,
                "end_line": finding.line,
                "annotation_level": "failure",
                "message": finding.message,
            }
            for finding in findings
        ],
    )
```

A new commit on a [pull request](/events/github#pull-requests) from a writer in the same repository triggers the check. Open the commit’s checks to see **night-watch**. A second call with the same name and commit updates the existing check.
