---
title: "Linear"
---

## Connect Linear

1. In Linear, create a [webhook](https://linear.app/developers/webhooks) for the teams you use. Select **Issues** and **Issue comments**. Set the URL to `https://<webhook-host>/_external/linear/events/`.
2. In **Settings → Connections**, select **Connect** for Linear. Enter the webhook secret.
3. Install the app with read and write access to act as the app. To act as the key owner, select **Use an API key instead**. Save.
4. In **Software Factory → Settings**, select Linear and save. Check that the status choices load.

For a [restricted app](/use/assignment), each person who triggers a build needs a Linear sign-in and app access.

[Choose a trigger status](/use/trackers) · [Match a person to a build](/use/assignment)
