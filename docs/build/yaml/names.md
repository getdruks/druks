---
title: "Names and reserved words"
---

Give each YAML manifest a `name` that is unique across the installation. Druks looks up the YAML `name`, regardless of the filename. Workflow, Step and Watcher names use at least two lowercase words separated by hyphens. Within a file, use lowercase identifiers such as `compare_peer` for steps, fields, inputs and outputs. A step name identifies its checkpoint.

Use `label` to choose the exact wording where a manifest allows it. Otherwise Druks splits names at underscores, hyphens and transitions from lowercase to uppercase. For example, `follow_up_at` reads **Follow up at** and `crm_url` reads **Crm url**. Set `label: CRM URL` to change it. For a record, also set [`labelPlural`](/build/yaml/rows#name-the-row). Druks keeps your capitals.

| Object | Reserved names and limits |
| --- | --- |
| App | `workflows`, `transcripts` and installed app names |
| Record | Start with a letter. Use letters, digits and underscores. Exclude type names (including `guest`), service names, `User`, `pages`, `uploads` and `actions`. Druks compares the names within one App file in snake case. Another app can use the same name. |
| Field | `id`, `key`, `status`, `created_at`, `updated_at`, `started_at`, `since`, `answers`. A workflow with [revision requests](/build/yaml/revisions) also reserves `note`. |
| Service | Names of built-in services |

Druks generates `add_`, `edit_`, `remove_`, `list_` and `start_` actions. Avoid names that make an action start with the app name and an underscore. For example, an app with workflows cannot use `start`.

Keep field names and `<app>_<record>` table names within 63 characters. Tables must also be distinct from platform and Python app tables.
