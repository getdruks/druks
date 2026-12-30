import inspect
from collections.abc import Sequence

import jinja2
import pydantic

from druks import registry, ui
from druks.services.meta import MetaAccountsClient

from . import schemas, spec
from .datastructures import BodyEntry

# A step sends the final newline of a value too.
TEMPLATES = jinja2.Environment(keep_trailing_newline=True)


def list_posts(record: spec.Record, workflows: list[spec.AppWorkflow]) -> list[schemas.PostFields]:
    """The posts that a step publishes from the fields of a row of ``record``. A step gives a
    post only when each value of its ``with`` is one plain read of a field, because a wrong
    preview is worse than none."""
    fields = record.fields_by_name
    covered = {name for field in record.fields for name in field.covers}
    times = [name for name in covered if fields[name].type == "time" and not fields[name].many]
    time = times[0] if len(times) == 1 else None
    steps = [
        step
        for workflow in workflows
        if workflow.record == record.name
        for step in workflow.steps
        if step.call
    ]
    posts = []
    for step in steps:
        client = get_post_client(step.call)
        reads = {name: get_read_field(value, fields) for name, value in step.arguments.items()}
        if client and all(reads.values()):
            posts.append(schemas.PostFields(client=client, time=time, **reads))
    return posts


def list_row_posts(
    record: spec.Record,
    manifest: spec.App,
    records: dict[str, spec.Record],
    entries: Sequence[BodyEntry | spec.Field],
) -> list[schemas.PostFields]:
    """The post that each account field of ``record`` in ``entries`` becomes. The row goes
    out itself, or it lists the rows that go out, such as one for each account. A listed row
    takes its account from the field of the same service, and its other parts from the fields
    of the same names. An add gives its inputs, and an edit all fields, because the row
    already holds the ones that the edit leaves out."""
    fields = record.fields_by_name
    inputs = [fields[entry.name] for entry in entries if entry.name in fields]
    types = {field.name: field.type or "text" for field in inputs if not field.many}
    part_types = {"file": "file", "cover": "file", "time": "time"}
    posts = {}
    for name in [record.name, *manifest.list_listed_subjects(record)]:
        published = records[name]
        for post in list_posts(published, manifest.workflows):
            if types.get(post.text) not in ("text", "markdown"):
                continue
            missing = {
                part: None
                for part, part_type in part_types.items()
                if types.get(getattr(post, part)) != part_type
            }
            service = published.fields_by_name[post.account].type
            accounts = [field.name for field in inputs if field.type == service]
            if published is record:
                accounts = [account for account in accounts if account == post.account]
            for account in accounts:
                posts.setdefault(account, post.model_copy(update={"account": account, **missing}))
    return [posts[field.name] for field in inputs if field.name in posts]


def get_post_client(call: str) -> type[MetaAccountsClient] | None:
    """The client that publishes the post, if ``call`` publishes one."""
    slug, _, method = call.partition(".")
    service = registry.service_registry.get(slug)
    if service and method == "publish_post":
        client = inspect.signature(service.get_client, eval_str=True).return_annotation
        if issubclass(client, MetaAccountsClient):
            return client


def get_read_field(value: pydantic.JsonValue, fields: dict[str, spec.Field]) -> str | None:
    """The field that ``value`` reads as ``{{ record.<field> }}``, when it is only that read."""
    if type(value) is str:
        root, path = spec.split_read(TEMPLATES.parse(value))
        if root == "record" and len(path) == 1 and path[0] in fields:
            return path[0]


def list_shown_posts(posts: list[schemas.PostFields], shown: dict) -> list[schemas.PostFields]:
    """The posts that a question about the values ``shown`` asks about: the row has the
    account of each one, and the question names each part of it."""
    return [
        post
        for post in posts
        if shown.get(post.account) and {post.text, post.file, post.cover} - {None} <= shown.keys()
    ]


def get_preview(post: schemas.PostFields, account_name: str, shown: dict, context: list) -> dict:
    """What the shell draws for ``post``, with the keys in the case of the rest of the
    question. ``context`` is the part of the question that the drawing does not show."""
    file = shown.get(post.file)
    cover = shown.get(post.cover)
    return {
        "network": post.network,
        "account": account_name,
        "time": shown.get(post.time),
        "text_field": post.text,
        "text": str(shown[post.text] or ""),
        "file": ui.FileSummary.model_validate(file) if file else None,
        "cover": ui.FileSummary.model_validate(cover) if cover else None,
        "context": context,
    }
