---
title: "Postiz"
description: "Connect the public API key of a Postiz organization, and schedule posts on its channels."
---

Druks has one Postiz service: `postiz`. It acts with the public API key of one
Postiz organization. It is in an installation when an enabled app uses it or
`[services.postiz]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an organization

1. Sign in to Postiz as an admin of the organization that your apps post for.
2. Open **Settings → Developers → Public API**, click the reveal icon, and
   copy the API key. Postiz shows the key only to the admins of the
   organization. See
   [Public API](https://docs.postiz.com/public-api).
3. Paste the key as the API key on the Postiz card in **Settings →
   Connections → Services**, with the API URL of the Postiz.

The API URL is `https://api.postiz.com` for Postiz Cloud. For a Postiz that you
run, it is its `NEXT_PUBLIC_BACKEND_URL`, such as
`https://postiz.example.com/api` for a Postiz that runs from its Docker image.
The card takes only an `https://` address. Each call of Druks goes to
`<API URL>/public/v1/`. Druks checks the key with `GET /public/v1/me`, and the
card shows the name of the organization. Postiz refuses a key that it does not
know with HTTP 401 and `Invalid API key`. A Postiz that you run must be v2.25.0
or later. An older Postiz does not have `GET /public/v1/me`, so the card
refuses its key with HTTP 404.

A channel, such as a LinkedIn page or an X account, is connected in Postiz, not
in Druks. A Postiz that you run connects each network through an OAuth app
that its own environment names, such as `LINKEDIN_CLIENT_ID`. See
[Providers](https://docs.postiz.com/providers).

## What the API key permits

The key acts as the whole organization: it reads and connects its channels,
uploads media, and creates, reads and deletes its posts on each channel. Postiz
has no scopes, so `postiz` gives no names for `access`. When an admin rotates
the key in Postiz, the old key stops working. Then paste the new key on the
card.

A step of an App file that lists `postiz.api_key` in `secrets` holds the whole
reach of the key. The secrets proxy puts in the key only on requests to the
host of the API URL, so the key never enters the box. The box also holds the
API URL in `POSTIZ_API_URL`. The step sends the key in the `Authorization`
header as it is, with no `Bearer`: `-H "Authorization: $POSTIZ_API_KEY"`.

## Postiz in a Python app

`Postiz.get_client()`, from `druks.services.postiz`, gives the client of the
key. It makes these calls of the
[Postiz public API](https://docs.postiz.com/public-api), and returns Postiz's
own JSON.

- `get_me()`: the `id` and the `name` of the organization
- `list_integrations()`: the channels of the organization. A post names a
  channel by its `id`
- `create_connect_link(integration, redirect_url="")`: the address of a page of
  Postiz where a person connects a channel of the network `integration`, such
  as `linkedin` or `x`. The page works for one hour. Postiz sends the person to
  `redirect_url` after. Postiz has this call from v2.26.0
- `upload(name, content)`: stores a picture or a video in the media of the
  organization. A post names the `id` and the `path` of the answer in `image`
- `create_post(post)`: creates the posts of `post`, Postiz's body of
  `POST /posts`, and returns the `postId` and the `integration` of each one
- `list_posts(start_date, end_date)`: the posts between two ISO 8601 times
- `delete_post(post_id)`: deletes the post with each post of its group

Postiz limits `POST /posts` to `API_LIMIT` calls an hour for each
organization: 100 on Postiz Cloud, and 90 on a Postiz that you run unless it
sets `API_LIMIT`. One call can create a post on many channels. A call that runs
again creates its posts again, so call `create_post` in a step of its own.

When Postiz refuses a request, the client raises `PostizError`, from
`druks.services.postiz`. Its message names the request, Postiz's status, and
Postiz's error message, such as each field of the body that Postiz refused. For
a post that Postiz refused, the message names the channel of the post first.
The client sends each request once, so a 429 raises `PostizError` too.
