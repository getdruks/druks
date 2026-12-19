---
title: "Microsoft"
description: "Connect a Microsoft Entra app registration to Outlook Mail, Outlook Calendar, Microsoft Excel, Microsoft Teams, SharePoint, and OneDrive, and see what each sign-in permits."
---

Druks has six Microsoft services that people sign in to: `outlook_mail`,
`outlook_calendar`, `microsoft_excel`, `microsoft_teams`, `sharepoint`, and
`onedrive`. Each
is in an
installation when an enabled app uses it or `druks.toml` turns it on, such as
`[services.microsoft_excel]`. See
[Services of Druks](/configuration#services-of-druks).

A step of an App file names what a sign-in must grant. See
[The access of a step](/manifest-files#the-access-of-a-step).

## Connect a Microsoft Entra app registration

Each service has its own card. Register one app for each card in the Microsoft
Entra admin center. Entra puts the permissions of an app registration that
serves two cards into each token of both, so a token of Excel could send mail.

1. Under **App registrations**, add a registration for **Accounts in this
   organizational directory only**, one tenant.
2. Add the platform **Web** with the redirect URI
   `https://<dashboard-host>/api/oauth/callback`.
3. Under **Certificates & secrets**, add a client secret. Entra shows its value
   once. The secret expires on the date that you choose. Before that date, add
   a new secret and paste it on the card.
4. Under **API permissions**, add the delegated Microsoft Graph permissions of
   the card:
   - Outlook Mail: `User.Read`, `offline_access`, `Mail.Read`,
     `Mail.ReadWrite`, and `Mail.Send`.
   - Outlook Calendar: `User.Read`, `offline_access`, and `Calendars.Read`.
     Add `Calendars.ReadWrite` only when an app makes or changes events.
   - Microsoft Excel: `User.Read`, `offline_access`, and `Files.ReadWrite`.
     Add `Files.ReadWrite.All` only when an app opens workbooks in SharePoint
     or workbooks that other people share.
   - Microsoft Teams: `User.Read`, `offline_access`, `Team.ReadBasic.All`,
     `Channel.ReadBasic.All`, and `ChannelMessage.Send`. Add
     `ChannelMessage.Read.All` only when an app reads messages. It always needs
     admin consent, also in a tenant that lets people consent to apps.
     The Druks bot in Teams uses this app registration too. See
     [Set up the Microsoft Teams bot](#set-up-the-microsoft-teams-bot).
   - SharePoint: `User.Read`, `offline_access`, and `Sites.Read.All`. Add
     `Sites.ReadWrite.All` only when an app makes or changes list items.
     Neither needs admin consent in a tenant that lets people consent to apps.
   - OneDrive: `User.Read`, `offline_access`, and `Files.Read`. Add
     `Files.ReadWrite` only when an app uploads files. Neither needs admin
     consent.

   When your tenant does not let people consent to an app, an admin grants the
   consent for the tenant on the same page. Admin consent grants each
   permission of the app registration to each person of the tenant, also a
   permission that no app asks for. Each token then holds each of them.
5. Paste the **Directory (tenant) ID**, the **Application (client) ID**, and the
   secret on the card in **Settings → Connections → Services**.
   The card asks Entra for an app token with the three values. When Entra
   refuses them, the card says so and stores nothing. An expired secret is
   refused too.

The card takes the ID of one tenant. It refuses `common`, `organizations`,
`consumers`, and a domain name, because one installation serves one
organization. So a personal Microsoft account and an account of another tenant
cannot sign in. Druks reads the signed-in user from Graph's `/me`. The email
address and the name label the sign-in, and the object id of the user names it.
So a new sign-in of the same user updates that sign-in, also after a revoke.

Entra gives a new refresh token at each refresh, and Druks keeps it. When Entra
refuses a refresh with `invalid_grant` or `interaction_required`, Druks revokes
the sign-in. The person then signs in again in Settings.

## Set up the Microsoft Teams bot

The Druks bot in Microsoft Teams is the app registration of the
`microsoft_teams` card. The bot does not change what a sign-in permits: a
person's sign-in still asks only the delegated permissions of the card.

1. Connect the Microsoft Teams card. See
   [Connect a Microsoft Entra app registration](#connect-a-microsoft-entra-app-registration).
2. In the Azure portal, create an **Azure Bot**. For **Type of App**, choose
   **Single Tenant**. For **Creation type**, choose **Use existing app
   registration**, and enter the client ID and the tenant ID of the card.
   Druks does not support a multi-tenant bot.
3. Under **Settings → Configuration**, set the **Messaging endpoint** to
   `https://<webhook-host>/_external/msteams/messages/`.
4. Under **Channels**, open **Microsoft Teams**, and click **Apply**.
5. On the connected card in **Settings → Connections → Services**, click
   **Download Teams app**. Only an admin sees the button. The zip holds the
   manifest of the bot and its two icons.
6. Upload the zip in the Teams admin center, under **Teams apps → Manage
   apps**. Or upload it in Teams, under **Apps → Manage your apps → Upload an
   app**.

The app asks for the permission `ChannelMessage.Read.Group`. It lets the bot
read the messages of the channels of a team. A team owner accepts it when the
owner adds the bot to the team. An admin policy of the tenant can block it. A
private channel and a shared channel need the bot added to that channel too.

The app lets a person send files to the bot in a personal chat. From 1 March
2027, Microsoft refuses the download of a file to a bot that signs in with a
client secret. Druks does not support a certificate yet, so the bot gets no
files from that day. See
[Send and receive files](https://learn.microsoft.com/en-us/microsoftteams/platform/bots/how-to/bots-filesv4).

A person who never installed the app cannot get a message from the bot. To
install it for each person, a Teams admin adds it to a setup policy, under
**Teams apps → Setup policies**.

People then write to the bot in a personal chat: see
[Microsoft Teams](/chat#microsoft-teams) in the Chat guide.

## Start a workflow when an email arrives

Druks ships the watcher `outlook-mail-new-emails`. A new `druks.toml` from
`druks setup` enables Outlook Mail. On an existing installation, add this table
if no app loads Outlook Mail, then restart Druks.

```toml
[services.outlook_mail]
enabled = true
```

An admin can select the event before anyone connects the Outlook Mail card or
signs in. To start runs,
[connect the app registration](#connect-a-microsoft-entra-app-registration) on
the Outlook Mail card.

1. As an admin, open **Workflows → New workflow**. Give the workflow a name in
   **Setup**.
2. In **Start → How it starts**, select **When something happens in a service**.
3. Select **Outlook Mail**, then **A new email arrives**.
4. Add a step. For example, ask an agent to sort a request from the subject and
   snippet.
5. Save the workflow and restart Druks.
6. As the mailbox owner, sign in to Outlook Mail under **Settings → Connections
   → Services**. If your sign-in lacks `Mail.Read`, reconnect it.
7. Allow the workflow on that sign-in.

The editor adds the `account` input of type `outlook_mail` for the sign-in. For
each field of `outlook_mail.email_received` that a step reads, it adds an
optional input.

| Field | Value |
| --- | --- |
| `message_id` | Graph message ID |
| `conversation_id` | Graph conversation ID |
| `sender` | Lowercase address from the From field, without the display name, or null |
| `subject` | Subject, or null |
| `snippet` | `bodyPreview` of Graph, the start of the body as text, or null |

An address without `@`, such as the directory path that Exchange gives some
senders, counts as no address. Druks does not read the body or the attachments
of a mail.

Any new message in the Inbox can start a run, including a newsletter. A read
flag and a deletion start no run. Mail that a person moves into the Inbox
starts a run only when Graph received it at most a few polls before. To select
one exact sender before a run starts, use the **YAML** tab.

```yaml
runs:
  onEvent:
    outlook_mail.email_received:
      sender: billing@example.com
```

The watcher reads the Inbox. To watch another folder, replace the watcher with
a local Watcher file, as [A Watcher file](/manifest-files#a-watcher-file) says,
and give the folder in `with`:

```yaml
call: outlook_mail.list_new_messages
with:
  folder: Archive
```

Give the file a new `name` and the same `emits.name`. Druks keeps a position for
each name of a watcher, and a saved position reads the folder that it started
in.

### When the watcher delivers mail

Druks polls a live sign-in every five minutes while its owner allows at least
one workflow or app that takes the event. All workflows on the sign-in share
one position. With no saved position, the first successful poll records the
current point of the folder. Mail that arrives between approval and that poll
starts no run.

Each later poll reads the
[message delta](https://learn.microsoft.com/en-us/graph/api/message-delta) of
the folder until it holds about 50 mails, or for 40 seconds. The next poll
reads the rest. The delta also lists read flags and deletions, and it can list
a mail again. A poll gives a mail only when Graph received it at most a few
polls before and no poll gave it before. So each new mail gives one event, and
Druks delivers it as [A Watcher file](/manifest-files#a-watcher-file) says.

Graph can list a mail in the delta some time after it received the mail, and
its docs give no limit to that
[delay](https://learn.microsoft.com/en-us/graph/delta-query-overview#processing-delays).
A mail that the delta lists about ten minutes or more after Graph received it
can start no run.

When Graph no longer has the saved position, it answers HTTP 410 or the error
code `syncStateNotFound`. The watcher then continues from now, and mail that it
did not read before starts no run. Another refusal of Graph, such as
HTTP 401, 403, or 429, or a folder that Graph does not find, fails the poll and
keeps the saved position, so a later poll reads the same mail. See
[A watcher that calls a client](/manifest-files#a-watcher-that-calls-a-client).

## What each sign-in permits

| Service | Host | Name in `access` | Graph permission | What it permits |
| --- | --- | --- | --- | --- |
| `outlook_mail` | `graph.microsoft.com` | `outlook_mail.read` | `Mail.Read` | Read the mail of the mailbox |
| `outlook_mail` | `graph.microsoft.com` | `outlook_mail.write` | `Mail.ReadWrite` | Read, make, change, and delete mail and drafts. Not send |
| `outlook_mail` | `graph.microsoft.com` | `outlook_mail.send` | `Mail.Send` | Send mail as the person |
| `outlook_calendar` | `graph.microsoft.com` | `outlook_calendar.read` | `Calendars.Read` | Read the calendars and the events of the person, and the free and busy times of the people and the rooms of the tenant |
| `outlook_calendar` | `graph.microsoft.com` | `outlook_calendar.write` | `Calendars.ReadWrite` | Read, make, change, and delete the events of the person, and send invitations and updates to their attendees |
| `microsoft_excel` | `graph.microsoft.com` | `microsoft_excel.write` | `Files.ReadWrite` | Read, make, change, and delete each file in the OneDrive of the person, not only workbooks |
| `microsoft_excel` | `graph.microsoft.com` | `microsoft_excel.write_all` | `Files.ReadWrite.All` | Read, make, change, and delete each file that the person can open, in OneDrive and SharePoint, not only workbooks |
| `microsoft_teams` | `graph.microsoft.com` | `microsoft_teams.read` | `Team.ReadBasic.All`, `Channel.ReadBasic.All`, `ChannelMessage.Read.All` | List the teams and the channels of the person, and read the messages of each channel that the person can open |
| `microsoft_teams` | `graph.microsoft.com` | `microsoft_teams.send` | `Team.ReadBasic.All`, `Channel.ReadBasic.All`, `ChannelMessage.Send` | List the teams and the channels of the person, and post messages and replies as the person |
| `sharepoint` | `graph.microsoft.com` | `sharepoint.read` | `Sites.Read.All` | Read each site, list, list item, and file that the person can open, in SharePoint and OneDrive |
| `sharepoint` | `graph.microsoft.com` | `sharepoint.write` | `Sites.ReadWrite.All` | Read, make, change, and delete each list item and file that the person can open, in SharePoint and OneDrive |
| `onedrive` | `graph.microsoft.com` | `onedrive.read` | `Files.Read` | Read each file and folder in the OneDrive of the person |
| `onedrive` | `graph.microsoft.com` | `onedrive.write` | `Files.ReadWrite` | Read, upload, change, and delete each file and folder in the OneDrive of the person |

Entra gives no token with fewer permissions than the sign-in holds. Each token
of a sign-in holds each Mail, Calendars, Files, Teams, or Sites permission that
the person consented to, whatever a step names. The names choose what the
consent asks for and which sign-ins a step accepts. So a step that names
`outlook_mail.read` gets a token that sends mail when the sign-in consented to
`Mail.Send`. A step that names `microsoft_excel.write` gets a token that
reaches SharePoint when the sign-in consented to `Files.ReadWrite.All`. A step
that names `microsoft_teams.send` gets a token that reads messages when the
sign-in consented to `ChannelMessage.Read.All`. A step that names
`sharepoint.read` gets a token that changes list items when the sign-in
consented to `Sites.ReadWrite.All`. A step that names `onedrive.read` gets a
token that writes files when the sign-in consented to `Files.ReadWrite`.

Graph's workbook calls need `Files.ReadWrite`, also to read a range, so
Microsoft Excel has no read-only name. Each Files permission reaches files of
every kind, not only the workbooks that a step opens.

Both Teams names list teams and channels, so an app that only posts asks for no
permission that needs admin consent. A token with `ChannelMessage.Read.All`
reads the messages of each channel that the person can open, not only of the
channel that an app picked. These are the standard channels of the teams of
the person, and the private and shared channels that the person is a member
of. Graph also lets a Teams administrator list the channels of a team that the
administrator is not a member of.

A token with a Sites permission reaches each site that the person can open,
and each file that the person can open in OneDrive. The site and the list that
an app names do not limit it.

Each OneDrive name reaches the whole OneDrive of the person, not only a folder
that an app uses. Neither reaches a file that another person shares with the
person, or a file of a SharePoint site. Those need `Files.Read.All` or
`Files.ReadWrite.All`. OneDrive asks for neither, because each of its calls
stays in the OneDrive of the person.

## When the bot does not answer in Teams

- **The message does not reach Druks.** The messaging endpoint of the Azure Bot
  must be `https://<webhook-host>/_external/msteams/messages/`, and Teams must
  reach that address from the internet.
- **Druks refuses the message.** Druks answers 401 when Microsoft did not sign
  the request for the app registration of the card:

  > Microsoft did not sign this request for the app registration of the
  > Microsoft Teams card. Make sure that the Azure Bot uses the client ID of
  > the card.

  The Azure Bot shows the refused requests in the health status of its
  Microsoft Teams channel. Create the Azure Bot on the app registration of the
  card, as step 2 of
  [Set up the Microsoft Teams bot](#set-up-the-microsoft-teams-bot) says.
- **The client secret expired.** Druks cannot post, and its log says:

  > Microsoft Entra gave the bot no token: invalid_client. Add a new client
  > secret to the app registration, and paste it on the Microsoft Teams card.

- **The bot sent a link and no answer.** Your Microsoft account is not
  connected to Druks: see
  [Link your account](/chat#link-your-microsoft-account).
- **The message does not tag the bot.** The bot answers a message with text or
  a file in a personal chat, and a message in a team channel that tags it.
- **The bot could not download a file.** The bot says:

  > I could not download *name* from Teams. Send it again. If it fails again,
  > ask your Druks admin.

  The address of a file works for a short time. Send the file again. When the
  log of Druks says that Teams answered the download with HTTP 401, see the
  end date of files in
  [Set up the Microsoft Teams bot](#set-up-the-microsoft-teams-bot).
- **The agent cannot read the thread.** Graph refuses to read the channel when
  the team owner did not accept the read permission of the bot, or when a
  private or a shared channel does not have the bot. Add the bot to the team
  again and accept the permission, or add it to that channel.

## When Graph refuses a request

When Graph refuses a request, the client of each service raises
`MicrosoftError`, from `druks.services.microsoft`. Its message names the
request, and Graph's status, error code, and message. Its `status_code` holds
the HTTP status of Graph's answer, such as 410, and its `code` holds Graph's
error code, such as `ErrorItemNotFound`. When the error holds a more specific
code in `innerError`, `code` holds that code. `code` is empty when the answer
holds no error code.

A client also raises `MicrosoftError` when it refuses a next link that leads
elsewhere than Graph, before it sends a request. That error has no status, and
its `status_code` is `None`.

## Outlook Mail in a Python app

`OutlookMail.get_client(connection)`, from `druks.services.outlook_mail`, gives
the client of a sign-in. It makes these calls of the
[Graph mail API](https://learn.microsoft.com/en-us/graph/api/resources/mail-api-overview).
Each call but `list_new_messages` sends Graph's JSON as it is, and returns
Graph's answer:

- `list_messages(folder, params)`, where `folder` is the id of a folder or a
  name that Graph knows, such as `inbox`, and `params` holds Graph's query
  parameters, such as `{"$top": 25}`
- `list_message_changes(folder, params)`, the first page of the
  [message delta](https://learn.microsoft.com/en-us/graph/api/message-delta) of
  `folder`, where `params` holds Graph's query parameters, such as
  `{"changeType": "created"}`
- `get_next_page(next_link)`, which reads the page that the `@odata.nextLink`
  of a page names, or the `@odata.deltaLink` of the last page of a delta. It
  refuses a link that leads elsewhere than `https://graph.microsoft.com`, and
  sends no request with it.
- `list_new_messages(position, folder="Inbox")`, which returns
  `(position, mails)`: the mail that arrived in `folder` after `position`, and
  the position after it. Each mail holds the fields of
  `outlook_mail.email_received`. Keep the position that a call returns, and
  give it to the next call. Without a position, the call returns the position
  of now and no mail. See
  [When the watcher delivers mail](#when-the-watcher-delivers-mail).
- `get_message(message_id)`
- `create_reply(message_id, body)`, which makes a draft that answers the
  sender. It sends nothing.
- `send_draft(draft_id)`, the only call that sends mail

[Send](https://learn.microsoft.com/en-us/graph/api/message-send) takes no
idempotency key, and a step that runs again after an interruption sends the
request again. So make the draft in one step, and send it in a step of its own
with no `retries`. When a send gets no answer, the mail can have gone out:
check Sent Items before you send again.

## Outlook Calendar in a Python app

`OutlookCalendar.get_client(connection)`, from `druks.services.outlook_calendar`,
gives the client of a sign-in. It makes these calls of the
[Graph calendar API](https://learn.microsoft.com/en-us/graph/api/resources/calendar-overview)
on the calendars of the signed-in person. A call names a calendar and an event
by their ids. Each call but `list_new_events` sends Graph's JSON as it is, and
returns Graph's answer:

- `list_calendars()`. The calendar where Outlook makes new events has
  `isDefaultCalendar` set to `true`.
- `list_events(calendar_id, start, end, params)`, which reads one page of the
  [calendar view](https://learn.microsoft.com/en-us/graph/api/calendar-list-calendarview):
  each event from `start` to `end`, and each occurrence of a recurring event as
  an event of its own. `start` and `end` are ISO 8601 times, such as
  `2027-03-29T09:00:00+02:00`. Graph reads a time with no offset as UTC.
  `params` holds Graph's query parameters, such as `{"$top": 100}`.
- `get_next_page(next_link)`, which reads the next page, as for
  [Outlook Mail](#outlook-mail-in-a-python-app), or the `@odata.deltaLink` of
  the last page of a delta
- `get_schedule(body)`, which reads the free and busy times of the people, the
  distribution lists, and the rooms that `body` names in `schedules`
- `create_event(calendar_id, body, transaction_id=...)`
- `update_event(event_id, body)`, where `body` holds only the properties to
  change
- `get_event(event_id, params)`, where `params` holds Graph's query parameters,
  such as `{"$select": "subject,start,end"}`
- `list_event_changes()`, which reads the first page of a sync of the events of
  the default calendar, through the
  [event delta](https://learn.microsoft.com/en-us/graph/api/event-delta?view=graph-rest-beta)
  of Graph's beta
- `list_new_events(position)`, the call of the
  [watcher](#start-a-workflow-when-an-event-is-added-to-outlook-calendar). It
  returns the next position and the new events, with the fields of the watcher.

The client sends no time zone preference, so Graph gives each time of
`list_events`, `get_schedule`, and `get_event` in UTC.

[Create event](https://learn.microsoft.com/en-us/graph/api/calendar-post-events)
sends an invitation to each attendee of the event. `create_event` puts
`transaction_id` in the `transactionId` of the event, and Graph uses it to
avoid a second event when the same create comes again. So give the same
`transaction_id` each time that a step makes the same event, such as one made
from the id of the record that the event is for. An update sets the same values
each time that it runs, so a step that runs it again leaves the same event.

## Start a workflow when an event is added to Outlook Calendar

Druks ships the watcher `outlook-calendar-new-events`. A new `druks.toml` from
`druks setup` enables Outlook Calendar. On an existing installation, add this
table if no app loads Outlook Calendar, then restart Druks.

```toml
[services.outlook_calendar]
enabled = true
```

An admin can select the event before anyone connects the Outlook Calendar card
or signs in. To start runs,
[connect the app registration](#connect-a-microsoft-entra-app-registration) on
the Outlook Calendar card.

1. As an admin, open **Workflows → New workflow**. Give the workflow a name in
   **Setup**.
2. In **Start → How it starts**, select **When something happens in a service**.
3. Select **Outlook Calendar**, then **A new event is added**.
4. Add a step. For example, ask an agent to prepare a brief for a meeting with
   outside guests.
5. Save the workflow and restart Druks.
6. As the owner of the calendar, sign in to Outlook Calendar under **Settings →
   Connections → Services**.
7. Allow the workflow on that sign-in.

The editor adds the `account` input of type `outlook_calendar` for the sign-in.
For each field of `outlook_calendar.event_created` that a step reads, it adds an
optional input.

| Field | Value |
| --- | --- |
| `event_id` | Graph's ID of the event |
| `title` | Subject of the event, or null |
| `starts_at` | Start in UTC as ISO 8601, such as `2027-04-01T09:00:00+00:00`. For an all-day event, the date of the first day, such as `2027-04-01` |
| `ends_at` | End in UTC as ISO 8601. For an all-day event, the date of the day after the last day |
| `organizer` | Lowercase address of the organizer, or null |
| `attendees` | List of the lowercase addresses of the attendees, rooms included |
| `has_outside_guests` | `true` when the organizer or an attendee has another mail domain than the address of the sign-in |

Druks leaves out an address that has no domain, such as an address in the form
of Exchange. Such an address does not make an outside guest. To start runs only
for meetings with outside guests, use the **YAML** tab:

```yaml
runs:
  onEvent:
    outlook_calendar.event_created:
      has_outside_guests: true
```

The editor gives each input that it adds the type `markdown`. Such an input
does not take the list of `attendees`, or the `true` or `false` of
`has_outside_guests`, and Druks then starts no run. To read one of these fields
in a step, change the type of its input in the **YAML** tab: `type: text` with
`many: true` for `attendees`, and `type: boolean` for `has_outside_guests`.

### When the watcher publishes an event

The watcher polls the default calendar of each sign-in every five minutes, as
[A Watcher file](/manifest-files#a-watcher-file) says. It calls
`list_new_events` of the [client](#outlook-calendar-in-a-python-app), which
reads Graph with `list_event_changes`, `get_next_page`, and `get_event`.

- With no saved position, the first poll syncs the calendar as it is now, and
  publishes no event. A large calendar can take more than one poll. An event
  that a person adds during this first sync does not always start a run.
- Each later poll publishes one event for each new event of the calendar, such
  as a meeting that the person makes or an invitation that arrives. An event
  that a person changes before the poll still publishes one event. A change, a
  deletion, and a cancelled event publish nothing. A recurring meeting
  publishes one event for its series, not one for each occurrence.
- Graph can list an event in the delta some time after it was added, and its
  docs give no limit to that
  [delay](https://learn.microsoft.com/en-us/graph/delta-query-overview#processing-delays).
  The watcher allows five minutes for it, so an event that the delta lists
  about five minutes or more after it was added can start no run.
- A poll publishes at most 50 events, and it starts no request after 40
  seconds. The next poll goes on from where it stopped.
- The other calendars of the person, and the calendars that other people
  share, publish nothing.
- When Graph no longer has the position, it answers HTTP 410 or the error code
  `syncStateNotFound`. The watcher then syncs the calendar again from now, as at
  the first poll, so it can miss an event that a person added after the last
  poll. When Graph refuses a request for another reason, the call raises
  `MicrosoftError`. The next call goes on from the old position, as
  [A watcher that calls a client](/manifest-files#a-watcher-that-calls-a-client)
  says.

The watcher reads the
[event delta of Graph's beta](https://learn.microsoft.com/en-us/graph/api/event-delta?view=graph-rest-beta),
a preview. Microsoft can change an API of the beta, and does not support its use
in production apps. The delta of Graph v1.0 reads only the events between two
dates, and it gives each occurrence of a recurring meeting as an event of its
own.

## Microsoft Excel in a Python app

`MicrosoftExcel.get_client(connection)`, from `druks.services.microsoft_excel`,
gives the client of a sign-in. Each call names a workbook in OneDrive for
Business or in SharePoint by the id of its drive and the id of its item. Druks
offers no file selection, so a step gives the ids that it already has. Graph
opens `.xlsx` workbooks, not `.xls`.

The client makes these calls of the
[Graph Excel API](https://learn.microsoft.com/en-us/graph/api/resources/excel).
Each call is one request with no workbook session, so Graph saves each change
at once. It sends Graph's JSON as it is, and returns Graph's answer. So a
formula stays a string, such as `=2*60`, and a date is the serial number that
Excel keeps, such as `46367` for 11 December 2026.

- `list_worksheets(drive_id, item_id)`
- `list_tables(drive_id, item_id)`
- `get_range(drive_id, item_id, worksheet, address)`, where `worksheet` is the
  name or the id of a worksheet, and `address` is a range, such as `A1:C2`
- `update_range(drive_id, item_id, worksheet, address, body)`
- `add_table_rows(drive_id, item_id, table, body)`, where `table` is the name
  or the id of a table, and `body` holds the rows in `values`

[Add rows](https://learn.microsoft.com/en-us/graph/api/table-post-rows) takes
no idempotency key, and a step that runs again after an interruption adds the
rows again. So add rows in a step of its own with no `retries`. When the step
gets no answer, the rows can be in the table: read the table before you add
them again. An update writes the same cells each time, so a step that updates
a range can run again.

## Microsoft Teams in a Python app

`MicrosoftTeams.get_client(connection)`, from `druks.services.microsoft_teams`,
gives the client of a sign-in. It makes these calls of the
[Graph Teams API](https://learn.microsoft.com/en-us/graph/api/resources/teams-api-overview)
as the signed-in person. A call names a team and a channel by their ids, which
the first two calls give. Each call sends Graph's JSON as it is, and returns
Graph's answer:

- `list_joined_teams()`
- `list_channels(team_id)`
- `list_messages(team_id, channel_id, params)`, where `params` holds Graph's
  query parameters, such as `{"$top": 50, "$expand": "replies"}`
- `get_next_page(next_link)`, which reads the page that the `@odata.nextLink`
  of a page names, or the `replies@odata.nextLink` of a message. It refuses a
  link that leads elsewhere than `https://graph.microsoft.com`, and sends no
  request with it.
- `send_message(team_id, channel_id, body)`, where `body` is a chatMessage,
  such as `{"body": {"content": "Shipped."}}`
- `send_reply(team_id, channel_id, message_id, body)`

Graph posts a message and a reply as the signed-in person, not as a bot. A
[post](https://learn.microsoft.com/en-us/graph/api/channel-post-messages)
takes no idempotency key, and a step that runs again after an interruption
posts the message again. So post in a step of its own with no `retries`. When a
post gets no answer, the message can be in the channel: read the channel before
you post again.

Teams limits the size of a message, and Graph limits the rate of requests to
Teams. See
[Limits and specifications for Microsoft Teams](https://learn.microsoft.com/en-us/microsoftteams/limits-specifications-teams)
and the
[Teams limits of Graph](https://learn.microsoft.com/en-us/graph/throttling-limits#microsoft-teams-service-limits).

## SharePoint in a Python app

`Sharepoint.get_client(connection)`, from `druks.services.sharepoint`, gives
the client of a sign-in. It makes these calls of the
[Graph SharePoint API](https://learn.microsoft.com/en-us/graph/api/resources/sharepoint)
on the lists of a site, as the signed-in person. A call names a site and a list
by their ids, which the first two calls give. Each call sends Graph's JSON as it
is, and returns Graph's answer:

- `get_site(hostname, path)`, which reads the site at a path that you know.
  For `https://contoso.sharepoint.com/sites/marketing`, call
  `get_site("contoso.sharepoint.com", "/sites/marketing")`. The `id` of the
  site names it in each other call.
- `list_lists(site_id)`
- `list_items(site_id, list_id, params)`, which reads one page of the items of
  a list, each with its `fields`. `params` holds Graph's query parameters, such
  as `{"$top": 50}`, or `{"$expand": "fields(select=Title,Status)"}` for some
  fields only.
- `get_next_page(next_link)`, which reads the page that the `@odata.nextLink`
  of a page names. It refuses a link that leads elsewhere than
  `https://graph.microsoft.com`, and sends no request with it.
- `get_item(site_id, list_id, item_id)`, which reads an item with its `fields`
  and its `eTag`
- `create_item(site_id, list_id, body)`, where `body` is a listItem, such as
  `{"fields": {"Title": "Order 1042"}}`
- `update_item(site_id, list_id, item_id, body, etag)`, where `body` holds the
  fields to change, such as `{"Status": "Shipped"}`, and `etag` is the `eTag`
  of the item that the step read

A field goes by the internal name of its column, as `get_item` gives it. The
internal name can differ from the name that SharePoint shows.

`update_item` sends `etag` in `If-Match`. When someone changed the item after
the step read it, Graph refuses the
[update](https://learn.microsoft.com/en-us/graph/api/listitem-update) with
HTTP 412, and the client raises `MicrosoftError`. A step that runs again after
its update went through also gets HTTP 412, because that update changed the
`eTag`. So on HTTP 412, read the item again before you update it again.

[Create](https://learn.microsoft.com/en-us/graph/api/listitem-create) takes no
idempotency key, and a step that runs again after an interruption makes the
item again. So make an item in a step of its own with no `retries`. When the
step gets no answer, the item can be in the list: read the list before you
make it again.

## OneDrive in a Python app

`Onedrive.get_client(connection)`, from `druks.services.onedrive`, gives the
client of a sign-in. Each call names a file or a folder by its path in the
OneDrive of the person, such as `/Reports/Q3 sales.csv`. The path `""` is the
top folder. The client encodes each name of the path, such as a name with a
space or a `#`.

The client makes these calls of the
[Graph OneDrive API](https://learn.microsoft.com/en-us/graph/api/resources/onedrive).
Each call sends Graph's JSON as it is, and returns Graph's answer:

- `list_children(path, params)`, one page of the files and folders in the
  folder at `path`, where `params` holds Graph's query parameters, such as
  `{"$top": 50}`
- `get_next_page(next_link)`, which reads the page that the `@odata.nextLink`
  of a page names. It refuses a link that leads elsewhere than
  `https://graph.microsoft.com`, and sends no request with it.
- `get_item(path)`
- `download(path)`, which returns the content of the file. Graph answers with
  a redirect to a preauthenticated URL on another host. The client follows it,
  and sends the token of the sign-in to Graph only.
- `upload(path, content, conflict_behavior="replace")`, which writes the file
  in one request and returns its metadata. When a file is at `path`,
  `"replace"` writes over it, `"fail"` refuses the upload, and `"rename"`
  writes the file with a new name.

[Upload](https://learn.microsoft.com/en-us/graph/api/driveitem-put-content)
takes a file of at most 250 MB. A step that runs again after an interruption
uploads again. With `"replace"`, the file then holds the same bytes, so a step
that uploads can run again. With `"fail"`, Graph refuses the upload that runs
again, and with `"rename"`, Graph writes a second file. So upload with either
of them in a step of its own with no `retries`. When the upload gets no
answer, the file can be in OneDrive: read it with `get_item` before you upload
again.
