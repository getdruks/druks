"""The question that a run of a manifest file waits on, as the Inbox, the pages and the MCP
server show it."""

from druks import registry, ui
from druks.durable.models import Run
from druks.ui.blocks import get_status_word

from . import schemas, spec
from .cells import is_picture


class Question:
    """The question of ``run``. ``ask`` is what the run keeps of it since it waits, or what
    ``Run.get_ask`` gives. A question from before Druks kept the label of each value has no
    ``step``, and its words then come from the file."""

    def __init__(self, run: Run, ask: dict | None = None) -> None:
        self.run = run
        self.ask = ask or run.input_request or {}

    def get_ask(self) -> dict:
        """The question with its words, what it is about and what follows it."""
        ask = self.ask
        if self.run.input_gate != "ask":
            return ask
        if ask.get("sign_in"):
            return ask | self._get_sign_in_words()
        if ask.get("allows"):
            return ask | self._get_browser_words()
        workflow = self.run.workflow
        if not workflow or not workflow.manifest:
            return ask
        step = workflow.manifest.find_asked_step(ask)
        if not step:
            return ask
        if "step" not in ask:
            ask = ask | self._get_old_words(step)
        record = workflow.get_record()
        return ask | {
            "singular": record.get_label() if record else "",
            "description": workflow.manifest.description,
            "after": self._get_next_line(step),
        }

    def _get_sign_in_words(self) -> dict:
        slug = self.ask["sign_in"]
        service = registry.service_registry.get(slug)
        title = service.title if service else spec.make_label(slug)
        return {
            "label": f"Connect your {title} account",
            "app_title": registry.get_app(self.run.app).title,
        }

    def _get_browser_words(self) -> dict:
        # Earlier browser requests kept the site only in the question.
        label = self.ask.get("label", "")
        if label.startswith("Sign in to "):
            site = label.removeprefix("Sign in to ").partition(", so that ")[0]
            return {"site": site, "label": f"Sign in to {site}"}
        if "browser profile for " in label:
            site = label.rpartition("browser profile for ")[2].removesuffix("?")
            return {
                "site": site,
                "label": f"Allow “{self.run.label}” to use your {site} sign-in?",
            }
        return {}

    def _get_old_words(self, step: spec.WorkflowStep) -> dict:
        runner = self.run.workflow.runners[step.name]
        fields = runner.list_fields({})
        prompts = [question["prompt"] for question in self.ask.get("questions", [])]
        editable = {field["name"] for field in self.ask.get("editable_texts", [])}
        names = [
            field["name"]
            for field in fields
            if field["form"] == "text" and field["name"] not in editable
        ]
        values = [
            block["text"] for block in self.ask.get("context", []) if block["block"] == "text"
        ]
        # An empty value has no block, so only equal numbers tell which text is which.
        texts = {}
        if len(names) == len(values):
            texts = dict(zip(names, values, strict=True))
        return {"label": runner.get_heading(fields, prompts, texts), "fields": fields}

    def _get_next_line(self, step: spec.WorkflowStep) -> str:
        """What the run does after ``step``."""
        workflow = self.run.workflow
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
                source = registry.get_app(workflow.app).manifest
            outputs = source.instructions_by_name[next_step.instruction].outputs
        if not outputs:
            return "The work then goes on."
        declarations = [output.find_declaration(workflow.givers) or output for output in outputs]
        labels = spec.join_labels([declaration.get_label() for declaration in declarations])
        if next_step.instruction:
            return f"An agent then writes the {labels}."
        if next_step.call:
            slug = next_step.call.partition(".")[0]
            service = registry.service_registry.get(slug)
            title = service.title if service else spec.make_label(slug)
            return f"{title} then gives the {labels}."
        if next_step.run:
            return f"A script then works out the {labels}."
        return f"The work then fills in the {labels}."

    @property
    def words(self) -> str:
        return self.get_ask().get("label") or f"Review “{self.run.label}”"

    @property
    def fits_line(self) -> bool:
        """Whether a line of a list can show the question and take its answer."""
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
        most_values = 4
        if has_short_text and not texts:
            most_values = 5
        return (
            bool(texts or pictures or values)
            and values <= most_values
            and pictures <= 1
            and len(texts) <= 1
            and all(len(text) <= 300 for text in texts)
        )

    def get_item(self, title: schemas.RowTitle, *, is_short: bool) -> schemas.WorkItem:
        """The line of the run. ``title`` names its row or the run. With ``is_short``, the line
        takes the answer when the question is small enough."""
        run = self.run
        ask = self.ask
        word = get_status_word(run.input_gate, run.state, is_approval=bool(ask.get("approves")))
        item = schemas.WorkItem(
            title.text,
            link=title.link,
            image=title.image or self._find_picture(),
            meta=title.description,
            state=ui.StatusValue(word, tone="warning"),
            detail=self.words,
            button="Review",
            asked_at=run.input_requested_at,
        )
        if run.subject_key:
            item.meta = run.label
        if ask.get("questions"):
            item.button = "Answer"
        if is_short and self.fits_line:
            item.question = run.id
        return item

    def _find_picture(self) -> ui.FileSummary | None:
        """The first picture that the drawings of the question show."""
        preview = self.ask.get("preview")
        if not preview:
            return
        for part in ("file", "cover"):
            for account in preview["accounts"]:
                if name := account["fields"].get(part):
                    picture = ui.FileSummary.model_validate(preview["values"][name])
                    if is_picture(picture):
                        return picture
