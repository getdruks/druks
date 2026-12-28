---
title: "GitLab client"
---

```python
from druks.services.gitlab import Gitlab

client = await Gitlab.get_client()
```

[API reference](https://docs.gitlab.com/api/rest/)

- [`list_issues(project, params=None)`](https://docs.gitlab.com/api/issues/#list-all-project-issues)
- [`get_issue(project, issue_iid)`](https://docs.gitlab.com/api/issues/#retrieve-a-project-issue)
- [`create_issue(project, body)`](https://docs.gitlab.com/api/issues/#create-an-issue)
- [`create_issue_note(project, issue_iid, body)`](https://docs.gitlab.com/api/notes/#create-an-issue-note)
- [`list_merge_requests(project, params=None)`](https://docs.gitlab.com/api/merge_requests/#list-project-merge-requests)
- [`get_merge_request(project, merge_request_iid)`](https://docs.gitlab.com/api/merge_requests/#retrieve-a-merge-request)
- [`create_merge_request_note(project, merge_request_iid, body)`](https://docs.gitlab.com/api/notes/#create-a-merge-request-note)
- [`list_pipelines(project, params=None)`](https://docs.gitlab.com/api/pipelines/#list-project-pipelines)
- [`get_pipeline(project, pipeline_id)`](https://docs.gitlab.com/api/pipelines/#retrieve-a-single-pipeline)
- [`download_tarball(project)`](https://docs.gitlab.com/api/repositories/#retrieve-file-archive-from-a-repository)

For `issue_iid` and `merge_request_iid`, use the number shown within the project. Pipeline calls take the pipeline ID. Repeated notes can appear twice.

Errors include `GitlabError`.

[GitLab setup](/services/gitlab)
