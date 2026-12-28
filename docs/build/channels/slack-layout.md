---
title: "Slack cards and plans"
---

| Block | Slack layout | Limits |
| --- | --- | --- |
| `Card` with only links and up to one image | Card with hero image and link buttons | 150 characters in the title, 200 in the description, three links |
| Other `Card` or titled `Section` | Container | Required title up to 150 characters, ten blocks |
| `Cards` | Carousel when all cards qualify. Otherwise separate cards. | 1–10 cards per carousel |
| `Columns` | Equal widths. More than three columns stack vertically. | Up to three items. Tables, charts and carousels each take a row. |
| `Stack` or untitled `Section` | Children in order | Uses the parent’s limits |

A card shows its main link first, then links in the body and controls. A missing title hides the main button. The hero image has no caption. If Slack rejects it, the card becomes text with a link.

## Nesting

- A container supports `Text`, `Facts`, `Metrics`, `Divider`, `Link`, `Image`, `Columns`, progress with steps, a nonempty list and callouts without controls.
- A layout supports the same blocks except `Columns`. It also accepts a card, an untitled carousel, a titled section, a table without row selection and a chart.
- Nest containers and layouts at most two levels deep. A stack or untitled section uses its parent’s rules and adds no level.
- Each column must produce one Slack block. If a column needs two blocks, such as a group of 11 facts, Druks sends all columns as text.

Keep text and lists within 3,000 characters and callouts within 2,000. Tables inside layouts must fit in full. An unsupported child or a group too large for the [message limits](/build/channels/slack) sends the group as text. Keep [actions](/build/channels/slack-actions) at the top level.

## Plans

Only the first top-level `Progress` with steps or `Timeline` with items becomes a plan. It uses one block and shows the latest 50 tasks. Druks reports the number omitted.

A timeline shows completed items oldest first with UTC times. Active and error items keep their state. Progress uses these states.

| Tone of the step | Task |
| --- | --- |
| `active` | In progress |
| `success` | Complete |
| `danger` | In error |
| `neutral`, `warning` | Pending |

Pending tasks show their status text so you can distinguish skipped steps from steps waiting to start. Tasks omit status links.

Canceling a run turns its active step into a warning. A plan shows it as pending. Inside a card, progress uses colored tags and the last non-neutral status appears by the title. A nested timeline forces text fallback.
