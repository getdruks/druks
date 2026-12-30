import inspect
from collections.abc import Sequence

import jinja2
import pydantic
from pydantic_core import to_jsonable_python

from druks import registry, ui
from druks.files import File

from . import python_types, schemas, spec
from .contracts import StoredFile
from .datastructures import BodyEntry

# A step sends the final newline of a value too.
TEMPLATES = jinja2.Environment(keep_trailing_newline=True)


def list_account_calls(
    record: spec.Record, workflows: list[spec.AppWorkflow]
) -> list[schemas.AccountCall]:
    """The calls that a step makes for an account that a row of ``record`` holds. A step
    gives one only when each value of its ``with`` is one plain read of a field. The fields
    then hold exactly what the call sends."""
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
    calls = []
    for step in steps:
        slug = step.call.partition(".")[0]
        reads = {name: get_read_field(value, fields) for name, value in step.arguments.items()}
        accounts = [name for name, field in reads.items() if field and fields[field].type == slug]
        if accounts and all(reads.values()):
            file_types = get_file_types(step.call)
            account = reads.pop(accounts[0])
            calls.append(
                schemas.AccountCall(
                    call=step.call,
                    account=account,
                    fields=reads,
                    time=time,
                    file_types={
                        field: file_types[name]
                        for name, field in reads.items()
                        if name in file_types
                    },
                )
            )
    return calls


def list_form_calls(
    record: spec.Record,
    manifest: spec.App,
    records: dict[str, spec.Record],
    entries: Sequence[BodyEntry | spec.Field],
) -> list[schemas.AccountCall]:
    """The calls for each account field of ``record`` in ``entries``. A step calls for the
    row itself, or for the rows that it lists, such as one for each account. A listed row
    takes its account from the field of the same service, and its other values from the
    fields of the same name and type. An add gives its inputs, and an edit all fields,
    because the row already holds the ones that the edit leaves out."""
    fields = record.fields_by_name
    inputs = [fields[entry.name] for entry in entries if entry.name in fields]
    calls = {}
    for name in [record.name, *manifest.list_listed_subjects(record)]:
        called = records[name]
        called_fields = called.fields_by_name
        shared = {
            field.name
            for field in inputs
            if field.name in called_fields
            and (field.type, field.many)
            == (called_fields[field.name].type, called_fields[field.name].many)
        }
        for call in list_account_calls(called, manifest.workflows):
            given = {
                "fields": {name: field for name, field in call.fields.items() if field in shared},
                "time": call.time if call.time in shared else None,
                "file_types": {
                    field: types for field, types in call.file_types.items() if field in shared
                },
            }
            service = called_fields[call.account].type
            accounts = [field.name for field in inputs if field.type == service]
            if called is record:
                accounts = [account for account in accounts if account == call.account]
            for account in accounts:
                calls.setdefault(
                    (account, call.call), call.model_copy(update={**given, "account": account})
                )
    return [call for field in inputs for call in calls.values() if call.account == field.name]


def get_file_types(call: str) -> dict[str, tuple[str, ...]]:
    """The content types that each file argument of ``call`` takes, or nothing when it takes
    each type. A client gives them on the argument, as in ``Annotated[File, "image/jpeg"]``."""
    slug, _, method = call.partition(".")
    service = registry.service_registry.get(slug)
    if not service:
        return {}
    client = inspect.signature(service.get_client, eval_str=True).return_annotation
    parameters = inspect.signature(getattr(client, method), eval_str=True).parameters
    return {
        name: getattr(parameter.annotation, "__metadata__", ())
        for name, parameter in parameters.items()
        if python_types.get_plain_type(parameter.annotation) in (File, File | None)
    }


def get_read_field(value: pydantic.JsonValue, fields: dict[str, spec.Field]) -> str | None:
    """The field that ``value`` reads as ``{{ record.<field> }}``, when it is only that read."""
    if type(value) is str:
        root, path = spec.split_read(TEMPLATES.parse(value))
        if root == "record" and len(path) == 1 and path[0] in fields:
            return path[0]


def get_refused_files(call: schemas.AccountCall, values: dict) -> dict[str, str]:
    """Why ``call`` does not take a file of ``values``, by the name of its field."""
    slug = call.call.partition(".")[0]
    refused = {}
    for field, content_types in call.file_types.items():
        file = values.get(field)
        if file and content_types:
            content_type = StoredFile.model_validate(file).content_type
            if content_type not in content_types:
                service = registry.service_registry.get(slug)
                refused[field] = (
                    f"The file has type '{content_type}'. {service.title} takes "
                    f"{', '.join(content_types)}."
                )
    return refused


def list_shown_calls(calls: list[schemas.AccountCall], shown: dict) -> list[schemas.AccountCall]:
    """The calls that a question about the values ``shown`` asks about: the row has the
    account of each one, and the question names each field that the call sends."""
    return [
        call
        for call in calls
        if shown.get(call.account) and set(call.fields.values()) <= shown.keys()
    ]


def get_shown_call(
    call: schemas.AccountCall, account_name: str, shown: dict, context: list
) -> dict:
    """What the shell needs to draw ``call``: the values that it sends, by argument.
    ``context`` is the part of the question that the call does not send."""
    values = {name: shown[field] for name, field in call.fields.items()}
    for name, field in call.fields.items():
        if field in call.file_types and values[name]:
            values[name] = ui.FileSummary.model_validate(values[name])
    return to_jsonable_python(
        {
            "call": call.call,
            "account": account_name,
            "time": shown.get(call.time),
            "fields": call.fields,
            "values": values,
            "context": context,
        },
        by_alias=True,
    )
