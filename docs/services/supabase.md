---
title: "Supabase"
description: "Connect a Supabase project with a secret key, and see what the key reaches."
---

Druks has one Supabase service: `supabase`. It acts with a secret key of one
Supabase project. It is in an installation when an enabled app uses it or
`[services.supabase]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect a project

1. In the [Supabase dashboard](https://supabase.com/dashboard), open the
   project, then **Settings → API Keys**. Create a secret key for Druks, such
   as `druks`. A secret key starts with `sb_secret_`. With a key of its own,
   you can rotate the key of Druks and no other key.
2. Copy the **Project URL** from the **Connect** dialog of the project, such as
   `https://abcdefghijklmnopqrst.supabase.co`.
3. Paste the URL as the project URL and the secret key as the API key on the
   Supabase card in **Settings → Connections → Services**.

The card takes only `https://` and the host of the project, with no path. Each
call of Druks goes to that address. Druks checks the key with `GET /rest/v1/`,
the root of the [Data API](https://supabase.com/docs/guides/api), which
Supabase answers only for a secret key.

The card takes a secret key, one of the API keys of the project. A publishable
key, the access token of a person who signs in to the project, and a personal
access token of the Supabase Management API do not work. Supabase is
deprecating the legacy `service_role` key, which works until Supabase deletes
it. See [API keys](https://supabase.com/docs/guides/api/api-keys).

## What the secret key permits

The secret key acts as the `service_role` of the project. `service_role`
bypasses Row Level Security. With the key, a caller reads and changes each row
of each table that the Data API exposes, reads, writes, and deletes each object
of each Storage bucket, and manages the users of the project. Each secret key
acts as `service_role`, so Druks cannot narrow the key for an app, a step, or a
request, and `supabase` gives no names for `access`. The table and the bucket
that an app names do not limit the key.

The secret key stays on the app server. Each project has a host of its own, and
the key bypasses Row Level Security, so `supabase` declares no host. The check
refuses `supabase.api_key` in the `secrets` of a step, and no box gets the key.
A Python app uses it.

## Supabase in a Python app

`Supabase.get_client()`, from `druks.services.supabase`, gives the client of
the project. It makes these calls of the Data API, which
[PostgREST](https://docs.postgrest.org/en/stable/references/api/tables_views.html)
serves, and of [Storage](https://supabase.com/docs/guides/storage). Each call
sends Supabase's JSON as it is, and returns Supabase's answer:

- `select(table, params=None)`, the rows that `params` find, where `params`
  holds PostgREST's query parameters, such as
  `{"select": "id,email", "email": "eq.ana@example.com"}`
- `insert(table, rows, *, on_conflict="")`, which returns the rows as the
  table holds them
- `update(table, params, values)`, which sets `values` on each row that the
  filters of `params` find, and returns those rows
- `upload(bucket, path, content, content_type, *, upsert=True)`, which writes
  the object at `path`, such as `leads/ana.csv`, in one request
- `download(bucket, path)`, which returns the content of the object

The client names no schema, so each table is in the default schema of the
Data API.

Without `limit` in `params`, `select` reads every row. Supabase answers with at
most the **Max rows** of the project, 1000 by default. So the client asks for
the rows after the last answer, with `offset`, until an answer holds no row.
Give `order` on a unique column, such as `{"order": "id"}`, so that a row does
not move between answers while rows change. With `limit`, `select` sends one
request, and `offset` in `params` reads the next rows. See
[Pagination](https://docs.postgrest.org/en/stable/references/api/pagination_count.html).

Supabase takes no idempotency key. An insert that runs again adds the rows
again, or Supabase refuses it for a unique constraint. With `on_conflict`, the
columns of a unique constraint, such as `"email"`, a row that matches a row of
the table updates that row. So a step that inserts with `on_conflict` can run
again. An update that runs again sets the same values.

With `upsert=True`, an upload replaces an object at `path`, so a step that
uploads can run again. With `upsert=False`, Storage refuses an upload to a path
that holds an object. One request suits a file of up to 6 MB. See
[Standard uploads](https://supabase.com/docs/guides/storage/uploads/standard-uploads).

When Supabase refuses a request, the client raises `SupabaseError`, from
`druks.services.supabase`. Its message names the request, the HTTP status, and
Supabase's error: its code, message, details, and hint. Storage answers most
refusals with HTTP 400, so its code names the refusal, such as
`ResourceAlreadyExists` or `NoSuchKey`. The client sends each request once, so
a 429 raises `SupabaseError` too.
