---
title: "Sentry client"
---

```python
from druks.services.sentry import Sentry

client = await Sentry.get_client()
```

[API reference](https://docs.sentry.io/api/)

- [`list_projects(organization)`](https://docs.sentry.io/api/organizations/list-an-organizations-projects/)
- [`list_issues(organization, params=None)`](https://docs.sentry.io/api/events/list-an-organizations-issues/)
- `list_new_issues(position, *, project=None)`
- [`get_issue(organization, issue_id)`](https://docs.sentry.io/api/events/retrieve-an-issue/)
- [`get_event(organization, issue_id, event_id="recommended")`](https://docs.sentry.io/api/events/retrieve-an-issue-event/)
- [`update_issue(organization, issue_id, body)`](https://docs.sentry.io/api/events/update-an-issue/)

Check the organization and project before changing an issue. An event identifies one occurrence.

Errors include `SentryError`.

[Sentry setup](/services/sentry)
