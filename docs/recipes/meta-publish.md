---
title: "Publish a post after approval"
sidebarTitle: "Meta · Publish a post"
---

Connect [Instagram](/services/instagram) or [Facebook Pages](/services/facebook-pages) with publishing permission. Meta needs access to your [public webhook address](/operate/network) to download media through [signed links](/build/python/files#give-a-provider-a-link-to-a-file).

**Approval publishes a real post.** Use a test account. Before retrying a failed run, check the account for a post. Meta can publish even if Druks receives no link.

## Publish on Instagram

This App file checks the upload before review. The preview and the publishing step use the same caption and file.

```yaml
apiVersion: druks/v1
kind: App
name: social_posts
records:
  - name: Post
    fields:
      - {name: reference, type: text, key: true}
      - name: profile
        type: instagram
        preview: {text: [caption], file: [image]}
      - {name: caption, type: text, editable: true}
      - {name: image, type: file}
      - {name: approval, type: approval, of: [profile, caption, image]}
      - {name: live_post, type: text}
      - {name: url, type: text}
      - {name: published_at, type: time}
workflows:
  - name: publish
    record: Post
    runs: {onRecordAdd: true}
    inputs: [{name: profile}, {name: caption}, {name: image}]
    steps:
      - name: check_file
        when: "{{ record.image.content_type not in ['image/jpeg', 'video/mp4', 'video/quicktime'] }}"
        fail: "Choose a JPEG, MP4 or MOV file."
      - name: review
        ask: [profile, caption, image]
        approves: approval
      - name: publish
        needs: [approval]
        once: true
        call: instagram.publish_post
        with:
          account: "{{ record.profile }}"
          text: "{{ record.caption }}"
          file: "{{ record.image }}"
        outputs: [{name: live_post}, {name: url}, {name: published_at}]
```

1. [Install the app](/operate/install-files). Open **Social Posts** and select **Add post**. Enter a unique reference, choose a profile, write a caption and upload a file.
2. Check the preview and select **Add post**. [Review the request](/use/approvals) and approve when you’re ready to publish.
3. Open the saved `url` to verify the post. Use `live_post` to match comments and [post metrics](/events/meta-results).

## Choose media

| Call | Picture | Video | Text alone |
| --- | --- | --- | --- |
| `instagram.publish_post` | JPEG | MP4 or MOV as a reel | No |
| `facebook_pages.publish_post` | JPEG, PNG, BMP, GIF or TIFF | MP4 or MOV | Yes |

For Facebook, change the field type to `facebook_pages` and use the Facebook call. Adjust the file check for the formats you accept. For a text-only post, omit the image field and all references to it.

Only videos take a `cover`. Use a supported picture. Include it in the [preview](/build/yaml/service-accounts#preview-each-account), approval and call.
