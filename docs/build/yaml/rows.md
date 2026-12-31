---
title: "Design a row page"
---

A workflow or an editable field gives each row a page at `/<app>/<record>/<id>`. Only the sign-in owner can open a row tied to a sign-in. A Python page with `subject=` replaces the generated page.

## Name the row

```yaml
records:
  - name: Article
    label: Post
    fields:
      - {name: code, type: slug, key: true}
      - {name: name, title: true, editable: true}
```

`label` supplies the singular name. Here the app labels the record **Post**. [Add a workflow](/build/yaml/changes#add) to enable **Add post**. Mark one text, slug or repository field as `title`. Lists and links fall back to the key, then the record name and ID.

With a title, use a separate text or slug key without choices. Druks derives it on creation. For example, **Pricing page** gives `pricing-page`. A duplicate, empty or overlong key blocks creation.

To link to the original item, put `url` on the record. For example, use `url: "https://example.com/search?q={{ record.name | urlencode }}"`. A valid HTTP or HTTPS result adds **Open on example.com**. Other results hide the link.

## Show the state

A record with a workflow can show one text field when idle. For example, add `{name: stage, choices: [Draft, Published], status: true}`. Use a single value separate from the key and title.

A question, failure or running workflow takes priority. A failure replaces the subtitle with its reason. While idle, the row can link to a child that needs attention. Druks checks direct, visible children in tab order, first for your questions, then for failures. The parent keeps its own state.

## Choose what readers see

| Area | Source |
| --- | --- |
| Overview | Current [decision or failure](/build/ui/runs), workflow state and latest completion |
| Cards | Nonempty Markdown and file fields. Images and MP4 play inline. Other files open via links. |
| Details | Facts and links. Editable fields stay here even when shown as [metrics](/build/yaml/metrics) or state. |
| Tabs | One per `many` record field in declaration order. Each shows a count and the child record’s [views](/build/yaml/views). [Activity](/build/yaml/activity) comes last when available. |

The path above the title opens the list or, without a list, the owner row. A child’s [add form](/build/yaml/forms) supplies the parent link automatically. After an answer, Druks opens the next waiting row if there is one. A stale question leaves the page open.

## Available actions

- **Start** lists `onDemand` workflows. A workflow without inputs starts immediately. Field inputs left empty use the row value. Nested row inputs have no form.
- **Edit** adds `?edit=1`. **Save** sends only changes. **Cancel** discards them. See [Work with records](/use/apps).
- **Remove** is available for records with workflows. Confirmation cancels active work and removes the row. Look in the header during editing, or on Overview for a read-only row.
