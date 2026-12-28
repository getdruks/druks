---
title: "Services"
description: "The services that Druks ships, how each one connects, and where to set it up."
icon: "plug"
---

A service is a system outside Druks that Druks or an app acts on, such as
GitHub or Gmail. Each service has a page in **Settings → Connections**. The
list shows the services that need attention first, then the connected ones,
then the ones that are not connected. A service is in an installation when an
enabled app or a manifest file uses it, or when `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks). When a service leaves
the installation, a person who is still signed in to it, or whose sign-in the
provider ended, sees the sign-in under **Services that are off** and can
disconnect it there.

Once a day, Druks asks the provider of each service with a pasted key whether
the key still works. When the provider refuses the key, the service shows
under **Needs attention** until an admin changes the key. A provider that
does not answer changes nothing. The check does not mark Amazon S3, Cloudflare,
Telegram, Twilio or a Microsoft service. When a provider ends the sign-in of a
person, Druks tells that person in the Inbox.

| Service | Slug | How it connects | Host |
| --- | --- | --- | --- |
| [Airtable](/services/airtable) | `airtable` | A personal access token | `api.airtable.com` |
| [Amazon S3](/services/aws) | `amazon_s3` | An access key | |
| [Apify](/services/apify) | `apify` | An API token | `api.apify.com` |
| [Apollo](/services/apollo) | `apollo` | An API key | `api.apollo.io` |
| [Asana](/services/asana) | `asana` | A personal access token | `app.asana.com` |
| [Attio](/services/attio) | `attio` | An access token | `api.attio.com` |
| [Brave Search](/services/brave-search) | `brave_search` | An API key | `api.search.brave.com` |
| [Brevo](/services/brevo) | `brevo` | An API key | `api.brevo.com` |
| [Browserbase](/services/browserbase) | `browserbase` | An API key | `api.browserbase.com` |
| [Cal.com](/services/cal-com) | `cal_com` | An API key | `api.cal.com` |
| [Calendly](/services/calendly) | `calendly` | A personal access token | `api.calendly.com` |
| [Canva](/services/canva) | `canva` | People sign in | `api.canva.com` |
| [ClickUp](/services/clickup) | `clickup` | A personal API token | `api.clickup.com` |
| Cloudflare | `cloudflare` | An API token | `api.cloudflare.com` |
| [Cloudinary](/services/cloudinary) | `cloudinary` | An API key and its secret | `<API host>` |
| [Confluence](/services/atlassian) | `confluence` | An API token with scopes | `api.atlassian.com` |
| [DataForSEO](/services/dataforseo) | `dataforseo` | An API login and an API password | `api.dataforseo.com` |
| [Deepgram](/services/deepgram) | `deepgram` | An API key | `api.deepgram.com` |
| [Discord](/services/discord) | `discord` | A bot token | `discord.com` |
| [Docusign](/services/docusign) | `docusign` | People sign in | `<server>.docusign.net` |
| [Dropbox](/services/dropbox) | `dropbox` | People sign in | |
| [ElevenLabs](/services/elevenlabs) | `elevenlabs` | An API key | `api.elevenlabs.io` |
| [Exa](/services/exa) | `exa` | An API key | `api.exa.ai` |
| [Facebook Pages](/services/meta#facebook-pages) | `facebook_pages` | A Meta app, installed with Facebook Login | |
| [fal](/services/fal) | `fal` | An API key | `queue.fal.run` |
| [Firecrawl](/services/firecrawl) | `firecrawl` | An API key | `api.firecrawl.dev` |
| [Forgejo](/services/forgejo) | `forgejo` | An access token | `<host>` |
| [GitHub](/configuration#github) | `github` | A GitHub App, and people sign in | `github.com` |
| [GitLab](/services/gitlab) | `gitlab` | An access token | `gitlab.com` |
| [Gmail](/services/google) | `gmail` | People sign in | `gmail.googleapis.com` |
| [Google Analytics](/services/google) | `google_analytics` | People sign in | `analyticsdata.googleapis.com` |
| [Google Calendar](/services/google) | `google_calendar` | People sign in | `www.googleapis.com` |
| [Google Docs](/services/google) | `google_docs` | People sign in | `docs.googleapis.com` |
| [Google Drive](/services/google) | `google_drive` | People sign in | `www.googleapis.com` |
| [Google Search Console](/services/google) | `google_search_console` | People sign in | `searchconsole.googleapis.com` |
| [Google Sheets](/services/google) | `google_sheets` | People sign in | `sheets.googleapis.com` |
| [Google Slides](/services/google) | `google_slides` | People sign in | `slides.googleapis.com` |
| [HubSpot](/services/hubspot) | `hubspot` | A service key | `api.hubapi.com` |
| [Hunter](/services/hunter) | `hunter` | An API key | `api.hunter.io` |
| [Instagram](/services/meta#instagram) | `instagram` | A Meta app, installed with Facebook Login | |
| [Intercom](/services/intercom) | `intercom` | An access token | `api.intercom.io` |
| [Jira](/configuration#ticketing-integrations) | `jira` | An API key | |
| [Linear](/configuration#ticketing-integrations) | `linear` | An API key or an OAuth app | |
| [LinkedIn](/services/linkedin) | `linkedin` | An OAuth client | |
| [Mailchimp](/services/mailchimp) | `mailchimp` | An API key | `api.mailchimp.com` |
| [Microsoft Excel](/services/microsoft) | `microsoft_excel` | People sign in | `graph.microsoft.com` |
| [Microsoft Teams](/services/microsoft#set-up-the-microsoft-teams-bot) | `microsoft_teams` | People sign in, and the Druks bot | `graph.microsoft.com` |
| [Neon](/services/neon) | `neon` | An API key | `console.neon.tech` |
| [Notion](/services/notion) | `notion` | Each person signs in, or the team shares one API token | `api.notion.com` |
| [OneDrive](/services/microsoft) | `onedrive` | People sign in | `graph.microsoft.com` |
| [Outlook Calendar](/services/microsoft) | `outlook_calendar` | People sign in | `graph.microsoft.com` |
| [Outlook Mail](/services/microsoft) | `outlook_mail` | People sign in | `graph.microsoft.com` |
| [People Data Labs](/services/people-data-labs) | `people_data_labs` | An API key | `api.peopledatalabs.com` |
| [Pipedrive](/services/pipedrive) | `pipedrive` | An API token | `<company domain>.pipedrive.com` |
| [PostHog](/services/posthog) | `posthog` | A personal API key | `<API host>` |
| [Postiz](/services/postiz) | `postiz` | An API key | The host of the API URL |
| [Postmark](/services/postmark) | `postmark` | A server API token | `api.postmarkapp.com` |
| [QuickBooks Online](/services/quickbooks) | `quickbooks` | People sign in | `quickbooks.api.intuit.com` or `sandbox-quickbooks.api.intuit.com` |
| [Replicate](/services/replicate) | `replicate` | An API token | `api.replicate.com` |
| [Resend](/services/resend) | `resend` | An API key | `api.resend.com` |
| [Salesforce](/services/salesforce) | `salesforce` | People sign in | `<My Domain>.my.salesforce.com` |
| [Sentry](/services/sentry) | `sentry` | An API token | `sentry.io` |
| [SharePoint](/services/microsoft) | `sharepoint` | People sign in | `graph.microsoft.com` |
| [Shopify](/services/shopify) | `shopify` | A Dev Dashboard app | `<shop>.myshopify.com` |
| [Slack](/configuration#slack) | `slack` | A Slack app, and people sign in | `slack.com` |
| [Speech to text](/configuration#speech-to-text) | `speech_to_text` | An API key | |
| [Stripe](/configuration#stripe) | `stripe` | A secret key | `api.stripe.com` |
| [Supabase](/services/supabase) | `supabase` | A secret key | |
| [Tally](/services/tally) | `tally` | An API key | `api.tally.so` |
| [Tavily](/services/tavily) | `tavily` | An API key | `api.tavily.com` |
| [Telegram](/services/telegram) | `telegram` | A bot token | |
| [TikTok](/services/tiktok) | `tiktok` | An OAuth client | |
| [Twilio](/configuration#calls) | `twilio` | An auth token | |
| [Typeform](/services/typeform) | `typeform` | A personal access token | `<API host>` |
| [Umami](/services/umami) | `umami` | An API key | |
| [Vercel](/services/vercel) | `vercel` | An access token | `api.vercel.com` |
| [Voice](/configuration#calls) | `voice` | An API key | |
| [Webflow](/services/webflow) | `webflow` | A site token | `api.webflow.com` |
| [WhatsApp](/configuration#whatsapp) | `waha` | An API key | |
| [WhatsApp Cloud API](/services/meta) | `whatsapp_cloud` | An access token | `graph.facebook.com` |
| [WooCommerce](/services/woocommerce) | `woocommerce` | A REST API key | `<store domain>` |
| [WordPress](/services/wordpress) | `wordpress` | An application password | `<domain>` |
| [Xero](/services/xero) | `xero` | People sign in | `api.xero.com` |
| [Zendesk](/services/zendesk) | `zendesk` | An OAuth client | `<subdomain>.zendesk.com` |
| [Zoom](/configuration#zoom) | `zoom` | People sign in | `api.zoom.us` |

A sandbox sends the secrets and the sign-ins of a service only to the host of
the service. See [The sign-in in a box](/manifest-files#the-sign-in-in-a-box).
