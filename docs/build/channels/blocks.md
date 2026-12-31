---
title: "Show blocks in Chat"
---

An agent calls `chat_show` during its turn. The tool takes a Python list of `druks.ui` block expressions. For example, this list shows a bar chart.

```python
[Chart(kind="bar", title="Builds this week", categories=["Mon", "Tue"], series=[ChartSeries(label="Builds", points=[4, 7])])]
```

Use class names such as `ChartSeries` and `Fact`, with or without the `ui.` prefix.
Use the same argument names as in [app pages](/druks-ui). Classes such as `Fact` allow positional arguments, as in `Fact("Owner", "Ana")`. Facts, metrics and table cells accept strings or numbers.

Druks parses the list without executing Python. It accepts literals, lists and supported UI constructors.
A rejected call returns the reason to the agent. The last accepted call supplies the blocks. Stopping a turn discards them.

## What Chat accepts

Replies are static. Omit `Form`, `Action`, `GateControls`, `SubjectActivity` and `SubjectStatus`, even inside another block. Omit `subject`, `page` and `follows`.

Use an HTTP or HTTPS image URL or a Druks file path such as `/api/files/<id>`.
The reader’s browser and chat channel cannot load a path inside the sandbox.

## What readers see

| Channel | After the reply text |
| --- | --- |
| Web | App page blocks appear when streaming ends. A block that fails to render shows its [text form](/build/channels/text). |
| Slack | [Slack blocks](/build/channels/slack) in the same message. Druks shortens long replies and uses text if Slack rejects the blocks. |
| Teams | An [Adaptive Card](/build/channels/teams) or text if the card is too large or rejected. |
| WhatsApp and GitHub | Text only. |

**Everyone who can read a Slack or Teams message can see its images.** Druks checks access for the conversation account. Browser recording screenshots appear as links.

A question from `chat_ask` follows the blocks. Slack and Teams keep the question and controls when shortening the reply. An answer replaces the controls. WhatsApp and GitHub show numbered choices.
