from unittest.mock import AsyncMock

from druks.registry import get_workflow
from druks.testing import asgi_client
from sqlalchemy import select
from test_manifest_apps import add_row, load_records, mount_app_files, store_file
from test_manifest_apps import granted_accounts as granted_accounts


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


POST_MEDIA = """
records:
  - name: Draft
    fields:
      - {name: code, type: slug, key: true}
      - {name: copies, type: Copy, many: true}
      - {name: profiles, type: instagram, many: true}
      - {name: body, type: markdown}
      - {name: asset, type: file}
  - name: Copy
    fields:
      - {name: code, type: slug, key: true}
      - {name: profile, type: instagram, editable: true}
      - {name: body, type: markdown, editable: true}
      - {name: asset, type: file, editable: true}
      - {name: poster, type: file, editable: true}
workflows:
  - name: prepare
    record: Draft
    runs: {onRecordAdd: true}
    inputs: [{name: profiles, optional: true}, {name: body}, {name: asset}]
    steps: [{name: prepare, run: "true"}]
  - name: publish
    record: Copy
    steps:
      - name: publish
        call: instagram.publish_post
        with:
          account: "{{ record.profile }}"
          text: "{{ record.body }}"
          file: "{{ record.asset }}"
          cover: "{{ record.poster }}"
"""


async def test_an_add_checks_the_file_only_for_selected_accounts(
    manifests, granted_accounts, druks_db, monkeypatch
):
    records = await load_records(manifests, druks_db, "draft_posts", POST_MEDIA)
    start = AsyncMock(return_value="run-1")
    monkeypatch.setattr(get_workflow("draft_posts.prepare"), "start", start)
    picture = await store_file("draft_posts", "shop.webp", "image/webp")
    draft = {"code": "shop", "body": "Open", "asset": picture.id}
    path = "/api/draft_posts/actions/records/draft/add"
    async with asgi_client(mount_app_files()) as client:
        refused = await client.post(path, json={**draft, "profiles": ["201", "202"]})
        assert refused.status_code == 422
        assert refused.json()["detail"] == [
            {
                "loc": ["body", "asset"],
                "msg": "The file has type 'image/webp'. Give Instagram a picture "
                "(image/jpeg) or a video (MP4 or MOV).",
            }
        ]
        start.assert_not_awaited()
        assert not await druks_db.scalar(select(records.Draft))
        saved = await client.post(path, json=draft)

    assert saved.status_code == 201
    assert (await druks_db.scalar(select(records.Draft))).read_value("asset").id == picture.id


async def test_an_account_change_checks_the_stored_file_but_a_text_change_keeps_it(
    manifests, granted_accounts, druks_db
):
    records = await load_records(manifests, druks_db, "edit_posts", POST_MEDIA)
    picture = await store_file("edit_posts", "shop.webp", "image/webp")
    row = await add_row(
        druks_db, records.Copy, {"code": "shop", "profile": "201", "asset": picture}
    )
    path = f"/api/edit_posts/actions/records/copy/{row}/edit"
    async with asgi_client(mount_app_files()) as client:
        refused = await client.patch(path, json={"profile": "202"})
        saved = await client.patch(path, json={"body": "Open today"})

    assert refused.status_code == 422
    assert refused.json()["detail"][0]["loc"] == ["body", "asset"]
    assert saved.status_code == 200
    copy = await druks_db.get(records.Copy, row)
    assert (copy.read_value("profile"), copy.read_value("body")) == ("201", "Open today")


async def test_an_edit_marks_the_cover_when_a_picture_replaces_the_video(
    manifests, granted_accounts, druks_db
):
    records = await load_records(manifests, druks_db, "cover_posts", POST_MEDIA)
    video = await store_file("cover_posts", "shop.mp4", "video/mp4")
    picture = await store_file("cover_posts", "shop.jpg", "image/jpeg")
    row = await add_row(
        druks_db,
        records.Copy,
        {"code": "shop", "profile": "201", "asset": video, "poster": picture},
    )
    path = f"/api/cover_posts/actions/records/copy/{row}/edit"
    async with asgi_client(mount_app_files()) as client:
        refused = await client.patch(path, json={"asset": picture.id})
        saved = await client.patch(path, json={"asset": None, "poster": None})

    assert refused.status_code == 422
    assert refused.json()["detail"] == [
        {
            "loc": ["body", "poster"],
            "msg": "Only a video takes a cover. Give a video or omit the cover.",
        }
    ]
    assert saved.status_code == 200
