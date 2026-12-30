---
title: "Google"
description: "Connect Google services with a Google Cloud OAuth client and check what each sign-in permits."
---

Druks loads a Google service when an enabled app uses it or when you enable
it in `druks.toml`, for example with `[services.google_docs]`.
See [Services of Druks](/configuration#services-of-druks).

A step of an App file names what the token of a sign-in can do. See
[The access of a step](/manifest-files#the-access-of-a-step).

## Connect a Google Cloud OAuth client

Each service has its own card and its own sign-ins, because a sandbox sends a
sign-in only to the host of its service. One Google Cloud OAuth client can
serve each card:

1. In Google Cloud Console, enable the API of the service: the Gmail API, the
   Google Calendar API, the Google Sheets API, the Google Docs API, the Google
   Drive API, the Google Slides API, the Google Analytics Data API, or the Google
   Search Console API.
2. Create an OAuth 2.0 Client ID of type Web application, with the authorized
   redirect URI `https://<dashboard-host>/api/oauth/callback`.
3. Paste the client ID and the client secret on the card in **Settings → Connections**.

Google restricts the Gmail scopes, the `drive` scope of `google_sheets.write`
and `google_docs.write`, and the `drive.readonly` scope of `google_drive.read`.
Google does not restrict `drive.file`, the scope of `google_drive.files`.

Choose the [OAuth audience](https://support.google.com/cloud/answer/15549945?hl=en)
for the project.

- Use **Internal** if the project and all users belong to one Google Workspace
  organization. It needs no verification. Your administrator can restrict access
  to Gmail.
- With **External** and **Testing**, add each person who signs in as a test user.
  Google refuses the sign-in of anyone else. A sign-in ends seven days after
  consent, and then that person must sign in again.
- With **External** and **In production**, Google shows a warning at sign-in
  for a restricted scope that it did not verify. Google limits such a project to
  100 new users over its lifetime, and can require
  [verification](https://developers.google.com/identity/protocols/oauth2/production-readiness/restricted-scope-verification)
  before it permits access. Druks receives the data of the person on its server,
  so the verification includes a security assessment each year.

## Start a workflow when an email arrives

Gmail comes with the watcher `gmail-new-emails`. A new `druks.toml` from
`druks setup` enables Gmail. On an existing installation, add this table if
no app loads Gmail, then restart Druks.

```toml
[services.gmail]
enabled = true
```

An admin can select the event before anyone connects the Gmail card or
signs in. To start runs, enable the [Gmail API](https://developers.google.com/workspace/gmail/api/reference/rest)
and [connect the OAuth client](#connect-a-google-cloud-oauth-client) on the
Gmail card.

1. As an admin, open **Workflows → New workflow**. Give the workflow a name
   in **Setup**.
2. In **Start → How it starts**, select **When something happens in a service**.
3. Select **Gmail**, then **A new email arrives**.
4. Add a step. For example, ask an agent to classify an invoice from the
   subject and snippet.
5. Save the workflow. Without [the app server](/deployment#the-app-server),
   restart Druks.
6. As the mailbox owner, sign in to Gmail under **Settings → Connections**. If your sign-in lacks `gmail.read`, the scope `gmail.readonly`,
   reconnect it.
7. Allow the workflow on that sign-in.

The editor adds the `account` input of type `gmail` for the sign-in. For each
field of `gmail.email_received` that a step reads, it adds an optional input.

| Field | Value |
| --- | --- |
| `message_id` | Gmail message ID |
| `thread_id` | Gmail thread ID |
| `sender` | Lowercase address of the From header, without the display name, or null |
| `subject` | The whole Subject header, or null |
| `snippet` | Plain text after Druks decodes HTML entities once, or null |

A subject can be longer than an input of type `text` holds, so the editor
reads `subject` with an input of type `markdown`. In a Workflow file that you
write by hand, give `subject` the type `markdown` too.

Each new mail that the mailbox receives can start a run, in the Inbox or not.
A mail that a Gmail filter archives or moves under a label starts a run too,
such as a newsletter. A sent mail, a draft, and a mail in Spam or in Trash
start no run. A mail that you send to your own address is in the Inbox too, so
it starts a run. A label change alone, such as a move from Spam to Inbox,
starts no run.

To select the mail before a run starts, use the **YAML** tab. The `when` of
the event can filter by `sender`, `subject` or `thread_id`.

```yaml
runs:
  onEvent:
    gmail.email_received:
      when: "{{ event.sender == 'billing@example.com' }}"
```

### Start a run only for the mail of the Inbox

A workflow on `gmail.email_received` also starts on mail that a filter
archives. To get only the mail of the Inbox, replace the watcher of Gmail with
a copy that reads the label `INBOX`:

1. As an admin, open **Studio → Watchers** and select **Gmail new emails**.
2. Select **Open the file**, then **Copy**.
3. Add this line at the end of the file, and change nothing else:

   ```yaml
   with: {label: INBOX}
   ```

4. Save the copy. Without [the app server](/deployment#the-app-server), restart
   Druks.

The copy has the name and the event of the watcher of Gmail, so it replaces
that watcher and goes on from its saved position. To get the watcher of Gmail
back, delete the file of the copy in `<DRUKS_DATA_DIR>/manifests/` on the
server. Then restart Druks, or run
`druks apps install` with [the app server](/deployment#the-app-server). See
[A Watcher file](/manifest-files#a-watcher-file).

### Watch one label

The watcher of Gmail gives each new mail one time, when the mailbox receives
it. To start a run for each mail that gets a label, also a mail that arrived
before, put this Watcher file in `<DRUKS_DATA_DIR>/manifests/` on the server.
Then restart Druks, or run
`druks apps install` with [the app server](/deployment#the-app-server). It has a
name and an event of its own, so it runs next to the watcher of Gmail. `label`
is the name of a label or its ID.

```yaml
apiVersion: druks/v1
kind: Watcher
name: acme-billing-mail
watches: gmail
access: [gmail.read]
runs:
  onSchedule: "*/5 * * * *"
emits:
  name: acme.billing_mail
  label: A mail gets the label Billing in Gmail
  fields: [message_id, thread_id, sender, subject, snippet]
run: |
  async def poll(gmail, position, label):
      label_id = await gmail.get_label_id(label)
      position, changes = await gmail.list_changes(position, kind="labelAdded", label=label)
      # Gmail also lists each other label that such a mail gets, such as a star.
      ids = [change["message"]["id"] for change in changes if label_id in change["labelIds"]]
      # The event takes no body, so Gmail sends the headers alone.
      mails = [
          await gmail.get_message(message_id, has_body=False)
          for message_id in dict.fromkeys(ids)
      ]
      return position, [mail for mail in mails if mail]
with:
  label: Billing
```

`poll` gets the client of the sign-in, so one file serves each person. A mail
that is under Billing already and gets a star starts no run. The page Workflows
does not save a watcher with `run`, so an operator installs it on the server.
See [A watcher that calls a client](/manifest-files#a-watcher-that-calls-a-client).

### When the watcher delivers mail

Druks polls a live sign-in every five minutes while its owner allows at
least one workflow or app that takes the event. An active run prevents
another run on that sign-in. Each sign-in gets at most 288 scheduled
watcher runs in 24 hours.

All workflows on the sign-in share one position. With no saved position,
the first successful poll records the current point in Gmail history.
Mail that arrives between approval and that poll starts no run. Each later
poll reads the history of the mailbox after the saved position. It stops after
about 50 changes, and the next poll goes on from there. A poll reads each
record of Gmail's history whole, so it can give more than 50 mails.

If all workflows and apps stop taking the event, the next poll goes on from
the break while Gmail keeps the history, for about a week. When Gmail no
longer has the position, the poll still gives the mail that it read before
that answer, and the watcher goes on from now. The other mail of the break
starts no run.
If another workflow or app keeps the watcher active, a workflow that you
turned off misses the events that Druks publishes while it is off. When Google
ends a sign-in, the watcher stops until the mailbox owner signs in again.

When a poll fails, for example because Google refuses a request, it runs
again with the saved position, up to two more times. When the third try fails
too, the next poll tries again from the saved position. See
[A watcher that calls a client](/manifest-files#a-watcher-that-calls-a-client).

Druks saves the new position before it publishes events. If a subscriber
fails, the next poll skips those events. A manual retry can repeat them.
See [A Watcher file](/manifest-files#a-watcher-file).

### Read the body of a mail in a step

The event gives the snippet of a mail, not its body. A step reads the body with
`get_message` of the client, on the sign-in of the run:

```yaml
apiVersion: druks/v1
kind: Workflow
name: read-invoice-mail
runs:
  onEvent:
    gmail.email_received: {}
inputs:
  - {name: account, type: gmail}
  - {name: message_id, type: text, optional: true}
steps:
  - name: read
    needs: [message_id]
    call: gmail.get_message
    access: [gmail.read]
    with:
      message_id: "{{ workflow.message_id }}"
    outputs:
      - {name: body, type: markdown, optional: true}
```

A later step reads the body as `workflow.body`. `get_message` needs
`gmail.read`, so the step names it in `access`, and the workflow asks for it.
The step can take each key of the mail as an output with its name, as
[Gmail in a Python app](#gmail-in-a-python-app) lists them. `body` is the
plain text of the mail, or else the text that its HTML shows, or null. When a
person deleted the mail before the step, the run fails, and the failure names
the mail. See
[A step that calls a client](/manifest-files#a-step-that-calls-a-client).

### Send a mail and read a thread in a step

A step sends a mail with `send_message` of the client. The mail goes out from
the address of the sign-in:

```yaml
steps:
  - name: send
    once: true
    call: gmail.send_message
    actor: owner
    access: [gmail.compose]
    with:
      to: "{{ record.email }}"
      subject: "{{ record.subject }}"
      body: "{{ workflow.draft }}"
    outputs:
      - {name: thread, type: text, from: thread_id}
```

| Argument | Value |
| --- | --- |
| `to` | Address of the recipient. Separate two or more addresses with a comma |
| `subject` | Subject of the mail |
| `body` | Plain text of the mail. An empty line starts a paragraph |
| `cc` | Optional list of addresses that get a copy |
| `attachment` | Optional file that the mail carries, of 25 MB or less |
| `thread_id` | Optional Gmail thread ID. The mail is then a reply in that thread |
| `has_signature` | With `true`, the mail ends with the signature that Gmail adds to a new mail from the address |

Here `owner` is a `user` field of the record, and the mail goes out from the
Gmail sign-in of that person: see
[A step that acts as a user](/manifest-files#a-step-that-acts-as-a-user).
The call gives the `message_id` and the `thread_id` of the mail. It needs
`gmail.compose`. With `thread_id` or `has_signature: true`, it also reads the
mailbox, so the step names `gmail.read` in `access` too. A reply answers the
last mail of the thread. Give it the subject of the thread, because Gmail
keeps a mail in a thread only when the subjects match. The mail gets no
signature when Gmail adds none to a new mail from the address. Use
`once: true`, so that a stop of Druks does not send the mail twice.

A step reads a thread with `get_thread`. It needs `gmail.read`:

```yaml
steps:
  - name: read
    call: gmail.get_thread
    actor: owner
    access: [gmail.read]
    with:
      thread_id: "{{ record.thread }}"
    outputs:
      - {name: conversation, type: markdown, from: body}
      - {name: subject, type: text, optional: true}
      - {name: last_sender, type: text}
```

The call gives the `subject` of the first mail of the thread, the address of
the sender of the last mail in `last_sender`, and each mail in `body`, the
oldest first. For each mail, `body` has a heading with the sender, the
recipients and the time in UTC, and then the text, as `get_message` reads it.
A draft in the thread is no mail of it. `subject` is null when the first mail
has no subject.
When a person deleted the thread before the step, the run fails, and the
failure names the thread.

## Start a workflow when a file is added to Google Drive

Druks ships the watcher `google-drive-new-files`. A new `druks.toml` from
`druks setup` enables Google Drive. On an existing installation, add this
table if no app loads Google Drive, then restart Druks.

```toml
[services.google_drive]
enabled = true
```

An admin can select the event before anyone connects the Google Drive card or
signs in. To start runs, enable the
[Google Drive API](https://developers.google.com/workspace/drive/api/reference/rest/v3)
and [connect the OAuth client](#connect-a-google-cloud-oauth-client) on the
Google Drive card.

1. As an admin, open **Workflows → New workflow**. Give the workflow a name
   in **Setup**.
2. In **Start → How it starts**, select **When something happens in a service**.
3. Select **Google Drive**, then **A new file is added**.
4. Add a step. For example, ask an agent to sort a receipt by its name.
5. Save the workflow. Without [the app server](/deployment#the-app-server),
   restart Druks.
6. As the owner of the Drive, sign in to Google Drive under **Settings → Connections**. If your sign-in lacks `google_drive.read`, the
   scope `drive.readonly`, reconnect it.
7. Allow the workflow on that sign-in.

The editor adds the `account` input of type `google_drive` for the sign-in.
For each field of `google_drive.file_created` that a step reads, it adds an
optional input.

| Field | Value |
| --- | --- |
| `file_id` | Drive file ID |
| `name` | Name of the file |
| `mime_type` | MIME type of the file, such as `application/pdf` |
| `folder_id` | ID of the folder that holds the file, or null when the person cannot see that folder |
| `owner` | Email address of the owner of the file, or null |
| `url` | Link that opens the file in Google Drive |

A new file is a file that Drive created after the start of the watcher, by
Drive's `createdTime`. A file that the person uploads or makes is new, and so
is a file that someone else makes in a folder that they share with the person.
A file that Drive created before the start is not new, also when someone then
shares it with the person or moves it into the folder. An edit, a move or a
share starts no run. A folder, a file in the trash and a removed file start no
run.

A workflow that wants one kind of file reads `event.mime_type` in `when`.
Use the **YAML** tab:

```yaml
runs:
  onEvent:
    google_drive.file_created:
      when: "{{ event.mime_type == 'application/pdf' }}"
```

### Watch one folder

The watcher of Druks gives the new files of the whole Drive of each sign-in.
To keep the files of one folder, put this Watcher file in
`<DRUKS_DATA_DIR>/manifests/`. Then restart Druks, or run
`druks apps install` with [the app server](/deployment#the-app-server). It emits
the same event, so it replaces the watcher of Druks. `folder` is the name of a
folder or its ID.

```yaml
apiVersion: druks/v1
kind: Watcher
name: acme-drive-receipts
watches: google_drive
access: [google_drive.read]
runs:
  onSchedule: "*/5 * * * *"
emits:
  name: google_drive.file_created
  label: A new file is added to Google Drive
  fields: [file_id, name, mime_type, folder_id, owner, url]
call: google_drive.list_new_files
with:
  folder: Receipts
```

Each poll finds the folder in the Drive of its sign-in, so one file serves
each person. When a sign-in has no folder with that name or ID, the poll
gives no file, and it starts again from that time. When two folders have the
name, the poll fails: give the ID of the folder. See
[A watcher that calls a client](/manifest-files#a-watcher-that-calls-a-client).

### When the watcher delivers files

Druks polls a live sign-in every five minutes while its owner allows at
least one workflow or app that takes the event, as it does for
[Gmail](#when-the-watcher-delivers-mail).

All workflows on the sign-in share one position. With no saved position, the
first successful poll records the current point in the changes of Drive, and
the time of Google's answer as the start. Google gives that time to the
second, so a file that Drive created in that second is not new. Each later
poll reads up to 1,000 changes and gives up to 50 files. The next poll gives
the rest. A poll that reads each change up to now and gives each new file
moves the start on to the time of the last change. Druks gives each file once.

The watcher reads the changes in the Drive of the person: My Drive and the
files that others share with the person. It does not ask Drive for the files
of shared drives, so a file in a shared drive starts no run.

If all workflows and apps stop taking the event, the next poll goes on from
the break. Drive keeps its changes, so the poll gives the files that Drive
created during the break, 50 at a time. If Drive refuses the changes as gone,
with HTTP 410, the watcher goes on from now, as a first poll does. It misses
the files that Drive created in between, also when someone edits them later.
Any other refusal fails the poll after three tries, as
[A watcher that calls a client](/manifest-files#a-watcher-that-calls-a-client)
says, and the next poll tries again from the saved position. When Google ends
a sign-in, the watcher stops until the owner signs in again.

Druks saves the new position before it publishes events. If a subscriber
fails, the next poll skips those events. A manual retry can repeat them.
See [A Watcher file](/manifest-files#a-watcher-file).

### Read a Google Drive file in a step

`google_drive.get_file_metadata` and `google_drive.get_file_content` take the ID of a
file in `file_id`. Both calls need `google_drive.read` for a file that the person
can open. For a file that the OAuth client made, `google_drive.files` also
works. The calls use the sign-in in `web`. No box gets the token.

In this App file, `owner` is a `user` field and `asset` is a `file` field.
The step saves the file and its checksum only when the checksum changes.

```yaml
steps:
  - name: check
    actor: owner
    access: [google_drive.read]
    call: google_drive.get_file_metadata
    with:
      file_id: "{{ record.file_id }}"
    outputs:
      - {name: checksum, type: text, optional: true}
      - {name: is_trashed, type: boolean}
  - name: compare
    outputs:
      - name: changed
        type: boolean
        value: "{{ not workflow.is_trashed and workflow.checksum != record.drive_checksum }}"
  - name: fetch
    needs: [changed, checksum]
    actor: owner
    access: [google_drive.read]
    call: google_drive.get_file_content
    with:
      file_id: "{{ record.file_id }}"
    outputs:
      - {name: asset}
      - {name: drive_checksum, value: "{{ workflow.checksum }}"}
```

`get_file_metadata` gives `name`, `mime_type`, `size` in bytes, `checksum` (MD5),
`modified_at` and `is_trashed`. When Drive gives no size or checksum, that
value is null.

`get_file_content` gives one [file](/manifest-files#a-file-in-a-row) with its
name and content type. A native Google document has no content to download.
The call fails. [Export the document](https://developers.google.com/workspace/drive/api/guides/manage-downloads)
first.

## Start a workflow when an event is added to Google Calendar

Druks ships the watcher `google-calendar-new-events`. A new `druks.toml` from
`druks setup` enables Google Calendar. On an existing installation, add this
table if no app loads Google Calendar, then restart Druks.

```toml
[services.google_calendar]
enabled = true
```

An admin can select the event before anyone connects the Google Calendar card
or signs in. To start runs, enable the
[Google Calendar API](https://developers.google.com/workspace/calendar/api/v3/reference)
and [connect the OAuth client](#connect-a-google-cloud-oauth-client) on the
Google Calendar card.

1. As an admin, open **Workflows → New workflow**. Give the workflow a name
   in **Setup**.
2. In **Start → How it starts**, select **When something happens in a service**.
3. Select **Google Calendar**, then **A new event is added**.
4. Add a step. For example, ask an agent to prepare a brief for a meeting
   with a customer.
5. Save the workflow. Without [the app server](/deployment#the-app-server),
   restart Druks.
6. As the owner of the calendar, sign in to Google Calendar under **Settings → Connections**. If your sign-in lacks `google_calendar.read`, the
   scope `calendar.events.owned.readonly`, reconnect it.
7. Allow the workflow on that sign-in.

The editor adds the `account` input of type `google_calendar` for the sign-in.
For each field of `google_calendar.event_created` that a step reads, it adds an
optional input.

| Field | Value |
| --- | --- |
| `event_id` | Google's ID of the event |
| `title` | Title of the event, or null |
| `starts_at` | Start as RFC 3339 in the time zone of the calendar, such as `2027-04-01T09:00:00+02:00`. For an all-day event, the date of the first day, such as `2027-04-01` |
| `ends_at` | End as RFC 3339 in the time zone of the calendar. For an all-day event, the date of the day after the last day |
| `organizer` | Lowercase address of the organizer, or null |
| `attendees` | List of the lowercase addresses of the guests, without the rooms |
| `has_outside_guests` | `true` when the organizer or a guest has another mail domain than the address of the sign-in |

A new event is an event that the primary calendar did not hold at the last
poll. An event that the person makes is new, and so is an invitation, also to
an event that somebody made long before. An event that Gmail makes from a
mail, such as a flight, is new too. An edit, an answer to an invitation and a
deletion start no run. A recurring meeting starts one run, with the times of
its first day. A changed or cancelled day of it starts no run. An invitation
to only one day of a recurring meeting of somebody else is a new event. An
event that ended before today starts no run, so an event that the person adds
for a day in the past starts none. The watcher asks Google only for ordinary
events and for the events that Gmail makes, so a birthday, focus time, out of
office and a working location start no run.

A room is no guest, so it is not in `attendees` and does not make an outside
guest. Druks reads an address in the domain `calendar.google.com` or under it,
such as `c_8f2b@group.calendar.google.com`, as the address of a calendar and
not of a person. A shared calendar can organize an event under such an
address. Such an address does not make an outside guest. To start runs only
for meetings with outside guests, such as meetings with customers, use the
**YAML** tab:

```yaml
runs:
  onEvent:
    google_calendar.event_created:
      when: "{{ event.has_outside_guests }}"
```

### When the watcher delivers events

Druks polls a live sign-in every five minutes while its owner allows at
least one workflow or app that takes the event, as it does for
[Gmail](#when-the-watcher-delivers-mail). The watcher reads the primary
calendar of the sign-in. The other calendars of the person, and the calendars
that other people share with the person, start no run.

All workflows on the sign-in share one position. With no saved position, the
first poll reads each page of the calendar, keeps which events it holds, and
starts no run. Google gives the token of the next
[sync](https://developers.google.com/workspace/calendar/api/guides/sync) only
on the last page. A first poll that runs longer than 60 seconds fails, as
[A watcher that calls a client](/manifest-files#a-watcher-that-calls-a-client)
says, and the next poll starts again with no position.

Each later poll reads each change after the position, and gives up to 50 new
events. The next poll reads the same changes again, and gives the rest. Druks
gives each event once. The position keeps each recurring meeting of the
calendar, and each other event until the day that it ends is over, in UTC. An
event that had ended and that someone moves to today or later is new again.

If all workflows and apps stop taking the event, the next poll goes on from
the break, and gives the events that came to the calendar during the break,
50 at a time. If Google refuses the position as gone, with HTTP 410, the
watcher goes on from now, as a first poll does. It misses the events that came
in between. Any other refusal fails the poll after three tries, as
[A watcher that calls a client](/manifest-files#a-watcher-that-calls-a-client)
says, and the next poll tries again from the saved position. When Google ends
a sign-in, the watcher stops until the owner signs in again.

Druks saves the new position before it publishes events. If a subscriber
fails, the next poll skips those events. A manual retry can repeat them.
See [A Watcher file](/manifest-files#a-watcher-file).

## What each sign-in permits

| Service | Host | Name in `access` | Scope of Google | What it permits |
| --- | --- | --- | --- | --- |
| `gmail` | `gmail.googleapis.com` | `gmail.read` | `gmail.readonly` | Read the mail and the settings of the mailbox |
| `gmail` | `gmail.googleapis.com` | `gmail.compose` | `gmail.compose` | Make a draft and send mail |
| `gmail` | `gmail.googleapis.com` | `gmail.modify` | `gmail.modify` | Read, label, make a draft, and send mail. Not delete mail for good |
| `google_analytics` | `analyticsdata.googleapis.com` | `google_analytics.read` | `analytics.readonly` | See and download the Google Analytics data of each property that the person can open |
| `google_calendar` | `www.googleapis.com` | `google_calendar.events` | `calendar.events.owned` | Make and change events on the calendars that the person owns |
| `google_calendar` | `www.googleapis.com` | `google_calendar.read` | `calendar.events.owned.readonly` | See the events on the calendars that the person owns |
| `google_sheets` | `sheets.googleapis.com` | `google_sheets.read` | `spreadsheets.readonly` | Read each spreadsheet that the person can open |
| `google_sheets` | `sheets.googleapis.com` | `google_sheets.write` | `spreadsheets`, `drive` | Make spreadsheets, read and edit each spreadsheet that the person can open, and see, edit, and delete each file in their Drive |
| `google_docs` | `docs.googleapis.com` | `google_docs.read` | `documents.readonly` | Read each document that the person can open |
| `google_docs` | `docs.googleapis.com` | `google_docs.write` | `documents`, `drive` | Make documents, read and edit each document that the person can open, and see, edit, and delete each file in their Drive |
| `google_drive` | `www.googleapis.com` | `google_drive.read` | `drive.readonly` | See and download each file that the person can open |
| `google_drive` | `www.googleapis.com` | `google_drive.files` | `drive.file` | Upload files, and see, edit, and delete the files that the OAuth client made. Not the other files of the person |
| `google_search_console` | `searchconsole.googleapis.com` | `google_search_console.read` | `webmasters.readonly` | Read the Search Console data of each property that the person can open |
| `google_slides` | `slides.googleapis.com` | `google_slides.read` | `presentations.readonly` | Read each presentation that the person can open |
| `google_slides` | `slides.googleapis.com` | `google_slides.write` | `presentations` | Make presentations, and read and edit each presentation that the person can open |

A sign-in to `google_sheets` or `google_docs` reaches each spreadsheet or
document that the person can open, not only the files that Druks made. Druks
offers no file selection, so a step reads or edits a file by an ID that it
already has. Each write name also asks for `drive`, as other integrations of
Google Sheets and Google Docs do: copying, finding, and sharing a file go
through the
[Drive API](https://developers.google.com/workspace/drive/api/reference/rest/v3).

`google_drive.read` reads each file that the person can open, in My Drive and
in shared drives, and changes none. `google_drive.files` reaches only the files
that the OAuth client made, or that the person opened with it. Druks offers no
file picker, so these are the files that an app uploaded. A step that reads the
files of the person and uploads a file names both.

A sign-in to `google_slides` reaches each presentation that the person can
open, not only the presentations that Druks made. Druks offers no file
selection, so a step reads or edits a presentation by an ID that it already
has. `google_slides` asks for no Drive scope: find a presentation and export it
with [Google Drive](#google-drive-in-a-python-app).

## When Google refuses a request

When Google refuses a request, the client of each service raises
`GoogleError`, from `druks.services.google`. Its message names the request, and
Google's status and message. Its `status_code` holds the HTTP status of
Google's answer, such as 404.

A client also raises `GoogleError` when it refuses an input before it sends a
request, such as a `rowLimit` of 0 in
[Google Search Console](#google-search-console-in-a-python-app). That error has
no status, and its `status_code` is `None`.

## Gmail in a Python app

`Gmail.get_client(connection)`, from `druks.services.gmail`, gives the client
of a sign-in. It follows the mailbox of the sign-in, and sends mail from it,
with these calls of the
[Gmail API](https://developers.google.com/workspace/gmail/api/reference/rest):

- `list_changes(position, kind=..., label=None, limit=50)`, which returns
  `(position, changes)`: the changes of one
  [history type](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.history/list)
  after `position`, and the position after them. `kind` is `messageAdded`,
  `messageDeleted`, `labelAdded`, or `labelRemoved`. Each change is Gmail's
  JSON as it is, in the order of Gmail's history. With `label`, only the
  changes of mail under that label count.
- `list_new_messages(position, label=None)`, which returns
  `(position, mails)`: the mail that arrived after `position`,
  each as `get_message(message_id, has_body=False)` gives it, and the position
  after it. With `label`, only the mail under that label counts
- `get_message(message_id, *, has_body=True)`, one mail, or `None` when a
  person deleted it. It is a step call of the client: see
  [Read the body of a mail in a step](#read-the-body-of-a-mail-in-a-step)
- `get_thread(thread_id)` and `send_message(to, subject, body, ...)`, the
  other step calls of the client: see
  [Send a mail and read a thread in a step](#send-a-mail-and-read-a-thread-in-a-step)
- `get_label_id(label)`, Gmail's ID of the label that the mailbox shows under
  the name `label`, or `None` when the mailbox has no such label

A position is a history ID of Gmail, as a string. Keep the position that a
call returns, and give it to the next call. Without a position, a call returns
the position of now and nothing older. Gmail keeps its history for about a
week. When Gmail no longer has the position, a call goes on from now, with the
changes that it read before.

`list_changes` reads Gmail's history in pages. It stops at the first history
record after it holds `limit` changes, and returns the position of the last
record that it read. The next call returns the rest. A call reads each record
whole, so it can return more than `limit` changes. `list_new_messages` uses a
`limit` of 50.

A label is a name, such as `Receipts`, or an ID, such as `INBOX`. Each mailbox
gives a label that a person made an ID of its own, so a call looks up the ID in
the mailbox of the sign-in. In a mailbox with no such label, a call returns
the position of now and no change.

`list_new_messages` returns each mail once, in the order of Gmail's history,
and leaves out the mail that a person deleted since. Gmail can list a mail
again later, so a later call can return the same mail again.

With no `label`, `list_new_messages` returns each mail that the mailbox
received, in the Inbox or not. It leaves out a mail under `SENT`, `DRAFT`,
`SPAM` or `TRASH`, unless the mail is under `INBOX` too, as a mail that a
person sends to their own address is. It reads these labels from the mail as
it is at the time of the call. With `label`, it leaves out none of them:
`label="INBOX"` returns only the mail of the Inbox, and `label="SPAM"` returns
the mail in Spam.

`get_message` reads the headers, the snippet and the text of a mail, not its
attachments. With `has_body=False`, Gmail sends only the headers and the
snippet, and the dict has no `body`. It returns a dict with these keys:

| Key | Value |
| --- | --- |
| `message_id` | Gmail message ID |
| `thread_id` | Gmail thread ID |
| `sender` | Lowercase address of the From header, without the display name, or `None` |
| `recipients` | Lowercase addresses of the To and Cc headers, without the display names |
| `subject` | Subject header, or `None` |
| `snippet` | Plain text after Druks decodes HTML entities once, or `None` |
| `body` | The `text/plain` part of the mail, or else the text that its `text/html` part shows, or `None` |

The client sends each request once, and does not try it again. When Google
refuses a request, a call raises `GoogleError`. See
[When Google refuses a request](#when-google-refuses-a-request). An answer of
HTTP 404 is an error too, with three exceptions: Gmail no longer has the
history after the position, a person deleted the mail, or a person deleted the
thread that `get_thread` reads.

## Google Analytics in a Python app

`GoogleAnalytics.get_client(connection)`, from
`druks.services.google_analytics`, gives the client of a sign-in. It makes
three calls of the
[Google Analytics Data API](https://developers.google.com/analytics/devguides/reporting/data/v1/rest).
Each call names a property by its numeric ID, such as `"123456789"`. See
[Property ID](https://developers.google.com/analytics/devguides/reporting/data/v1/property-id).
Google refuses a property that the person who signed in cannot open. Each call
sends Google's JSON as it is, and returns Google's answer:

- `run_report(property_id, body)`, where `body` holds Google's request fields,
  such as `dateRanges`, `dimensions`, `metrics`, `dimensionFilter`,
  `orderBys`, `limit`, and `offset`. With `limit`, the client makes one
  request, and Google gives at most 250,000 rows. Without `limit`, the client
  reads pages of 250,000 rows from `offset` until it has all remaining rows
  or receives an empty page.
- `run_realtime_report(property_id, body)`, where `body` holds Google's
  request fields, such as `dimensions`, `metrics`, and `minuteRanges`. A
  realtime report takes no `offset`, so the client makes one request.
- `get_metadata(property_id)`, the dimensions and the metrics that a report of
  the property can name, its custom ones included. The property `"0"` gives
  the ones that every property has.

A report that the client reads in pages is Google's answer to the last page,
with the rows of each page. So with `"returnPropertyQuota": True` in `body`,
its `propertyQuota` is the quota of the property after the last request.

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

## Google Drive in a Python app

`GoogleDrive.get_client(connection)`, from `druks.services.google_drive`, gives
the client of a sign-in. It makes these calls of the
[Drive API](https://developers.google.com/workspace/drive/api/reference/rest/v3).
Each file call sends Google's JSON as it is, and returns Google's answer or the
content of a file. Each call that takes `supportsAllDrives` sends it, so the
calls reach files in shared drives too.

- `list_files(params)`, which returns the files of each page of the list.
  `params` holds Google's query parameters, such as `q`, `fields`, `corpora`,
  and `driveId`. When `fields` does not name `nextPageToken`, the client adds
  it.
- `get_file(file_id, params)`, the metadata of a file, where `params` holds
  Google's query parameters, such as `fields`
- `download_file(file_id)`, the content of a file that is not a Google Docs,
  Sheets, or Slides file
- `export_file(file_id, mime_type)`, the content of a Google Docs, Sheets, or
  Slides file in the format `mime_type`, such as `application/pdf`. Google
  exports at most 10 MB.
- `upload_file(metadata, content, mime_type)`, which makes the file that
  `metadata` describes, such as `{"name": "summary.csv", "parents": [folder_id]}`,
  in one request of at most 5 MB, and returns its metadata

An upload that runs again after an interruption makes a second file, so upload
in a step of its own.

The client follows the changes in the Drive of the sign-in with these calls:

- `list_changes(position, params=None, limit=50)`, which returns
  `(position, changes)`: the
  [changes](https://developers.google.com/workspace/drive/api/reference/rest/v3/changes/list)
  of the files that the person can see after `position`, oldest first, and the
  position after them. Each change is Google's JSON as it is. `params` holds
  Google's query parameters, such as `fields` or `includeItemsFromAllDrives`.
  When `fields` does not name `nextPageToken` and `newStartPageToken`, the
  client adds them.
- `list_new_files(position, folder=None)`, which returns `(position, files)`:
  the files that Drive created after the position, each with the fields of
  `google_drive.file_created`, and the position after them
- `get_folder_id(folder)`, Drive's ID of the folder that the person can see
  under the name or the ID `folder`, or `None` when the person has no such
  folder. When several folders have the name, it raises `GoogleError`.

A position of `list_changes` is a page token of Drive, as a string. Keep the
position that a call returns, and give it to the next call. Without a
position, a call returns the position of now and no change. `list_changes`
asks Drive for pages that hold at most the rest of `limit`, so it returns at
most `limit` changes. Its position then starts the next page of Drive. A call
that returns fewer than `limit` changes read each change up to now.

Drive's reference says that a page token does not expire, and it names no
status for a lost one. `list_changes` raises `GoogleError` when Drive refuses
a page, also with HTTP 410, Gone. To go on from now, call it with no position.
When Drive refuses the changes that `list_new_files` reads with HTTP 410, the
call goes on from now: it returns the position of now and no file, as a call
with no position does.

`list_new_files` returns each new file once, in the order of its last change.
A file is new when Drive created it after the `created_after` of the
position, by its `createdTime`. A folder, a file in the trash and a removed
file are not new. The call does not ask Drive for the files of shared drives.
A call reads at most 1,000 changes and returns at most 50 files. The next call
returns the rest.

The position of `list_new_files` is a JSON object. Keep it as it is. It holds
Drive's page token, `created_after`, and the files that the call returned
since that time. Without a position, `created_after` is the end of the second
of Google's answer, so a file of that second is not new. When a call reads
each change up to now, `created_after` goes on to the time of the last
change, and the call forgets the files that Drive created before that time.
Drive lists the changes oldest first, so the call saw each of those files. A
call that reads 1,000 changes asks Drive for one more, to tell whether it read
each change.

`folder` is the name of a folder, such as `Receipts`, or its ID. A call finds
the folder with `get_folder_id` among the folders of the person that are not
in the trash. When the person has no such folder, the call returns the
position of now and no file. When two folders have the name, the call raises
`GoogleError`: give the ID of the folder.

The client sends each request once, and does not try it again. When Google
refuses a request, a call raises `GoogleError`. See
[When Google refuses a request](#when-google-refuses-a-request).

## Google Search Console in a Python app

`GoogleSearchConsole.get_client(connection)`, from
`druks.services.google_search_console`, gives the client of a sign-in. It
makes these calls of the
[Search Console API](https://developers.google.com/webmaster-tools/v1/api_reference_index).
Google answers only for the properties that the person can open in Search
Console.

- `list_sites()`, the properties of the person. Each holds its `siteUrl` and
  the `permissionLevel` of the person. Google gives no data of a property
  whose `permissionLevel` is `siteUnverifiedUser`.
- `query_search_analytics(site_url, body)`, the rows of a
  [Search Analytics query](https://developers.google.com/webmaster-tools/v1/searchanalytics/query).
  `site_url` is the `siteUrl` of a property as `list_sites()` gives it: a
  URL-prefix property, such as `https://example.com/`, or a domain property,
  such as `sc-domain:example.com`. `body` holds Google's request fields, such
  as `startDate`, `endDate`, `dimensions`, `dimensionFilterGroups`,
  `rowLimit`, and `startRow`.

`rowLimit` must be positive. The client raises `GoogleError` before it sends
a request if the limit is zero or negative.

`query_search_analytics` returns at most `rowLimit` rows from
`startRow`, or at most 1,000 when `body` names no `rowLimit`. Google answers
one request with at most 25,000 rows. For a larger `rowLimit`, the client reads
the rows in pages with `startRow`, and stops at a page that holds fewer rows
than it asked for. A query that finds no row returns an empty list.

The rows are the top rows of the query, not a complete log of the searches.
Google says: "The API is bounded by internal limitations of Search Console
and does not guarantee to return all data rows but rather top ones."

Each call goes to `searchconsole.googleapis.com`. Google's reference pages
write `https://www.googleapis.com/webmasters/v3`, but a box sends the sign-in
only to `searchconsole.googleapis.com`. So a step of an App file calls that
host, such as `https://searchconsole.googleapis.com/webmasters/v3/sites`.

The client sends each request once. Google limits the queries of each
property, person, and project, and a query over a limit raises `GoogleError`.
See [Usage limits](https://developers.google.com/webmaster-tools/limits).

## Google Slides in a Python app

`GoogleSlides.get_client(connection)`, from `druks.services.google_slides`,
gives the client of a sign-in. It makes three calls of the
[Google Slides API](https://developers.google.com/workspace/slides/api/reference/rest).
Each call sends Google's JSON as it is, and returns Google's answer:

- `get_presentation(presentation_id)`
- `create_presentation(title)`, which makes a blank presentation
- `batch_update(presentation_id, body)`, where `body` holds Google's
  [requests](https://developers.google.com/workspace/slides/api/reference/rest/v1/presentations/request),
  such as `createSlide`, `insertText`, `createImage`, and `replaceAllText`,
  and, if you need it, `writeControl`

`presentations.create` takes no idempotency key. A step that runs again after
an interruption can make a second presentation, so make the presentation in a
step of its own.

Google applies the requests of a batch in order, and applies all of them or
none. A batch that runs again after an interruption applies its requests
again. So give each object that a request makes an `objectId` of your own,
such as the slide of a `createSlide`. Google refuses an `objectId` that the
presentation already holds, so a batch that runs again raises `GoogleError`
and changes nothing.

With `writeControl`, Google also refuses a batch whose `requiredRevisionId` is
no longer the revision of the presentation. Read that revision in an earlier
step. A step that reads the presentation and sends the batch reads the new
revision when it runs again, so Google applies the batch again.
