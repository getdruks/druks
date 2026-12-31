---
title: "Jira"
---

## Connect Jira

Open **Settings → Connections → Jira**. Enter the Jira Cloud base URL, account email and webhook secret. Put the Atlassian API token in **API key**. For an Atlassian service account, use its `serviceaccount.atlassian.com` address.

**Trigger the rule only on a status change.** A comment trigger can start an endless loop of replies.

In Jira Automation, use **Send web request** with `https://<webhook-host>/_external/jira/events/`.

Select **Issue data (Jira format)** as its body. Druks accepts the REST issue
JSON under `issue`. Put the same webhook secret in the `x-druks-webhook-token` header.
Put `{{initiator.accountId}}` in the `x-jira-initiator` header so that Druks
knows who moved the ticket. See [Jira's user smart
values](https://support.atlassian.com/cloud-automation/docs/jira-smart-values-users/).

If the initiator header is missing, the audit log shows HTTP 400. [Configure the tracker](/use/trackers).
