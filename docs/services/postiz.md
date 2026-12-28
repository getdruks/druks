---
title: "Postiz"
---

## Connect an organization

Connect your social accounts in [Postiz](https://docs.postiz.com/providers). Druks needs a single organization key.

1. As a Postiz admin, open [**Settings → Developers → Public API**](https://docs.postiz.com/public-api). Reveal and copy the API key.
2. Open **Settings → Connections → Postiz** in Druks and paste the key.
3. For Postiz Cloud, use `https://api.postiz.com`. For a self-hosted instance, use its HTTPS `NEXT_PUBLIC_BACKEND_URL`, such as `https://postiz.example.com/api`.
4. Check the organization name on the service page.

Druks calls `GET /public/v1/me`. For HTTP 401, check the key. For HTTP 404, check the URL and confirm that your Postiz version is 2.25.0 or later.

## Access

The key can connect channels, upload media, create or delete posts and read results across the entire organization.
If an admin rotates it, replace it on the card.

## Examples and client

- [Postiz — Measure a post](/recipes/postiz-measure-a-post)
- [Postiz — Publish a post](/recipes/postiz-publish-a-post)
- [Postiz — Schedule a post](/recipes/postiz-schedule-a-post)
- [Postiz client](/clients/postiz)
