---
title: "Choose the pages in an app"
sidebarTitle: "App navigation"
---

Use `navigation` to order the links in the side column. Name each [record](/build/yaml/rows) or app view once. Without it, Druks lists records in file order and omits those nested in a `many` field.

## Add a second way to browse records

Here **Leads** opens the record list. **Calls** opens a separate table of calls grouped by lead. Each `Call` has a `lead` link to a `Lead` and a numeric `minutes` field.

```yaml
navigation: [Lead, calls_by_lead]
views:
  - name: calls_by_lead
    label: Calls
    table: {rows: Call, group: lead, sort: [-minutes]}
```

A record in `navigation` needs a row page. An app view uses the [columns](/build/yaml/lists) and row links of its `rows` record. It offers **Add** when the reader can add that record.

Give the view a unique slug for its path. Avoid record names and page paths. The optional `label` replaces the name in the column and page title. A `description` appears below the title. Only views in `navigation` appear in the column.

To switch between displays on one page, put [views on the record](/build/yaml/views).

## Where the app opens

Multiple pages or an on-demand workflow without a record give the app an **Overview**. It shows questions for you, failures, recent work and up to five upcoming entries per calendar. With no recent work or upcoming entries, it shows the latest rows from the first two lists with data. A row waiting for someone else stays out of **Needs you** and **Failed**.

The header lists recordless `onDemand` workflows in file order. Give them a `label` for the button. With more than two, Druks groups them under **Start a task**. [Overview](/use/apps#start-work-without-a-row) directs users to Chat for nested row inputs.

Without Overview, the app opens its only list or view, even with one visible row. With neither, it shows the workflows and their latest runs. A [Python page](/build/ui/routes) at the same path replaces a generated page.

## What the numbers count

Each visible row with questions for you counts once on its list. Without a list it counts on the nearest parent list, then on the app’s home page. Questions without a row page count individually there. The app tile adds these counts. [Inbox counts individual questions](/use/inbox).
