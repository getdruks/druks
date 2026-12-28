---
title: "Declare app settings"
---

Add a nested `Settings` class to the app. Inherit from `AppSettings` and use `clean()` to check related fields.

```python
from typing import Literal

from pydantic import Field

from druks.apps import App, AppSettings, Secret

class NightWatch(App):
    name = "night_watch"

    class Settings(AppSettings):
        provider: Literal["none", "acme"] = "none"
        service_token: Secret = Field(
            json_schema_extra={"section": "Acme", "visible_when": {"provider": ["acme"]}},
        )
        webhook_secret: Secret = Field(
            title="Webhook secret",
            json_schema_extra={"section": "Acme", "visible_when": {"provider": ["acme"]}},
        )

        def clean(self) -> dict[str, str]:
            if self.service_token and not self.webhook_secret:
                return {"webhook_secret": "The service token needs a webhook secret. Enter one."}
            return {}
```

Supported display shapes are scalar values, `Literal` choices, and
`SecretStr`, including optional forms. Druks rejects nested Pydantic models.
It redacts secret values and submitted validation errors. Declare a secret
field as `Secret`.

## Secrets

A deployment can also set a `Secret` field from a file in `DRUKS_SECRETS_DIR`
named `apps.<app>.<field>`. The file's value replaces the stored one. The form
shows the field as **Managed by configuration**. Your app needs no change to
support it. `await NightWatch.settings()` returns the file's value. See
[Secret files](/operate/secrets).

## Fixed choices

A `Literal` field can give each value a label and description through
`json_schema_extra`. `choice_details` maps each value to its `label` and `help`.
Druks rejects a key outside the declared choices when it loads the declaration.
The form shows only the selected value's help and saves the original value:

```python
review: Literal["human", "automatic"] = Field(
    default="human",
    title="Review policy",
    json_schema_extra={
        "choice_details": {
            "human": {"label": "Human review", "help": "Wait for your approval."},
            "automatic": {"label": "Automatic review", "help": "Continue after the automated checks pass."},
        },
    },
)
```

## Dynamic choices

A `str` field can take its choices from a live source, such as a connected
service. Declare it as `Annotated[str, Choices(source)]`, with `Choices` from
`druks.apps`. The async source returns dicts with `value` and `label` strings.
An optional `group` string puts choices under a group heading.

Druks calls each source once for each choices request and shows these fields as
searchable selects.
The select starts with an empty choice. It marks a stored or edited value that
the source no longer lists under **Unavailable choices**. When the source returns
no choices, the field stays a text box.

```python
from typing import Annotated

from pydantic import Field

from druks.apps import AppSettings, Choices

async def list_board_choices() -> list[dict[str, str]]:
    return [
        {"value": "ops", "label": "Operations board", "group": "Boards"},
        {"value": "dev", "label": "Development board", "group": "Boards"},
    ]

class Settings(AppSettings):
    board: Annotated[str, Choices(list_board_choices)] = Field(default="ops", title="Board")
```

## Display and validation

An unset `Secret` field is an empty, false `SecretStr`.
`if self.service_token:` reads its state without a guard for
`.get_secret_value()`. A multiline secret, such as a PEM private key, can use
`json_schema_extra={"multiline": True}`. The settings form shows a textarea and
keeps newlines. Storage, redaction, and write-only behavior do not change.

`section` is a plain heading that Druks renders in first-declaration order, with
unsectioned fields first. `visible_when` takes one same-model `{field: [values]}`
condition. The field shows when its controller holds one of the values. The
controller must be non-secret and unconditional. A `Literal` controller
requires declared members.

Hidden fields keep their stored values. Read the resolved model with
`await NightWatch.settings()`. The settings form runs `clean()` against the
resolved settings after the proposed edits and rejects an incoherent save.
`druks doctor` runs the same method over stored settings, so that rows from
older releases or manual database edits remain visible.

An app can add precondition checks through `checks`. These checks supplement
settings validation. Return `druks.doctor.CheckResult`. Druks namespaces the
result. It converts an exception or malformed result into an error. The later
checks still run.

## Workflow settings

A workflow can declare its own settings in a nested Pydantic `BaseModel`. In this example, your app supplies `scanner.scan_batch`. The `load_settings` step keeps the values from the first read.

```python
from pydantic import BaseModel, Field

from druks.workflows import Workflow, step

class ScanBatch(Workflow):
    class Settings(BaseModel):
        batch_size: int = Field(default=20, ge=1, le=100)

    async def run_multistep(self) -> None:
        settings = await self.load_settings()
        await self.scan(settings.batch_size)

    @step
    async def load_settings(self) -> "ScanBatch.Settings":
        return await self.settings()

    @step
    async def scan(self, batch_size: int) -> None:
        await scanner.scan_batch(batch_size)
```

A read of the settings inside a step checkpoints them for replay. A direct read
from replayed orchestration lets later edits change a run that is in progress.
