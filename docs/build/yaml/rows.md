---
title: "Design a row page"
---

A workflow or an editable field gives each row a page at `/<app>/<record>/<id>`. Only the sign-in owner can open a row tied to a sign-in. A Python page with `subject=` replaces the generated page.

## Name the row

```yaml
records:
  - name: Article
    label: Story
    labelPlural: Stories
    fields:
      - {name: code, type: slug, key: true}
      - {name: name, title: true, editable: true}
```

`label` names one row and `labelPlural` names the list. Without `labelPlural`, Druks adds an “s” to the label. [Add a workflow](/build/yaml/changes#add) to enable **Add Story**. Mark one text, slug or repository field as `title`. If the title field is empty, the row reads **Untitled Story**. The key appears below it when there’s no description.

Without a title field, Druks uses the key, then the first single-line text, then the first time, as in **Story of today, 15:26**. With none of these, the row also reads **Untitled Story**.

With a title, use a separate text or slug key without choices. Druks derives it on creation. For example, **Pricing page** gives `pricing-page`. A duplicate, empty or overlong key blocks creation.

To link to the original item, put `url` on the record. For example, use `url: "https://example.com/search?q={{ record.name | urlencode }}"`. A valid HTTP or HTTPS result adds **Open on example.com**. Other results hide the link.

## Show the state

A record with a workflow can show one text field beside the title. For example, add `{name: stage, choices: [Draft, Published], status: true}`. Use a single value separate from the key and title.

The field stays beside the title while work runs. A question for the reader adds **Needs you** or **Needs your approval**. The first part of the page shows the current work, question or failure and any visible child rows that need attention.

## Choose what readers see

| Area | Source |
| --- | --- |
| Sections | Markdown, text longer than 120 characters or four lines, pictures and MP4 previews |
| Details | Facts, links and other files. **Not filled in** names empty fields. The header, question and [metrics](/build/yaml/metrics) already show their own values. |
| Related lists | Each `many` record field shows a count and the child record’s [views](/build/yaml/views). Two or more lists or more than ten [Activity](/build/yaml/activity) entries put each list on its own tab. |
| Activity | Latest completion and workflow updates |

Set `hidden: true` on a field that only your steps need, such as a raw export. Druks leaves it out of row pages, lists and run results. It still appears where the file names it, such as in `columns`, `metrics` or `ask`. This is not access control. Anyone who can use the app can still read the value through its tools.

Keys, titles, statuses, pictures, editable fields and lists of rows cannot be hidden.

The path above the title opens the list or, without a list, the owner row. A child’s [add form](/build/yaml/forms) supplies the parent link automatically. After an answer, Druks opens the next waiting row if there is one. A stale question leaves the page open.

## Available actions

- One or two `onDemand` workflows have their own buttons. With more, look under **Start a task**. Extra header actions appear under **More**. A workflow without inputs starts immediately. Field inputs left empty use the row value. Nested row inputs have no form.
- **Edit** adds `?edit=1`. **Save changes** sends only changes. **Cancel** discards them. See [Work with records](/use/apps).
- **Remove** is available for records with workflows. Confirmation cancels active work and removes the row. Look at the bottom of the row’s Overview.
- **Stop the work** shows in the box that says a workflow is working on the row. It asks for a reason, which can stay empty. **Stop the work** in the dialog stops the workflow. The state becomes **Stopped** and the page gives the time and the reason. A question that waits for you has its own button to stop. While a question waits for someone else, **Stop the work** shows under the title.

## Open a run

`/runs/<id>` for a run on a row opens Overview with that run above the other content.

| Run | What Overview shows |
| --- | --- |
| In progress | That the workflow is working, and **Stop the work**. |
| Failed | The time, the reason and the workflow label followed by **again**. All stay while another workflow waits for an answer on the row. After a start, the address names the new run. If the workflow already started again, Druks says so and starts nothing. |
| Stopped | The time and the given reason. No button. |
| Finished | The workflow and when it finished, then its steps, text answers and documents. A run that gave nothing shows only the first two. |

When the selected run sets the row state, the page shows its question, its failure or its working box one time. For a run of another row or app, or one you cannot see, Overview says “This run is unavailable.” and shows the row as usual.
