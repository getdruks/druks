import inspect

import jinja2
import pydantic

from druks import registry, ui
from druks.services.meta import MetaAccountsClient

from . import schemas, spec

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
        network = get_network(step.call)
        reads = {name: get_read_field(value, fields) for name, value in step.arguments.items()}
        if network and all(reads.values()):
            posts.append(schemas.PostFields(network=network, time=time, **reads))
    return posts


def get_network(call: str) -> str | None:
    """The network on which ``call`` publishes a post, when it publishes one."""
    slug, _, method = call.partition(".")
    service = registry.service_registry.get(slug)
    if service and method == "publish_post":
        client = inspect.signature(service.get_client, eval_str=True).return_annotation
        if issubclass(client, MetaAccountsClient):
            return client.network


def get_read_field(value: pydantic.JsonValue, fields: dict[str, spec.Field]) -> str | None:
    """The field that ``value`` reads as ``{{ record.<field> }}``, when it is only that read."""
    if type(value) is str:
        root, path = spec.split_read(TEMPLATES.parse(value))
        if root == "record" and len(path) == 1 and path[0] in fields:
            return path[0]


def find_post(posts: list[schemas.PostFields], shown: dict) -> schemas.PostFields | None:
    """The post that a question about the values ``shown`` asks about: the row has its
    account, and the question names each part of it."""
    for post in posts:
        parts = {post.text, post.file, post.cover} - {None}
        if shown.get(post.account) and parts <= shown.keys():
            return post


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
