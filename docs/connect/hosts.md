---
title: "Service slugs and hosts"
---

The slug identifies the service in `druks.toml` under `[services.<slug>]` and in manifest files. The sandbox proxy supplies credentials only to the configured host. A dash means the service has no sandbox host. Check the [service setup](/services) for credentials and the [step access rules](/build/yaml/access) for personal sign-ins.

| Slug | Sandbox host |
| --- | --- |
| [`airtable`](/services/airtable) | `api.airtable.com` |
| [`amazon_s3`](/services/aws) | — |
| [`apify`](/services/apify) | `api.apify.com` |
| [`apollo`](/services/apollo) | `api.apollo.io` |
| [`asana`](/services/asana) | `app.asana.com` |
| [`attio`](/services/attio) | `api.attio.com` |
| [`brave_search`](/services/brave-search) | `api.search.brave.com` |
| [`brevo`](/services/brevo) | `api.brevo.com` |
| [`browserbase`](/services/browserbase) | `api.browserbase.com` |
| [`cal_com`](/services/cal-com) | `api.cal.com` |
| [`calendly`](/services/calendly) | `api.calendly.com` |
| [`canva`](/services/canva) | `api.canva.com` |
| [`clickup`](/services/clickup) | `api.clickup.com` |
| [`cloudflare`](/services/cloudflare) | `api.cloudflare.com` |
| [`cloudinary`](/services/cloudinary) | Configured API host |
| [`confluence`](/services/atlassian) | `api.atlassian.com` |
| [`dataforseo`](/services/dataforseo) | `api.dataforseo.com` |
| [`deepgram`](/services/deepgram) | `api.deepgram.com` |
| [`discord`](/services/discord) | `discord.com` |
| [`docusign`](/services/docusign) | `<server>.docusign.net` |
| [`dropbox`](/services/dropbox) | — |
| [`elevenlabs`](/services/elevenlabs) | `api.elevenlabs.io` |
| [`exa`](/services/exa) | `api.exa.ai` |
| [`facebook_pages`](/services/facebook-pages) | — |
| [`fal`](/services/fal) | `queue.fal.run` |
| [`firecrawl`](/services/firecrawl) | `api.firecrawl.dev` |
| [`forgejo`](/services/forgejo) | Configured Forgejo host |
| [`github_reviewer`](/services/github-reviewer) | `github.com` |
| [`github`](/services/github) | `github.com` |
| [`gitlab`](/services/gitlab) | `gitlab.com` |
| [`gmail`](/services/google) | `gmail.googleapis.com` |
| [`google_analytics`](/services/google) | `analyticsdata.googleapis.com` |
| [`google_calendar`](/services/google) | `www.googleapis.com` |
| [`google_docs`](/services/google) | `docs.googleapis.com` |
| [`google_drive`](/services/google) | `www.googleapis.com` |
| [`google_search_console`](/services/google) | `searchconsole.googleapis.com` |
| [`google_sheets`](/services/google) | `sheets.googleapis.com` |
| [`google_slides`](/services/google) | `slides.googleapis.com` |
| [`hubspot`](/services/hubspot) | `api.hubapi.com` |
| [`hunter`](/services/hunter) | `api.hunter.io` |
| [`instagram`](/services/instagram) | — |
| [`intercom`](/services/intercom) | `api.intercom.io` |
| [`jira`](/services/jira) | — |
| [`linear`](/services/linear) | — |
| [`linkedin`](/services/linkedin) | — |
| [`mailchimp`](/services/mailchimp) | `api.mailchimp.com` |
| [`microsoft_excel`](/services/microsoft) | `graph.microsoft.com` |
| [`microsoft_teams`](/services/microsoft) | `graph.microsoft.com` |
| [`neon`](/services/neon) | `console.neon.tech` |
| [`notion`](/services/notion) | `api.notion.com` |
| [`onedrive`](/services/microsoft) | `graph.microsoft.com` |
| [`outlook_calendar`](/services/microsoft) | `graph.microsoft.com` |
| [`outlook_mail`](/services/microsoft) | `graph.microsoft.com` |
| [`people_data_labs`](/services/people-data-labs) | `api.peopledatalabs.com` |
| [`pipedrive`](/services/pipedrive) | `<company domain>.pipedrive.com` |
| [`posthog`](/services/posthog) | Configured API host |
| [`postiz`](/services/postiz) | The host of the API URL |
| [`postmark`](/services/postmark) | `api.postmarkapp.com` |
| [`quickbooks`](/services/quickbooks) | `quickbooks.api.intuit.com` or `sandbox-quickbooks.api.intuit.com` |
| [`replicate`](/services/replicate) | `api.replicate.com` |
| [`resend`](/services/resend) | `api.resend.com` |
| [`salesforce`](/services/salesforce) | `<My Domain>.my.salesforce.com` |
| [`sentry`](/services/sentry) | `sentry.io` |
| [`sharepoint`](/services/microsoft) | `graph.microsoft.com` |
| [`shopify`](/services/shopify) | `<shop>.myshopify.com` |
| [`slack`](/services/slack) | `slack.com` |
| [`speech_to_text`](/services/speech-to-text) | — |
| [`stripe`](/services/stripe) | `api.stripe.com` |
| [`supabase`](/services/supabase) | — |
| [`tally`](/services/tally) | `api.tally.so` |
| [`tavily`](/services/tavily) | `api.tavily.com` |
| [`telegram`](/services/telegram) | — |
| [`tiktok`](/services/tiktok) | — |
| [`twilio`](/services/calls) | — |
| [`typeform`](/services/typeform) | Configured API host |
| [`umami`](/services/umami) | — |
| [`vercel`](/services/vercel) | `api.vercel.com` |
| [`voice`](/services/calls) | — |
| [`waha`](/services/waha) | — |
| [`webflow`](/services/webflow) | `api.webflow.com` |
| [`whatsapp_cloud`](/services/whatsapp-cloud) | `graph.facebook.com` |
| [`woocommerce`](/services/woocommerce) | `<store domain>` |
| [`wordpress`](/services/wordpress) | `<domain>` |
| [`xero`](/services/xero) | `api.xero.com` |
| [`zendesk`](/services/zendesk) | `<subdomain>.zendesk.com` |
| [`zoom`](/services/zoom) | `api.zoom.us` |
