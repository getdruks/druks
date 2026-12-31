"""The calls that the steps of an App file make for an account, and what each call sends."""

import inspect
from datetime import UTC

import jinja2
from jinja2 import nodes

from druks import registry, ui
from druks.files import File
from druks.prompts.resolver import TemplateTime
from druks.services.client import ServiceClient

from . import constants, spec, steps
from .check import list_templates


def list_account_calls(
    record: spec.Record, workflows: list[spec.AppWorkflow], records: dict[str, spec.Record]
) -> list[dict]:
    """The calls that a step makes for an account, on a row of ``record`` or on a row that
    it lists and that links to it, such as the row of each account of a post. A call is
    for an account when one value of its ``with`` only reads a field that holds an account
    of the service.

    Each call gives ``call``, ``account``, the field of its row that holds the account,
    and ``arguments``, its other ``with`` values. ``fields`` gives the fields of
    ``record`` that each argument reads, and ``accounts`` the fields of ``record`` that
    hold the accounts of the service. A call on a listed row also gives ``list``, the
    field of ``record`` that lists the row, and ``link``, the field of the row that links
    to ``record``."""
    calls = []
    for workflow in workflows:
        called = records.get(workflow.record)
        listing = called and record.find_list_of(called)
        link = None
        if listing:
            link = next(
                (
                    field.name
                    for field in called.fields
                    if field.type == record.name and not field.many
                ),
                None,
            )
        if called is not record and not link:
            continue
        for step in workflow.steps:
            if not step.call:
                continue
            slug = step.call.partition(".")[0]
            account_fields = {
                name: field
                for name, value in step.arguments.items()
                if (field := called.fields_by_name.get(get_read_field(value)))
                and field.type == slug
            }
            if not account_fields:
                continue
            argument, account = next(iter(account_fields.items()))
            arguments = {name: value for name, value in step.arguments.items() if name != argument}
            accounts = [account]
            if link:
                accounts = [field for field in record.fields if field.type == slug]
            calls.append(
                {
                    "call": step.call,
                    "account": account.name,
                    "arguments": arguments,
                    "fields": {
                        name: [
                            field
                            for field in list_read_fields(value, link)
                            if field in record.fields_by_name
                        ]
                        for name, value in arguments.items()
                    },
                    "accounts": accounts,
                    "list": listing.name if link else None,
                    "link": link,
                }
            )
    return calls


def get_read_field(value) -> str | None:
    """The field that ``value`` reads as ``{{ record.<field> }}``, when it is only that read."""
    if type(value) is str:
        root, path = spec.split_read(jinja2.Environment().parse(value))
        if root == "record" and len(path) == 1:
            return path[0]


def list_read_fields(value, link: str | None) -> list[str]:
    """The fields that ``value``, a value of ``with``, reads as ``record.<field>``. With
    ``link``, the fields that it reads from the row of that link, as
    ``record.<link>.<field>``."""
    through = [link] if link else []
    fields = []
    for _, text in list_templates(value, ""):
        for read in jinja2.Environment().parse(text).find_all((nodes.Getattr, nodes.Getitem)):
            root, path = spec.split_read(read)
            if root == "record" and path[:-1] == through:
                fields.append(path[-1])
    return list(dict.fromkeys(fields))


def get_client_type(call: str) -> type[ServiceClient] | None:
    """The client that makes ``call``, ``<service>.<call>``. A service that is off has none."""
    service = registry.service_registry.get(call.partition(".")[0])
    if service:
        return inspect.signature(service.get_client, eval_str=True).return_annotation


async def fill_account_calls(calls: list[dict], values: dict) -> list[dict]:
    """What each call of ``calls`` sends for the row with ``values``, its fields as
    ``steps.read_record`` gives them. Each one gives ``call``, ``account``, the ID of its
    account, ``arguments``, the value of each other argument, and ``fields`` as
    ``list_account_calls`` gives it. A file is a ``ui.FileSummary``. An argument that its
    template cannot fill is empty, because a form can hold half of the values.

    A call on a listed row sends once for each row of the list that has an account. A row
    that lists none yet sends once for each account that the row itself holds, because a
    workflow makes one row for each account after the add. A call of a service that is off
    sends nothing, because its step cannot run."""
    now = TemplateTime.now(UTC)
    filled = []
    for call in calls:
        client = get_client_type(call["call"])
        if not client:
            continue
        method = getattr(client, call["call"].partition(".")[2])
        parameters = inspect.signature(method, eval_str=True).parameters
        rows = [values]
        if call["list"]:
            listed = values.get(call["list"])
            if not listed:
                listed = []
                for field in call["accounts"]:
                    held = values.get(field.name)
                    ids = (held or []) if field.many else [held]
                    listed += [{call["account"]: account} for account in ids]
            rows = [row | {call["link"]: values} for row in listed]
        for row in rows:
            if not row.get(call["account"]):
                continue
            given = {"record": row, "workflow": {}, "now": now}
            arguments = {}
            for name, value in call["arguments"].items():
                annotation = parameters[name].annotation
                try:
                    argument = await steps.fill_argument(value, given, annotation=annotation)
                except constants.TEMPLATE_ERRORS:
                    argument = None
                if not steps.has_value(argument):
                    argument = None
                elif annotation in (File, File | None):
                    argument = ui.FileSummary.model_validate(argument)
                arguments[name] = argument
            filled.append(
                {
                    "call": call["call"],
                    "account": row[call["account"]],
                    "arguments": arguments,
                    "fields": call["fields"],
                }
            )
    return filled


async def check_account_calls(calls: list[dict], values: dict) -> None:
    """Refuse what a call of ``calls`` cannot send for the row with ``values``. The client
    of the call refuses it in ``check_arguments``, with the error of its service."""
    for sent in await fill_account_calls(calls, values):
        client = get_client_type(sent["call"])
        client.check_arguments(sent["call"].partition(".")[2], sent["arguments"])
