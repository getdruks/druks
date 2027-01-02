import re

import pytest
from druks.files import File
from druks.manifests.check import check_manifests
from druks.manifests.exceptions import ManifestError
from druks.testing import asgi_client
from test_manifest_apps import APP_FILE, add_row, load_records, mount_app_files
from test_manifest_apps import granted_accounts as granted_accounts

POSTS = """
navigation: [Post]
records:
  - name: Post
    fields:
      - {name: code, type: slug, key: true}
      - name: pages
        type: facebook_pages
        many: true
        preview: {text: [body], file: [clip], cover: [poster]}
      - name: profile
        type: instagram
        preview: {text: [caption, body], file: [clip]}
      - {name: body, type: markdown}
      - {name: caption, type: text}
      - {name: clip, type: file}
      - {name: poster, type: file}
      - {name: tags, type: text, many: true}
workflows:
  - name: prepare
    record: Post
    runs: {onRecordAdd: true}
    inputs: [{name: pages}, {name: profile}, {name: body}]
    steps: [{name: prepare, run: "true"}]
"""


async def test_the_add_page_names_the_fields_that_fill_the_drawing_of_each_account(
    manifests, granted_accounts, druks_db
):
    await load_records(manifests, druks_db, "planned_posts", POSTS)
    async with asgi_client(mount_app_files()) as client:
        page = await client.get("/api/apps/planned_posts/pages/post/add")

    assert page.raise_for_status().json()["previews"] == [
        {
            "service": "facebook_pages",
            "field": "pages",
            "inputs": {"text": ["body"], "file": ["clip"], "cover": ["poster"]},
        },
        {
            "service": "instagram",
            "field": "profile",
            "inputs": {"text": ["caption", "body"], "file": ["clip"]},
        },
    ]


async def test_the_post_keeps_the_file_of_each_preview_after_the_question_closes(
    manifests, granted_accounts, druks_db
):
    records = await load_records(manifests, druks_db, "reviewed_posts", POSTS)
    clip = await File.create(
        name="bags.jpg",
        content_type="image/jpeg",
        content=b"photo",
        app="reviewed_posts",
        uploaded_by=None,
    )
    row = await add_row(
        druks_db,
        records.Post,
        {"code": "spring", "pages": ["101", "102"], "profile": "201", "clip": clip},
    )
    async with asgi_client(mount_app_files()) as client:
        page = (
            (await client.get(f"/api/apps/reviewed_posts/pages/post/{row}"))
            .raise_for_status()
            .json()
        )

    first, second = page["drawings"]
    assert first["values"]["clip"] == second["values"]["clip"]
    assert first["values"]["clip"]["url"] == f"/api/files/{clip.id}"


NOTICES = """
records:
  - name: Notice
    fields:
      - {name: code, type: slug, key: true}
      - {name: page, type: facebook_pages, preview: {text: [message]}}
      - {name: message, type: text}
workflows:
  - name: publish
    record: Notice
    runs: {onRecordAdd: true}
    inputs: [{name: page}, {name: message}]
    steps: [{name: publish, run: "true"}]
"""


async def test_a_short_add_form_keeps_its_page_when_the_shell_draws_its_accounts(
    manifests, granted_accounts, druks_db
):
    await load_records(manifests, druks_db, "drawn_notices", NOTICES)
    async with asgi_client(mount_app_files()) as client:
        listing = (await client.get("/api/apps/drawn_notices/pages/notice")).json()

    # Without ``preview``, a form of an account and a text opens in a dialog on the list.
    assert not listing["controls"]
    section = listing["blocks"][-1]
    [empty] = section["blocks"]
    assert empty["block"] == "empty_state"
    assert empty["controls"][0]["page"] == "add:notice"


async def test_an_add_form_without_the_account_opens_in_a_dialog(
    manifests, granted_accounts, druks_db
):
    notices = NOTICES.replace("{name: page}, {name: message}", "{name: message}")
    await load_records(manifests, druks_db, "plain_notices", notices)
    async with asgi_client(mount_app_files()) as client:
        listing = (await client.get("/api/apps/plain_notices/pages/notice")).json()

    # The empty list offers the add. Its button holds the fields, so it opens no page.
    [empty] = listing["blocks"][-1]["blocks"]
    assert empty["controls"][0]["operation"] == "add_notice"


@pytest.mark.parametrize(
    ("field", "problem"),
    [
        (
            "{name: note, type: markdown, preview: {text: [caption]}}",
            "The shell has no drawing of what 'note' holds.",
        ),
        (
            "{name: page, type: facebook_pages, preview: {link: [body]}}",
            "The drawing of 'facebook_pages' takes text, file, cover. Remove 'link'.",
        ),
        (
            "{name: page, type: facebook_pages, preview: {text: [clip]}}",
            "'clip' is no text or markdown field of 'Post'.",
        ),
        (
            "{name: page, type: facebook_pages, preview: {text: [tags]}}",
            "'tags' is no text or markdown field of 'Post'.",
        ),
        (
            "{name: page, type: facebook_pages, preview: {cover: [picture]}}",
            "'picture' is no file field of 'Post'.",
        ),
    ],
)
async def test_the_check_refuses_a_preview_that_the_shell_cannot_draw(
    manifests, granted_accounts, field, problem
):
    tags = "      - {name: tags, type: text, many: true}\n"
    path = manifests / "posts.yaml"
    path.write_text(APP_FILE + POSTS.replace(tags, f"{tags}      - {field}\n"))

    with pytest.raises(ManifestError, match=re.escape(problem)):
        check_manifests([path])
