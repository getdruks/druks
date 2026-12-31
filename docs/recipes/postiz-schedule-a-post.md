---
title: "Postiz · Schedule a post with media"
---

**This workflow uploads a file and schedules a real post.** [Restrict access to the app](/operate/teams) before you connect the organization’s key.

Choose a time within the next day. `schedule_post` and `get_post` can find posts only from 30 days ago through one day ahead.

The App file uses the [Postiz card](/services/postiz) and a channel ID from [`list_integrations()`](/clients/postiz).

```yaml
apiVersion: druks/v1
kind: App
name: social
workflows:
  - name: publish
    runs: {onDemand: true}
    inputs:
      - {name: channel, type: text}
      - {name: text, type: text}
      - {name: asset, type: file}
      - {name: publish_at, type: time}
    steps:
      - name: check
        call: postiz.get_channel
        with:
          channel_id: "{{ workflow.channel }}"
        outputs:
          - {name: name, type: text}
          - {name: network, type: text}
          - {name: is_disabled, type: boolean}
          - {name: needs_media, type: boolean}
      - name: upload
        call: postiz.upload_file
        with:
          file: "{{ workflow.asset }}"
        outputs:
          - {name: media_id, type: text}
          - {name: media_path, type: text}
      - name: draft
        call: postiz.create_draft
        with:
          channel_id: "{{ workflow.channel }}"
          text: "{{ workflow.text }}"
          media_id: "{{ workflow.media_id }}"
          media_path: "{{ workflow.media_path }}"
          publish_at: "{{ workflow.publish_at }}"
        outputs:
          - {name: post_id, type: text}
      - name: send
        call: postiz.schedule_post
        with:
          post_id: "{{ workflow.post_id }}"
      - name: confirm
        call: postiz.get_post
        with:
          post_id: "{{ workflow.post_id }}"
        outputs:
          - {name: state, type: text}
          - {name: live_post, type: text, optional: true}
          - {name: url, type: text, optional: true}
          - {name: published_at, type: time, optional: true}
```

- `get_channel` returns the channel name, network and whether it is disabled. Instagram, TikTok and YouTube require media.
- `upload_file` returns `media_id` and `media_path`. For a cover, upload it separately and pass its path as `cover_path`.
- `create_draft` returns `post_id`. It sets the network options. For YouTube, supply `title` or Druks uses the first line of `text`, up to 100 characters. Omitting `publish_at` uses the current time.
- `schedule_post` queues the draft for its saved time. It leaves queued and published posts unchanged. Other states fail the step.
- `get_post` checks once. `QUEUE` means publication is pending. For a live post, look for `url`, `published_at` and [`live_post`](/recipes/postiz-measure-a-post). Keep those outputs optional. A failure can include `error`.

If the post is missing, verify its ID and date in [Postiz](https://docs.postiz.com/public-api/posts/list) before [changing its status](https://docs.postiz.com/public-api/posts/change-status).
