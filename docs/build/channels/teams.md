---
title: "Teams cards"
---

Druks sends one Adaptive Card for a reply with blocks or an approval in a
[Teams chat](/use/teams). The blocks stay in order.

| Block | In Teams |
| --- | --- |
| `Text`, `Markdown`, `Quote` | Text that wraps. Code becomes a code block. On a phone, it can show as text in a fixed-width font. A quote has a shaded background. A Markdown table becomes a table. |
| `Callout`, `EmptyState` | A title, text, and links. The tone sets the background of a callout. |
| `Facts`, `Metrics` | A fact set under the title. A value keeps its link. |
| `Divider`, `Link` | A separator or a button that opens the link. |
| `Table` | A header row and cells. Numbers align to the right. |
| `Chart` | A line, bar, or pie chart. An area chart uses lines. Teams groups bars for more than one series. A client that cannot draw the chart can show its numbers in a table. Druks sends the table for missing points or a pie with a zero or negative value. |
| `Progress`, `Timeline` | A line for each step or event, with the status in words. |
| `Image`, `ImageGallery` | Images in order, with alternative text and a caption below each image. |
| `Video` | A link to the video, its [text form](/build/channels/text). Open the link to play the video. |
| `Card`, `Cards`, `Section`, `Stack`, `Columns` | Cards and sections with titles group their blocks. Cards and stacks read from top to bottom. Columns sit side by side. Groups can contain other groups. |
| `Action`, `Form` | The [same inputs and buttons as in Slack](/build/channels/slack-actions). A button with `confirm` opens a card with the question and a second button. |

Other blocks use their [text form](/build/channels/text).
External images need HTTPS and a PNG, JPEG or GIF URL.
For Druks files, the same [access checks as in Slack](/build/channels/slack-media) apply.
Teams embeds files up to 1 MiB. Other images appear as links.

## Inputs and actions

Each group holds up to six buttons. Druks validates inputs on the server. Only the person who clicked sees a refusal.
The bot sends account connection links and later errors from the app to that person’s private chat.

**Open in Druks** opens the run. For a decision on an external page, the link shows that page’s URL.
After an answer, the card shows who answered and what they chose or wrote. Answering in Druks also closes the question in Teams.

## Size limit

Druks allows 80 KiB of UTF-16 content, excluding inline image data.
If the card exceeds the limit or Teams rejects the blocks, Druks shortens the body and sends it as text.
The link, question, inputs and buttons stay intact. If the controls alone exceed the limit, delivery fails.
