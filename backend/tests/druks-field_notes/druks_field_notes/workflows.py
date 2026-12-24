from druks import ui
from druks.sandbox import Sandbox
from druks.workflows import Workflow, step
from druks.workspaces import RepoWorkspace

from druks_field_notes.app import FieldNotes
from druks_field_notes.models import Note, Repository


class Summarize(Workflow):
    """Reads one note and saves the gist that the operator approves."""

    subject = Note
    sandbox = Sandbox(setup="sandboxes/setup.sh")

    async def run_multistep(self) -> None:
        body = await self.read_body()
        operator_note = ""
        while True:
            await self.report([ui.Markdown("Writing the gist.")])
            result = await FieldNotes.summarize(note_body=body, operator_note=operator_note)
            await self.report([ui.Facts([ui.Fact("Gist", result.gist)])])
            reply = await self.review()
            if reply.action == "approve":
                break
            operator_note = reply.note
        await self.save_gist(result.gist)
        await self.announce("note.gist_approved")

    @step
    async def read_body(self) -> str:
        note = await self.subject
        return note.body

    @step
    async def save_gist(self, gist: str) -> None:
        note = await self.subject
        await note.save_gist(gist)

    @classmethod
    async def dispatch(cls, *, note: Note) -> str:
        # Launch policy for a note: one run per note, keyed by its subject; the
        # signed-in requester attributes it ambiently.
        return await cls.start(subject=note)


class SurveyWorkspace(RepoWorkspace):
    """The repository, and a rig for its heavy commands."""

    rig = Sandbox(setup="sandboxes/setup.sh")

    @classmethod
    async def get_rig(cls, subject):
        return cls.rig


class Survey(Workflow):
    """Reads one repository, cloned into the VM by the workspace, and writes its gist."""

    subject = Repository
    workspace_class = SurveyWorkspace

    async def run(self) -> None:
        repository = await self.subject
        result = await FieldNotes.survey()
        await repository.save_gist(result.gist)

    @classmethod
    async def dispatch(cls, *, repository: Repository) -> str:
        return await cls.start(subject=repository)
