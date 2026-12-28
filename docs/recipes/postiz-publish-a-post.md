---
title: "Postiz · Schedule a LinkedIn text post"
---

**Every account can schedule real posts with this standalone workflow.** It uses the organization’s [Postiz key](/services/postiz#access). To limit publishing to a team and admins, use an [App file](/recipes/postiz-schedule-a-post) and [restrict app access](/operate/teams).

Use a LinkedIn channel ID from [`list_integrations()`](/clients/postiz). Set `date` to an ISO 8601 time, such as `2027-01-04T09:00:00Z`.

```yaml
apiVersion: druks/v1
kind: Workflow
name: publish-a-post
runs:
  onDemand: true
inputs:
  - {name: channel, type: text}
  - {name: text, type: text}
  - {name: date, type: text}
outputs:
  - {name: posts}
steps:
  - name: publish
    once: true
    call: postiz.create_post
    with:
      post:
        type: schedule
        date: "{{ workflow.date }}"
        shortLink: false
        tags: []
        posts:
          - integration: {id: "{{ workflow.channel }}"}
            value: [{content: "{{ workflow.text }}", image: []}]
            settings: {__type: linkedin}
    outputs:
      - name: posts
        many: true
        fields:
          - {name: post_id, type: text}
          - {name: integration, type: text}
```

`post` is the request body for `POST /posts`. Check `posts` for each created `post_id` and its `integration` (channel ID).

If the call fails, check Postiz before [retrying](/build/yaml/call#interrupted-calls). The post might already exist.

[Schedule a post with media](/recipes/postiz-schedule-a-post)
