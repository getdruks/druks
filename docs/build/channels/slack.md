---
title: "Slack blocks and limits"
---

Slack renders approval context as blocks. Unsupported content uses its [text form](/build/channels/text). Links open their target without answering the question.

| Content | What fits |
| --- | --- |
| Message | 50 blocks including buttons. The last block holds overflow as text. Markdown stops at 12,000 characters. |
| `Facts`, `Metrics` | Two columns, ten items per section. Allow 2,000 characters per item including the label and 3,000 for the title. |
| Links and buttons | 1–75 characters per label, 3,000 per URL. Confirmation limits the label to 30 and the prompt to 300. |
| `Image`, `ImageGallery` | Encoded URL up to 3,000 characters. Alternative text and caption up to 2,000 each. [Image delivery](/build/channels/slack-media) |
| `List`, `Callout` | Native inside a container or layout. Use a nonempty list or a callout without controls. |

See [Cards and plans](/build/channels/slack-layout) and [Interactive forms](/build/channels/slack-actions).

## Tables

Use 1–20 columns and up to 200 rows per table. All tables share 20,000 characters including headings, button labels and empty cells. Druks sends the first rows that fit and reports omissions.

A table with row selection or no complete row uses text. Otherwise Slack supports sorting, paging, numeric values and links. Empty cells show a dash. Row details stay on the dashboard.

## Charts

Slack displays the first two valid charts. Druks sends a text table for a chart with missing points or a pie with a zero or negative value. Set a title or a value label. Druks shortens titles and axis titles to 50 characters.

- Line, bar and area charts need 1–12 series and 1–20 categories. Keep series and category labels distinct in their first 20 characters.
- A pie needs 1–12 categories. Each label must fit in 20 characters.

## If Slack rejects the message

If Slack rejects the blocks, Druks retries the message with text and approval buttons. Images appear as links. Once the question closes, the outcome replaces the buttons.
