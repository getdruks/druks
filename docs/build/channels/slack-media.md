---
title: "Send media to Slack"
---

**Everyone who can read the message can see an embedded image.** Druks checks the recipient account’s app access. It does not check each channel member. Use a `Files` block when each person must sign in to download the file.

## External images

Slack fetches an image from its HTTP or HTTPS URL.
The path must end with `.png`, `.jpg`, `.jpeg` or `.gif` in any letter case.
Druks ignores query parameters and fragments when checking the extension.
Other formats and URLs without an extension use the [text form](/build/channels/text).

## Druks files

Use the file’s `url`, such as `/api/files/<id>`, alone or after `urls.endpoint`.
The same path on another host counts as an external URL.

Druks uploads the image to Slack when all these conditions apply.

- The bot has [`files:write`](/services/slack).
- The recipient account can use the file’s app.
- The file is PNG, JPEG or GIF and at most 10 MiB.
- The image fits in the message.

Slack stores the uploaded file privately. The message displays it inline.
Druks uploads a new copy for each message or edit and leaves earlier copies in Slack.

Missing, inaccessible or unsupported files use text. A failed upload leaves the link in the message.
If Slack reports a missing permission, Druks skips remaining uploads in that message and tries again on the next message.

## Galleries

Slack keeps the original order, with text in place of unsupported images.
If the gallery cannot fit as a whole, it becomes text along with the blocks that follow it.
The heading and text count toward the [message limit](/build/channels/slack).
