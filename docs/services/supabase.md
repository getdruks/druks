---
title: "Supabase"
---

## Connect a project

**Use this key only in trusted Python apps.** It bypasses Row Level Security.

1. In the [Supabase dashboard](https://supabase.com/dashboard), open the
   project, then **Settings → API Keys**. Create a dedicated secret key for Druks. It starts with `sb_secret_`.
2. Copy the **Project URL** from the **Connect** dialog of the project, such as
   `https://abcdefghijklmnopqrst.supabase.co`.
3. Paste the URL as the project URL and the secret key as the API key on the
   Supabase card in **Settings → Connections**.

Use the HTTPS host without a path. Druks verifies the key at `GET /rest/v1/` on the [Data API](https://supabase.com/docs/guides/api).
Use a [project secret](https://supabase.com/docs/guides/api/api-keys). User tokens and publishable keys cannot connect the service.

## Access

The key acts as `service_role`. It can read and change exposed tables, manage all Storage objects and manage project users.
Choosing a table or bucket does not restrict this key.
Druks keeps it on the server. YAML steps reject `supabase.api_key` in `secrets`.

[Supabase client](/clients/supabase)
