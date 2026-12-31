---
title: "Microsoft"
---

## Connect a Microsoft Entra app registration

**Register one app per service card.** Entra can give every token all the permissions of a shared registration. An Excel token could then send mail.

1. In the Entra admin center, open **App registrations**. Select **Accounts in this organizational directory only**.
2. Add **Web** with redirect URI `https://<dashboard-host>/api/oauth/callback`.
3. In **Certificates & secrets**, create a client secret. Copy the value now and replace it before expiry.
4. In **API permissions**, add delegated Microsoft Graph permissions. Include `User.Read`, `offline_access` and the permissions for the actions you need below. Channel message reads require admin consent. Check your tenant’s consent policy for other actions.
5. Under **Settings → Connections**, paste the directory ID, application ID and secret on the card. Use a single tenant ID. Druks checks the credentials before saving.

Each user opens the relevant service card and signs in with an account in that tenant. To receive messages in Teams, [install the bot](/services/teams-bot). Druks uses the Graph user ID to match repeat sign-ins. If Entra rejects a refresh with `invalid_grant` or `interaction_required`, sign in again.

## Access

The `access` name selects eligible sign-ins. **The token keeps all permissions granted to that sign-in.** For example, a read step can send mail if the user also granted `Mail.Send`.

| `access` | Graph permission | Permission |
| --- | --- | --- |
| `outlook_mail.read` | `Mail.Read` | Read mail |
| `outlook_mail.write` | `Mail.ReadWrite` | Read, create, edit and delete messages and drafts |
| `outlook_mail.send` | `Mail.Send` | Send as the user |
| `outlook_calendar.read` | `Calendars.Read` | Read calendars, events and tenant availability |
| `outlook_calendar.write` | `Calendars.ReadWrite` | Manage events and send invitations |
| `microsoft_excel.write` | `Files.ReadWrite` | Manage all files in the user’s OneDrive |
| `microsoft_excel.write_all` | `Files.ReadWrite.All` | Manage all accessible OneDrive and SharePoint files |
| `microsoft_teams.read` | `Team.ReadBasic.All`, `Channel.ReadBasic.All`, `ChannelMessage.Read.All` | List teams and channels and read accessible channel messages |
| `microsoft_teams.send` | `Team.ReadBasic.All`, `Channel.ReadBasic.All`, `ChannelMessage.Send` | List teams and channels and post as the user |
| `sharepoint.read` | `Sites.Read.All` | Read accessible sites, lists, items and files |
| `sharepoint.write` | `Sites.ReadWrite.All` | Manage accessible list items and files |
| `onedrive.read` | `Files.Read` | Read the user’s own files and folders |
| `onedrive.write` | `Files.ReadWrite` | Manage the user’s own files and folders |

Excel requires write access even for reading workbooks. Use `Files.ReadWrite.All` only for shared files or SharePoint. OneDrive requests neither of the `.All` file scopes. Teams reads include accessible private and shared channels. A site, workbook or channel ID in a step does not narrow the grant.

## Examples and clients

- Watch [Outlook Mail](/recipes/microsoft-watch-outlook-mail) or [Calendar](/recipes/microsoft-watch-outlook-calendar).
- Use a Python client for [Excel](/clients/microsoft-excel), [Teams](/clients/microsoft-teams), [OneDrive](/clients/onedrive), [Outlook Calendar](/clients/outlook-calendar), [Outlook Mail](/clients/outlook-mail) or [SharePoint](/clients/sharepoint).
- Diagnose [Graph errors](/fix/microsoft) or a [Teams bot that does not answer](/fix/teams-bot).
