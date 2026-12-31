from importlib import import_module
from unittest.mock import AsyncMock

from druks import ui
from druks.registry import get_workflow
from druks.testing import asgi_client
from sqlalchemy import select
from test_manifest_apps import add_row, load_records, mount_app_files, store_file
from test_manifest_apps import granted_accounts as granted_accounts

POSTS = """
navigation: [Campaign, Post]
records:
  - name: Campaign
    fields:
      - {name: code, type: slug, key: true}
      - {name: posts, type: Post, many: true}
      - {name: pages, type: facebook_pages, many: true}
  - name: Post
    fields:
      - {name: code, type: slug, key: true}
      - {name: pages, type: facebook_pages, many: true, editable: true}
      - {name: profiles, type: instagram, many: true, editable: true}
      - {name: body, type: markdown, editable: true}
      - {name: caption, type: markdown, editable: true}
      - {name: clip, type: file, editable: true}
      - {name: poster, type: file, editable: true}
      - {name: placements, type: Placement, many: true}
      - {name: approval, type: approval, of: [body, caption, clip, poster]}
  - name: Placement
    fields:
      - {name: code, type: slug, key: true}
      - {name: post, type: Post}
      - {name: page, type: facebook_pages}
      - {name: profile, type: instagram}
workflows:
  - name: plan
    record: Campaign
    runs: {onRecordAdd: true}
    inputs: [{name: pages}]
    steps: [{name: plan, run: "true"}]
  - name: prepare
    record: Post
    runs: {onRecordAdd: true}
    inputs:
      - {name: pages, optional: true}
      - {name: profiles, optional: true}
      - {name: body}
      - {name: caption, optional: true}
      - {name: clip, optional: true}
      - {name: poster, optional: true}
    steps: [{name: prepare, run: "true"}]
  - name: publish
    record: Placement
    steps:
      - name: on_facebook
        call: facebook_pages.publish_post
        with:
          account: "{{ record.page }}"
          text: "{{ record.post.body }} #{{ record.code }}"
          file: "{{ record.post.clip }}"
          cover: "{{ record.post.poster }}"
      - name: on_instagram
        call: instagram.publish_post
        with:
          account: "{{ record.profile }}"
          text: "{{ record.post.caption or record.post.body }}"
          file: "{{ record.post.clip }}"
          cover: "{{ record.post.poster }}"
"""

FILES = {"file": ["clip"], "cover": ["poster"]}
WEBP_REFUSAL = (
    "The file has type 'image/webp'. Give Instagram a picture (image/jpeg) or a video (MP4 or MOV)."
)


async def test_the_add_page_names_the_calls_of_the_rows_that_the_record_lists(
    manifests, granted_accounts, druks_db
):
    await load_records(manifests, druks_db, "planned_posts", POSTS)
    async with asgi_client(mount_app_files()) as client:
        post = await client.get("/api/planned_posts/pages/post/add")
        campaign = await client.get("/api/planned_posts/pages/campaign")

    assert post.raise_for_status().json()["accountCalls"] == {
        "operation": "preview_add_post",
        "arguments": {},
        "calls": ["facebook_pages.publish_post", "instagram.publish_post"],
    }
    # A campaign lists posts, and no step calls for an account of a post itself.
    [add] = campaign.raise_for_status().json()["controls"]
    assert add["operation"] == "add_campaign"


async def test_a_short_form_with_a_call_for_its_own_account_keeps_its_page(
    manifests, granted_accounts, druks_db
):
    app_file = """
records:
  - name: Notice
    fields:
      - {name: code, type: slug, key: true}
      - {name: page, type: facebook_pages}
      - {name: message, type: text}
workflows:
  - name: publish
    record: Notice
    runs: {onRecordAdd: true}
    inputs: [{name: page}, {name: message}]
    steps:
      - name: send
        call: facebook_pages.publish_post
        with:
          account: "{{ record.page }}"
          text: "{{ record.message }}"
"""
    await load_records(manifests, druks_db, "short_posts", app_file)
    notice = {"code": "open", "page": "102", "message": "Open today"}
    async with asgi_client(mount_app_files()) as client:
        listing = (await client.get("/api/short_posts/pages/notice")).json()
        posts = await client.post("/api/short_posts/actions/records/notice/preview", json=notice)

    assert listing["controls"][0]["page"] == "add:notice"
    assert posts.json() == [
        {
            "call": "facebook_pages.publish_post",
            "account": "South",
            "values": {"text": "Open today"},
            "fields": {"text": ["message"]},
        }
    ]


async def test_the_add_preview_fills_one_post_for_each_account_of_the_form(
    manifests, granted_accounts, druks_db
):
    records = await load_records(manifests, druks_db, "form_posts", POSTS)
    form = {"pages": ["101"], "profiles": ["201", "202"], "body": "Open **today**", "caption": ""}
    async with asgi_client(mount_app_files()) as client:
        posts = await client.post("/api/form_posts/actions/records/post/preview", json=form)
        no_account = await client.post(
            "/api/form_posts/actions/records/post/preview", json={"body": "Open"}
        )

    empty = {"file": None, "cover": None}
    instagram = {
        "call": "instagram.publish_post",
        "values": {"text": "Open **today**", **empty},
        "fields": {"text": ["caption", "body"], **FILES},
    }
    # The row of an account has no key before the add, so the tag is empty.
    assert posts.json() == [
        {
            "call": "facebook_pages.publish_post",
            "account": "North",
            "values": {"text": "Open **today** #", **empty},
            "fields": {"text": ["body"], **FILES},
        },
        {**instagram, "account": "studio"},
        {**instagram, "account": "garden"},
    ]
    assert no_account.json() == []
    assert not await druks_db.scalar(select(records.Post))


async def test_the_add_preview_reads_the_row_that_a_link_of_the_form_names(
    manifests, granted_accounts, druks_db
):
    app_file = """
records:
  - name: Shop
    fields:
      - {name: code, type: slug, key: true}
      - {name: city, type: text}
  - name: Notice
    fields:
      - {name: code, type: slug, key: true}
      - {name: shop, type: Shop}
      - {name: page, type: facebook_pages}
      - {name: message, type: text}
workflows:
  - name: publish
    record: Notice
    runs: {onRecordAdd: true}
    inputs: [{name: shop}, {name: page}, {name: message}]
    steps:
      - name: send
        call: facebook_pages.publish_post
        with:
          account: "{{ record.page }}"
          text: "{{ record.shop.city }}: {{ record.message }}"
"""
    records = await load_records(manifests, druks_db, "shop_posts", app_file)
    await add_row(druks_db, records.Shop, {"code": "north", "city": "Lisbon"})
    notice = {"code": "open", "shop": "north", "page": "102", "message": "Open today"}
    async with asgi_client(mount_app_files()) as client:
        posts = await client.post("/api/shop_posts/actions/records/notice/preview", json=notice)

    assert [each["values"] for each in posts.json()] == [{"text": "Lisbon: Open today"}]


async def test_a_service_that_is_off_leaves_the_posts_of_the_other_service(
    manifests, granted_accounts, druks_db, monkeypatch
):
    await load_records(manifests, druks_db, "off_posts", POSTS)
    start = AsyncMock(return_value="run-1")
    monkeypatch.setattr(get_workflow("off_posts.prepare"), "start", start)
    instagram = import_module("druks.services.instagram").Instagram
    monkeypatch.setattr(instagram, "is_enabled", classmethod(lambda cls: False))
    draft = {"code": "shop", "pages": ["101"], "body": "Open"}
    path = "/api/off_posts/actions/records/post"
    async with asgi_client(mount_app_files()) as client:
        posts = await client.post(f"{path}/preview", json=draft)
        added = await client.post(f"{path}/add", json=draft)
        edited = await client.patch(f"{path}/{added.json()['id']}/edit", json={"pages": ["102"]})

    assert [each["account"] for each in posts.json()] == ["North"]
    assert (added.status_code, edited.status_code) == (201, 200)


async def test_the_row_preview_fills_the_post_of_each_listed_row_with_the_edited_text(
    manifests, granted_accounts, druks_db
):
    records = await load_records(manifests, druks_db, "row_posts", POSTS)
    video = await store_file("row_posts", "shop.mp4", "video/mp4")
    post = await add_row(
        druks_db, records.Post, {"code": "shop", "body": "Open", "caption": "Now", "clip": video}
    )
    listed = {"_post_id": post, "post": post}
    await add_row(druks_db, records.Placement, {**listed, "code": "north", "page": "101"})
    await add_row(druks_db, records.Placement, {**listed, "code": "studio", "profile": "201"})
    path = f"/api/row_posts/actions/records/post/{post}/preview"
    async with asgi_client(mount_app_files()) as client:
        posts = await client.post(path, json={"body": "Open today"})
        # Only a text that a person can change in a question is an edit.
        refused = await client.post(path, json={"placements": "north"})

    assert refused.status_code == 422
    clip = ui.FileSummary.model_validate(video).model_dump(by_alias=True)
    assert [(each["account"], each["values"]) for each in posts.json()] == [
        ("North", {"text": "Open today #north", "file": clip, "cover": None}),
        ("studio", {"text": "Now", "file": clip, "cover": None}),
    ]
    assert (await druks_db.get(records.Post, post)).read_value("body") == "Open"


async def test_an_add_refuses_a_file_that_the_client_of_a_picked_account_refuses(
    manifests, granted_accounts, druks_db, monkeypatch
):
    records = await load_records(manifests, druks_db, "draft_posts", POSTS)
    start = AsyncMock(return_value="run-1")
    monkeypatch.setattr(get_workflow("draft_posts.prepare"), "start", start)
    picture = await store_file("draft_posts", "shop.webp", "image/webp")
    draft = {"code": "shop", "body": "Open", "clip": picture.id}
    path = "/api/draft_posts/actions/records/post/add"
    async with asgi_client(mount_app_files()) as client:
        refused = await client.post(path, json={**draft, "profiles": ["201"]})
        assert (refused.status_code, refused.json()["detail"]) == (422, WEBP_REFUSAL)
        start.assert_not_awaited()
        assert not await druks_db.scalar(select(records.Post))
        saved = await client.post(path, json=draft)

    assert saved.status_code == 201
    assert (await druks_db.scalar(select(records.Post))).read_value("clip").id == picture.id


async def test_an_edit_checks_a_new_account_and_lets_a_new_text_keep_a_refused_file(
    manifests, granted_accounts, druks_db
):
    records = await load_records(manifests, druks_db, "edit_posts", POSTS)
    picture = await store_file("edit_posts", "shop.webp", "image/webp")
    row = await add_row(druks_db, records.Post, {"code": "shop", "body": "Open", "clip": picture})
    path = f"/api/edit_posts/actions/records/post/{row}/edit"
    async with asgi_client(mount_app_files()) as client:
        refused = await client.patch(path, json={"profiles": ["202"]})
        saved = await client.patch(path, json={"body": "Open today"})

    assert (refused.status_code, refused.json()["detail"]) == (422, WEBP_REFUSAL)
    assert saved.status_code == 200
    post = await druks_db.get(records.Post, row)
    assert not post.read_value("profiles")
    assert post.read_value("body") == "Open today"


async def test_an_edit_refuses_a_cover_that_is_no_picture(manifests, granted_accounts, druks_db):
    records = await load_records(manifests, druks_db, "cover_posts", POSTS)
    video = await store_file("cover_posts", "shop.mp4", "video/mp4")
    row = await add_row(
        druks_db, records.Post, {"code": "shop", "body": "Open", "profiles": ["201"], "clip": video}
    )
    path = f"/api/cover_posts/actions/records/post/{row}/edit"
    async with asgi_client(mount_app_files()) as client:
        refused = await client.patch(path, json={"poster": video.id})

    assert refused.status_code == 422
    assert refused.json()["detail"] == (
        "The cover has type 'video/mp4'. Give Instagram a picture (image/jpeg)."
    )


async def test_an_edit_checks_a_new_file_for_the_accounts_that_only_the_listed_rows_hold(
    manifests, granted_accounts, druks_db
):
    app_file = """
records:
  - name: Reel
    fields:
      - {name: code, type: slug, key: true}
      - {name: clip, type: file, editable: true}
      - {name: slots, type: Slot, many: true}
  - name: Slot
    fields:
      - {name: code, type: slug, key: true}
      - {name: reel, type: Reel}
      - {name: profile, type: instagram}
workflows:
  - name: publish
    record: Slot
    steps:
      - name: on_instagram
        call: instagram.publish_post
        with:
          account: "{{ record.profile }}"
          text: "{{ record.code }}"
          file: "{{ record.reel.clip }}"
"""
    records = await load_records(manifests, druks_db, "slot_posts", app_file)
    picture = await store_file("slot_posts", "shop.webp", "image/webp")
    video = await store_file("slot_posts", "shop.mp4", "video/mp4")
    reel = await add_row(druks_db, records.Reel, {"code": "shop"})
    slot = {"_reel_id": reel, "reel": reel, "code": "studio", "profile": "201"}
    await add_row(druks_db, records.Slot, slot)
    path = f"/api/slot_posts/actions/records/reel/{reel}/edit"
    async with asgi_client(mount_app_files()) as client:
        refused = await client.patch(path, json={"clip": picture.id})
        saved = await client.patch(path, json={"clip": video.id})

    assert (refused.status_code, refused.json()["detail"]) == (422, WEBP_REFUSAL)
    assert saved.status_code == 200
    assert (await druks_db.get(records.Reel, reel)).read_value("clip").id == video.id
