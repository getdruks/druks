from pydantic import field_validator

from druks.schemas import InstructionOutput


class AnswerOutput(InstructionOutput):
    # What an agent returns for a task that a person gave in a chat. When the agent could
    # not do the task, ``is_done`` is false and ``answer`` gives the reason. ``summary`` is
    # the line that a list of runs shows. ``has_report`` says whether the person should get a
    # message about the run, when a schedule started it.
    answer: str
    summary: str
    is_done: bool
    has_report: bool


class AgentDraftOutput(InstructionOutput):
    # An agent that a person describes, as the agent editor fills it in.
    name: str
    description: str
    instructions: str
    skills: list[str]
    services: list[str]
    harness: str
    model: str
    is_private: bool

    @field_validator("name")
    @classmethod
    def check_name(cls, name: str) -> str:
        if not name.strip():
            raise ValueError("Give the agent a name.")
        return name


class ImprovedInstructionsOutput(InstructionOutput):
    # An agent's instructions, rewritten.
    instructions: str

    def to_result(self) -> str:
        return self.instructions


class LessonProposalOutput(InstructionOutput):
    # At most one change to a saved agent's lessons: the rule with one clause of why, and
    # the ids of the accepted lessons that it replaces. An empty ``text`` changes nothing.
    text: str
    replaces: list[str]
