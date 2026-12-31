---
title: "Google"
---

## Connect a Google Cloud OAuth client

Sign in on each service card you need. If the card has no sign-in option, ask an admin to configure it. Several cards can share one Google Cloud client.

1. Enable the service API in Google Cloud. Sheets and Docs also need Drive for file operations.
2. Create a **Web application** client. Register the [redirect URI](https://developers.google.com/identity/protocols/oauth2/web-server#uri-validation) for your [dashboard](/operate/network#choose-addresses-in-druks-toml).
   - Local Docker — `http://127.0.0.1:8001/api/oauth/callback`
   - Server — `https://<dashboard-host>/api/oauth/callback`
3. Choose the [OAuth audience](https://support.google.com/cloud/answer/15549945?hl=en).
4. As a Druks admin, enter the client ID and secret on each card in **Settings → Connections**.

| Audience | Who can connect |
| --- | --- |
| Internal | Users in your Workspace organization, subject to administrator restrictions |
| External, testing | Listed test users. Consent expires after seven days. |
| External, production | Unverified restricted scopes can trigger a warning and a 100-user lifetime limit. Check Google’s [verification requirements](https://developers.google.com/identity/protocols/oauth2/production-readiness/restricted-scope-verification). |

## Access

Check the full grant before requesting write access. Gmail, `drive` and `drive.readonly` use restricted scopes. `drive.file` limits access to files the client creates or the user opens with it.

| `access` | Google scope | Permission |
| --- | --- | --- |
| `gmail.read` | `gmail.readonly` | Read mail and mailbox settings |
| `gmail.compose` | `gmail.compose` | Create drafts and send mail |
| `gmail.modify` | `gmail.modify` | Read, label, draft and send mail. Excludes permanent deletion. |
| `google_analytics.read` | `analytics.readonly` | Read accessible properties |
| `google_calendar.events` | `calendar.events.owned` | Create and change events on owned calendars |
| `google_calendar.read` | `calendar.events.owned.readonly` | Read events on owned calendars |
| `google_sheets.read` | `spreadsheets.readonly` | Read accessible spreadsheets |
| `google_sheets.write` | `spreadsheets`, `drive` | Create and edit spreadsheets and manage all Drive files |
| `google_docs.read` | `documents.readonly` | Read accessible documents |
| `google_docs.write` | `documents`, `drive` | Create and edit documents and manage all Drive files |
| `google_drive.read` | `drive.readonly` | Read and download accessible files, including shared drives |
| `google_drive.files` | `drive.file` | Upload and manage files created through this client |
| `google_search_console.read` | `webmasters.readonly` | Read accessible properties |
| `google_slides.read` | `presentations.readonly` | Read accessible presentations |
| `google_slides.write` | `presentations` | Create and edit accessible presentations |

Druks has no file picker. Pass a known ID to Sheets, Docs or Slides. Use [Drive](/clients/google-drive) to find or export presentations. For a step that reads existing Drive files and uploads new files, request both Drive grants.

## Examples and clients

| Service | Workflow examples | Python client |
| --- | --- | --- |
| Gmail | [Watch Gmail](/recipes/google-watch-gmail) · [Read an email](/recipes/google-read-an-email) · [Read a thread](/recipes/google-read-a-thread) · [Send an email](/recipes/google-send-an-email) | [Gmail](/clients/gmail) |
| Calendar | [Watch events](/recipes/google-watch-google-calendar) | — |
| Drive | [Watch files](/recipes/google-watch-google-drive) · [Read a file](/recipes/google-read-a-drive-file) | [Drive](/clients/google-drive) |

Other clients include [Analytics](/clients/google-analytics), [Docs](/clients/google-docs), [Search Console](/clients/google-search-console) and [Slides](/clients/google-slides).

[Troubleshoot Google requests](/fix/google)
