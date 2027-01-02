from typing import Self

from sqlalchemy.ext.asyncio import AsyncSession

from druks import ui
from druks.catalog import Catalog
from druks.durable.models import Run
from druks.ui.blocks import get_status_word

from . import schemas, spec
from .cells import is_picture


class Question:
    """``catalog`` declares the workflow of ``run``, and ``label`` names it."""

    def __init__(self, run: Run, catalog: Catalog, label: str, ask: dict | None = None) -> None:
        self.run = run
        self.catalog = catalog
        self.label = label
        self.workflow = catalog.workflows.get(run.kind)
        self.ask = ask or run.input_request or {}

    @classmethod
    async def read(cls, session: AsyncSession, run: Run, ask: dict | None = None) -> Self:
        return cls(run, await Catalog.of_run(session, run), await run.get_label(), ask)

    def get_ask(self) -> dict:
        ask = self.ask
        if self.run.input_gate != "ask":
            return ask
        if ask.get("sign_in"):
            return ask | self._get_sign_in_words()
        if ask.get("allows"):
            return ask | self._get_browser_words()
        workflow = self.workflow
        if not workflow or not workflow.manifest:
            return ask
        step = workflow.manifest.find_asked_step(ask)
        if not step:
            return ask
        record = self.catalog.records_of(workflow).get(workflow.manifest.record)
        return ask | {
            "singular": record.get_label() if record else "",
            "description": workflow.manifest.description,
            "after": self._get_next_line(step),
        }

    def _get_sign_in_words(self) -> dict:
        return {
            "label": f"Connect your {self._get_service_title(self.ask['sign_in'])} account",
            "app_title": self.catalog.apps[self.workflow.app].title,
        }

    def _get_service_title(self, slug: str) -> str:
        service = self.catalog.services.get(slug)
        return service.title if service else spec.make_label(slug)

    def _get_browser_words(self) -> dict:
        # A browser request keeps the site only inside its label, in the words that
        # ``Workflow._wait_for_browser`` writes.
        label = self.ask["label"]
        if label.startswith("Sign in to "):
            site = label.removeprefix("Sign in to ").partition(", so that ")[0]
            return {"site": site, "label": f"Sign in to {site}"}
        site = label.rpartition("browser profile for ")[2].removesuffix("?")
        return {"site": site, "label": f"Allow “{self.label}” to use your {site} sign-in?"}

    def _get_next_line(self, step: spec.WorkflowStep) -> str:
        workflow = self.workflow
        steps = workflow.manifest.steps
        following = steps[steps.index(step) + 1 :]
        if not following:
            return "Nothing else follows."
        next_step = following[0]
        if next_step.ask:
            return "You are then asked again."
        if next_step.uses and next_step.for_each:
            item = spec.make_label(next(iter(next_step.for_each)))
            return f"“{spec.make_label(next_step.uses)}” then starts for each {item}."
        outputs = next_step.outputs
        if next_step.instruction:
            source = workflow.manifest
            if workflow.app:
                source = self.catalog.apps[workflow.app].manifest
            outputs = source.instructions_by_name[next_step.instruction].outputs
        if not outputs:
            return "The work then goes on."
        declarations = [output.find_declaration(workflow.givers) or output for output in outputs]
        labels = spec.join_labels([declaration.get_label() for declaration in declarations])
        if next_step.instruction:
            return f"An agent then writes the {labels}."
        if next_step.call:
            title = self._get_service_title(next_step.call.partition(".")[0])
            return f"{title} then gives the {labels}."
        if next_step.run:
            return f"A script then works out the {labels}."
        return f"The work then fills in the {labels}."

    @property
    def words(self) -> str:
        return self.get_ask().get("label") or f"Review “{self.label}”"

    @property
    def fits_line(self) -> bool:
        ask = self.ask
        if self.run.input_gate != "ask" or ask.get("presentation") != "in_app":
            return False
        if ask.get("questions") or ask.get("preview"):
            return False
        texts = [entry["value"] for entry in ask.get("editable_texts", [])]
        pictures = values = 0
        has_short_text = False
        for block in ask.get("context", []):
            match block:
                case {"block": "facts", "facts": facts}:
                    values += len(facts)
                case {"block": "text", "text": text} if len(text) <= 120 and "\n" not in text:
                    has_short_text = True
                    values += 1
                case {"block": "text" | "markdown", "text": text}:
                    texts.append(text)
                case {"block": "image"}:
                    pictures += 1
                case _:
                    return False
        most_values = 5 if has_short_text and not texts else 4
        if values > most_values or pictures > 1 or len(texts) > 1:
            return False
        if any(len(text) > 300 for text in texts):
            return False
        return bool(texts or pictures or values)

    def get_item(self, title: schemas.RowTitle, *, is_short: bool) -> schemas.WorkItem:
        """``title`` names the row of the run, or the run. With ``is_short``, the line takes the
        answer when ``fits_line``."""
        run = self.run
        ask = self.ask
        word = get_status_word(run.input_gate, run.state, is_approval=bool(ask.get("approves")))
        item = schemas.WorkItem(
            title.text,
            link=title.link,
            image=title.image or self._find_picture(),
            meta=self.label if run.subject_key else title.description,
            state=ui.StatusValue(word, tone="warning"),
            detail=self.words,
            button="Answer" if ask.get("questions") else "Review",
            asked_at=run.input_requested_at,
        )
        if is_short and self.fits_line:
            item.question = run.id
        return item

    def _find_picture(self) -> ui.FileSummary | None:
        preview = self.ask.get("preview")
        if not preview:
            return
        for part in ("file", "cover"):
            for account in preview["accounts"]:
                if name := account["fields"].get(part):
                    picture = ui.FileSummary.model_validate(preview["values"][name])
                    if is_picture(picture):
                        return picture
