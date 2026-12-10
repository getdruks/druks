from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel


class Schema(BaseModel):
    # What the API answers with. Output only: a request body takes alias= for
    # input and does not inherit this.
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class InstructionOutput(BaseModel):
    """Base for an instruction's structured output contract: the model that an
    ``Instruction`` declares as its ``contract``. On a Codex model, the harness sends the
    schema of the model to OpenAI's strict structured-output validator. That validator
    requires every object node to set ``additionalProperties: false``. It also requires
    each node to list every property in ``required``.

    ``extra="forbid"`` gives the first. A model that declares every field without a
    default gives the second. Its optional fields are then required but nullable, as
    ``X | None``. A field with a default fails with a 400 at runtime."""

    model_config = ConfigDict(extra="forbid")

    def to_result(self):
        """What the caller receives from an agent call: by default, the validated output
        itself. Override it to map the strict output to a looser domain type. That type
        keeps the output contract out of durable records. The call applies it. No caller
        calls it."""
        return self

    def to_artifact(self) -> dict[str, str]:
        """The output of the call that Druks shows, as ``{kind, title, content}``. Druks
        saves it after the call. It is empty unless the contract makes a document to
        review."""
        return {}

    def to_event(self) -> dict[str, str]:
        """Return a topic and an optional summary to record with the saved artifact. An
        empty dict records nothing."""
        return {}


__all__ = ["InstructionOutput", "Schema"]
