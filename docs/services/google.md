---
title: "Google"
description: "Connect a Google Cloud OAuth client to Gmail, Google Calendar, Google Sheets, and Google Docs, and see what each sign-in permits."
---

Druks has four Google services that people sign in to: `gmail`,
`google_calendar`, `google_sheets`, and `google_docs`. Each is in an
installation when an enabled app uses it or `druks.toml` turns it on, such as
`[services.google_docs]`. See
[Services of Druks](/configuration#services-of-druks).

A step of an App file names what the token of a sign-in can do. See
[The access of a step](/manifest-files#the-access-of-a-step).

## Connect a Google Cloud OAuth client

Each service has its own card and its own sign-ins, because a sandbox sends a
sign-in only to the host of its service. One Google Cloud OAuth client can
serve each card:

1. In Google Cloud Console, enable the API of the service: the Gmail API, the
   Google Calendar API, the Google Sheets API, or the Google Docs API.
2. Create an OAuth 2.0 Client ID of type Web application, with the authorized
   redirect URI `https://<dashboard-host>/api/oauth/callback`.
3. Paste the client ID and the client secret on the card in **Settings →
   Connections → Services**.

Google restricts the Gmail scopes, and the `drive` scope of `google_sheets.write`
and `google_docs.write`. On the OAuth consent screen of the client, leave
Publishing status as Testing, and add each person who signs in to Gmail, Google
Sheets, or Google Docs as a Test user. Google refuses the sign-in of anyone
else.

## What each sign-in permits

| Service | Host | Name in `access` | Scope of Google | What it permits |
| --- | --- | --- | --- | --- |
| `gmail` | `gmail.googleapis.com` | `gmail.read` | `gmail.readonly` | Read the mail and the settings of the mailbox |
| `gmail` | `gmail.googleapis.com` | `gmail.compose` | `gmail.compose` | Make a draft and send mail |
| `gmail` | `gmail.googleapis.com` | `gmail.modify` | `gmail.modify` | Read, label, make a draft, and send mail. Not delete mail for good |
| `google_calendar` | `www.googleapis.com` | `google_calendar.events` | `calendar.events.owned` | Make and change events on the calendars that the person owns |
| `google_sheets` | `sheets.googleapis.com` | `google_sheets.read` | `spreadsheets.readonly` | Read each spreadsheet that the person can open |
| `google_sheets` | `sheets.googleapis.com` | `google_sheets.write` | `spreadsheets`, `drive` | Make spreadsheets, read and edit each spreadsheet that the person can open, and see, edit, and delete each file in their Drive |
| `google_docs` | `docs.googleapis.com` | `google_docs.read` | `documents.readonly` | Read each document that the person can open |
| `google_docs` | `docs.googleapis.com` | `google_docs.write` | `documents`, `drive` | Make documents, read and edit each document that the person can open, and see, edit, and delete each file in their Drive |

A sign-in to `google_sheets` or `google_docs` reaches each spreadsheet or
document that the person can open, not only the files that Druks made. Druks
offers no file selection, so a step reads or edits a file by an ID that it
already has. Each write name also asks for `drive`, as other integrations of
Google Sheets and Google Docs do: copying, finding, and sharing a file go
through the
[Drive API](https://developers.google.com/workspace/drive/api/reference/rest/v3).

## Google Docs in a Python app

`GoogleDocs.get_client(connection)`, from `druks.services.google_docs`, gives
the client of a sign-in. It makes three calls of the
[Google Docs API](https://developers.google.com/docs/api/reference/rest). Each
call sends Google's JSON as it is, and returns Google's answer:

- `get_document(document_id)`
- `create_document(title)`
- `batch_update(document_id, body)`, where `body` holds `requests` and, if you
  need it, `writeControl`

`documents.create` takes no idempotency key. A step that runs again after an
interruption can make a second document, so make the document in a step of its
own.

When Google refuses a request, the client raises `GoogleError`, from
`druks.services.google`. Its message names the request, and Google's status and
message.
