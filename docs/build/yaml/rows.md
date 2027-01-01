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

`label` supplies the singular name. Here the app labels the record **Post**. [Add a workflow](/build/yaml/changes#add) to enable **Add post**. Mark one text, slug or repository field as `title`. If the title field is empty, the row reads **Post without a name**. The key appears below it when there’s no description.

Without a title field, Druks uses the key, then the first single-line text, then the first time, as in **Post of today, 15:26**. With none of these, the row reads **Untitled post**.

With a title, use a separate text or slug key without choices. Druks derives it on creation. For example, **Pricing page** gives `pricing-page`. A duplicate, empty or overlong key blocks creation.

To link to the original item, put `url` on the record. For example, use `url: "https://example.com/search?q={{ record.name | urlencode }}"`. A valid HTTP or HTTPS result adds **Open on example.com**. Other results hide the link.

## Show the state

A record with a workflow can show one text field when idle. For example, add `{name: stage, choices: [Draft, Published], status: true}`. Use a single value separate from the key and title.

A question, failure or running workflow takes priority. Cancelled or orphaned work reads **Stopped**. A completed approval reads **Approved** or **Rejected**. A failure replaces the subtitle with its reason. While idle, the row can link to a child that needs attention. Druks checks direct, visible children in tab order, first for your questions, then for failures. The parent keeps its own state.

## Choose what readers see

| Area | Source |
| --- | --- |
| Overview | Current [decision or failure](/build/ui/runs), workflow state and latest completion |
| Cards | Nonempty Markdown and file fields. Images and MP4 play inline. Other files open via links. |
| Details | Facts and links. Editable fields stay here even when shown as [metrics](/build/yaml/metrics) or state. |
| Tabs | One per `many` record field in declaration order. Each shows a count and the child record’s [views](/build/yaml/views). [Activity](/build/yaml/activity) comes last when available. |

Set `hidden: true` on a field that only your steps need, such as a raw export. Druks leaves it out of row pages, lists and run results. It still appears where the file names it, such as in `columns`, `metrics` or `ask`. This is not access control. Anyone who can use the app can still read the value through its tools.

Keys, titles, statuses, pictures, editable fields and lists of rows cannot be hidden.

The path above the title opens the list or, without a list, the owner row. A child’s [add form](/build/yaml/forms) supplies the parent link automatically. After an answer, Druks opens the next waiting row if there is one. A stale question leaves the page open.

## Available actions

- **Start a task** lists `onDemand` workflows. A workflow without inputs starts immediately. Field inputs left empty use the row value. Nested row inputs have no form.
- **Edit** adds `?edit=1`. **Save changes** sends only changes. **Cancel** discards them. See [Work with records](/use/apps).
- **Remove** is available for records with workflows. Confirmation cancels active work and removes the row. Look in the header during editing, or on Overview for a read-only row.
- **cancel run** shows under the title while a workflow works on the row or waits for an answer. It asks for a reason, which can stay empty. **confirm cancel** stops the workflow. The state becomes **Failed** and the failure card gives the reason.

## Open a run

`/runs/<id>` for a run on a row opens Overview with that run in a card above the other content. The card names the workflow and the run state. An ended run also shows how long ago it ended.

| Run | Card |
| --- | --- |
| In progress or waiting for an answer | **cancel run**. The header hides its own **cancel run**, so the button stops this run. |
| Failed | The reason and the workflow label followed by **again**. Both stay while another workflow waits for an answer on the row. After a start, the address names the new run. If the workflow already started again, Druks says so and starts nothing. |
| Cancelled | The given reason, or “Someone cancelled this workflow.” No button. |
| Finished | Steps with their values, text answers and documents. A run that gave nothing shows only its workflow, state and end time. |

When the selected run sets the row state, the question or failure card already shows it, and the run card does not repeat it. For a run of another row or app, or one you cannot see, Overview says “This run is unavailable.” and shows the row as usual.
