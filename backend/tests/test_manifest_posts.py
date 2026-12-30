from druks.testing import asgi_client
from test_manifest_apps import granted_accounts as granted_accounts
from test_manifest_apps import load_records, mount_app_files


async def test_the_add_page_uses_the_fields_of_the_row_that_lists_the_posts(
    manifests, granted_accounts, druks_db
):
    app_file = """
navigation: [Campaign, Post]
records:
  - name: Campaign
    fields:
      - {name: code, type: slug, key: true}
      - {name: posts, type: Post, many: true}
      - {name: pages, type: facebook_pages, many: true}
      - {name: body, type: markdown}
  - name: Post
    fields:
      - {name: code, type: slug, key: true}
      - {name: copies, type: Copy, many: true}
      - {name: pages, type: facebook_pages, many: true}
      - {name: profiles, type: instagram, many: true}
      - {name: body, type: markdown}
      - {name: clip, type: file}
      - {name: poster, type: file}
      - {name: planned_at, type: time}
  - name: Copy
    fields:
      - {name: code, type: slug, key: true}
      - {name: page, type: facebook_pages}
      - {name: profile, type: instagram}
      - {name: body, type: markdown}
      - {name: clip, type: file}
      - {name: poster, type: file}
      - {name: planned_at, type: time}
      - {name: approval, type: approval, of: [body, planned_at]}
workflows:
  - name: plan
    record: Campaign
    runs: {onRecordAdd: true}
    inputs: [{name: pages}, {name: body}]
    steps: [{name: plan, run: "true"}]
  - name: prepare
    record: Post
    runs: {onRecordAdd: true}
    inputs:
      - {name: body}
      - {name: clip}
      - {name: poster}
      - {name: pages}
      - {name: profiles}
      - {name: planned_at}
    steps: [{name: prepare, run: "true"}]
  - name: publish
    record: Copy
    steps:
      - name: on_instagram
        call: instagram.publish_post
        with:
          account: "{{ record.profile }}"
          text: "{{ record.body }}"
          file: "{{ record.clip }}"
          cover: "{{ record.poster }}"
      - name: on_facebook
        call: facebook_pages.publish_post
        with:
          account: "{{ record.page }}"
          text: "{{ record.body }}"
"""
    await load_records(manifests, druks_db, "planned_posts", app_file)
    async with asgi_client(mount_app_files()) as client:
        post = (await client.get("/api/planned_posts/pages/post/add")).json()
        campaign = await client.get("/api/planned_posts/pages/campaign/add")

    assert post["postFields"] == [
        {
            "network": "facebook",
            "account": "pages",
            "text": "body",
            "file": None,
            "cover": None,
            "time": "planned_at",
        },
        {
            "network": "instagram",
            "account": "profiles",
            "text": "body",
            "file": "clip",
            "cover": "poster",
            "time": "planned_at",
        },
    ]
    assert "postFields" not in campaign.raise_for_status().json()


async def test_a_short_form_for_a_post_keeps_its_page(manifests, granted_accounts, druks_db):
    app_file = """
records:
  - name: Notice
    fields:
      - {name: code, type: slug, key: true}
      - {name: page, type: facebook_pages}
      - {name: message, type: text}
      - {name: picture, type: file}
      - {name: other_page, type: facebook_pages}
      - {name: summary, type: text}
workflows:
  - name: publish
    record: Notice
    runs: {onRecordAdd: true}
    inputs: [{name: page}, {name: message}, {name: other_page}]
    steps:
      - name: send
        call: facebook_pages.publish_post
        with:
          account: "{{ record.page }}"
          text: "{{ record.message }}"
          file: "{{ record.picture }}"
      - name: send_summary
        call: facebook_pages.publish_post
        with:
          account: "{{ record.other_page }}"
          text: "{{ record.summary }}"
"""
    await load_records(manifests, druks_db, "short_posts", app_file)
    async with asgi_client(mount_app_files()) as client:
        listing = (await client.get("/api/short_posts/pages/notice")).json()
        page = (await client.get("/api/short_posts/pages/notice/add")).json()

    assert listing["controls"][0]["page"] == "add:notice"
    [post] = page["postFields"]
    assert (post["network"], post["account"], post["text"]) == ("facebook", "page", "message")
    assert not post["file"]
