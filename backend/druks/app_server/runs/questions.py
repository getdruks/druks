"""The answers of the app server to the questions of core about an instruction that core runs: the
prompt, and the meaning of the output."""

from typing import TYPE_CHECKING

from druks.app_server.schemas import OperationQuestion
from druks.durable.exceptions import WorkflowError
from druks.prompts.resolver import get_template_from_text, load_template

if TYPE_CHECKING:
    from druks.workflows import CallCode


async def answer_prompt(code: "CallCode", question: OperationQuestion) -> str:
    """The prompt, from what core says about the sandbox."""
    context = await code.workflow.get_prompt_context(**code.context)
    if code.instruction.prompt_text:
        template = get_template_from_text(code.instruction.prompt_text)
    else:
        template = load_template(code.instruction.prompt, override=question.override)
    workspace = code.workflow.workspace_class(await code.workflow.subject)
    workspace.host = RemoteHost(question.ssh_username)
    return await code.render_with(template, context, workspace, question.paths)


def answer_output(code: "CallCode", question: OperationQuestion) -> dict:
    """What the output of the agent means: the files that core must store first, or else
    the event and the artifact."""
    output, files = code.parse_output(question.output)
    # ast-grep-ignore: rule-2 -- None says that core stored no file yet.
    if files and question.files is None:
        return {"files": [file.path for file in files]}
    for file in files:
        file._hydrate(question.files[file.path])
    event, artifact = code.get_event_and_artifact(output)
    return {"event": event, "artifact": artifact}


class RemoteHost:
    """The sandbox of a call, for the prompt that the app server makes. Only core reaches the
    sandbox itself."""

    def __init__(self, ssh_username: str) -> None:
        self.ssh_username = ssh_username

    def __getattr__(self, name: str) -> object:
        # Jinja and markupsafe ask an object for dunder names such as ``__html__``.
        if name.startswith("_"):
            raise AttributeError(name)
        raise WorkflowError(
            f"The prompt asks the sandbox for {name!r}, and the app server does not reach the "
            "sandbox. Read it in the prompt from the paths of the workspace, or run the app in "
            "web."
        )
