import functools
import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Self

from jinja2 import (
    Environment,
    FileSystemLoader,
    PrefixLoader,
    StrictUndefined,
    Template,
    Undefined,
)
from jinja2.nativetypes import NativeEnvironment
from jinja2.sandbox import ImmutableSandboxedEnvironment

from druks.apps.fetcher import fetch_file
from druks.registry import iter_apps

from .constants import TEMPLATE_ERRORS
from .filters import add_regex_filters


class PromptEnvironment(ImmutableSandboxedEnvironment):
    """A name after a dot reads a field before a method of the dictionary."""

    def getattr(self, obj: object, attribute: str):
        if type(obj) is dict:
            return self.getitem(obj, attribute)
        return super().getattr(obj, attribute)


class TypedEnvironment(PromptEnvironment, NativeEnvironment):
    """Keep the type of an expression such as the number in ``{{ workflow.count }}``."""


class TemplateTime(datetime):
    """A time that a template can compare with ISO 8601 text on either side."""

    __hash__ = datetime.__hash__

    @classmethod
    def fromisoformat(cls, date_string: str | datetime, /) -> Self:
        # Jinja's min and max change the UTC suffix of an ISO time to a lowercase z.
        value = super().fromisoformat(str(date_string).replace("z", "Z"))
        return value if value.tzinfo else value.replace(tzinfo=UTC)

    def __str__(self) -> str:
        return self.isoformat()

    def __lt__(self, other: datetime | str) -> bool:
        return super().__lt__(self.fromisoformat(other) if type(other) is str else other)

    def __le__(self, other: datetime | str) -> bool:
        return super().__le__(self.fromisoformat(other) if type(other) is str else other)

    def __gt__(self, other: datetime | str) -> bool:
        return super().__gt__(self.fromisoformat(other) if type(other) is str else other)

    def __ge__(self, other: datetime | str) -> bool:
        return super().__ge__(self.fromisoformat(other) if type(other) is str else other)

    def __eq__(self, other: object) -> bool:
        # An empty text means that an output has no value.
        return super().__eq__(self.fromisoformat(other) if type(other) is str and other else other)


def _read_null_as_empty(value):
    # 0 and False are values, and a text shows them.
    # ast-grep-ignore: rule-2
    return "" if value is None else value


@functools.cache
def _environment(
    undefined: type[Undefined] = StrictUndefined, *, is_typed: bool = False
) -> Environment:
    # One Jinja environment over every installed app's own ``templates`` root,
    # each mounted under the app's name: ``software_factory/build/implement.md`` is
    # ``build/implement.md`` inside software_factory's package, so nothing repeats the app in
    # its own tree. Overrides resolved as strings via ``from_string`` still see the
    # loader for ``{% include %}`` against partials.
    #
    # Sandboxed because a ``.druks/<ext>/prompts/*`` override is authored by anyone with
    # push access to a monitored repo: the sandbox blocks the ``__globals__`` walk to
    # ``os.system``, and being immutable it blocks mutating the live ``workflow``/
    # ``workspace`` objects in context. Bundled templates only read public attributes,
    # so the sandbox is invisible to them.
    # ``enable_async``: attribute reads that return coroutines (the async
    # ``workflow.subject``) are awaited during render.
    # A text that a manifest file writes reads a null as empty, as it reads a value that
    # the call does not give. The typed mode keeps a null.
    is_lenient_text = undefined is Undefined and not is_typed
    environment = (TypedEnvironment if is_typed else PromptEnvironment)(
        loader=PrefixLoader(_app_template_roots()),
        autoescape=False,
        undefined=undefined,
        finalize=_read_null_as_empty if is_lenient_text else None,
        keep_trailing_newline=True,
        trim_blocks=True,
        lstrip_blocks=True,
        enable_async=True,
    )

    # Only manifest templates get these filters. Anyone who can push to a repository
    # can override a prompt, and Python's re has no time limit.
    if undefined is Undefined:
        add_regex_filters(environment)
    return environment


def _app_template_roots() -> dict[str, FileSystemLoader]:
    roots: dict[str, FileSystemLoader] = {}
    for app in iter_apps():
        spec = importlib.util.find_spec(app.package)
        if not spec or not spec.submodule_search_locations:
            continue
        root = Path(spec.submodule_search_locations[0]) / "templates"
        if root.is_dir():
            roots[app.name] = FileSystemLoader(root)
    return roots


async def get_template(name: str, *, repo: str | None) -> Template:
    """The prompt's template through the override hierarchy.

    Resolution order (first found wins), always against default branches:

    1. ``<repo>/.druks/<app>/prompts/<rest>``           — repo-specific tuning
    2. ``<owner>/.druks`` repo ``<app>/prompts/<rest>`` — org-wide tuning
    3. ``<rest>`` under the app's own ``<package>/templates`` root — built-in baseline

    A 404 at a tier silently falls through to the next. Auth or network
    failures propagate — those are real misconfigurations and the
    caller should decide whether to retry, fall back, or fail.
    """
    if override := await _resolve_override(name, repo=repo):
        return _environment().from_string(override)
    return _environment().get_template(name)


def get_template_from_text(text: str, *, is_typed: bool = False) -> Template:
    """The template of a prompt or a value that a manifest file writes in place. A value
    that the call does not give reads as empty, and so does a null, because the steps that
    share one prompt give different values. With ``is_typed``, the template of one
    expression gives the value of the expression with its type, and not a text."""
    return _environment(Undefined, is_typed=is_typed).from_string(
        text, globals={"duration": timedelta, "time": TemplateTime.fromisoformat}
    )


async def render_text(template: str, **context: object) -> str:
    """The text that ``template``, of a manifest file, gives with ``context``. It is empty
    when the template fails, such as a division by a number that has no value yet, and when
    one of its values is empty, which would leave the words around the value on their own."""
    try:
        parts = [part async for part in get_template_from_text(template).generate_async(**context)]
    except TEMPLATE_ERRORS:
        return ""
    if not all(parts):
        return ""
    return "".join(parts).strip()


async def render_prompt(
    name: str,
    /,
    *,
    repo: str | None = None,
    **context: object,
) -> str:
    # Templates routinely reference ``{{ repo }}``; the kwarg drives
    # override resolution AND lands in the render context so callers
    # don't pass it twice.
    if repo:
        context.setdefault("repo", repo)
    template = await get_template(name, repo=repo)
    return await template.render_async(**context)


async def _resolve_override(name: str, *, repo: str | None) -> str | None:
    namespaced = _app_prompt_path(name)
    if repo and namespaced:
        owner = repo.partition("/")[0]
        body = await fetch_file(repo=repo, path=f".druks/{namespaced}")
        return body or await fetch_file(repo=f"{owner}/.druks", path=namespaced)
    return


def _app_prompt_path(name: str) -> str | None:
    """Where a bundled template's repo override lives. Bundled prompts are
    namespaced by app (``<app>/<rest>``), and an app owns ``.druks/<app>/``,
    so the override is ``<app>/prompts/<rest>`` — derived from the name, no table
    to keep in sync. A name with no app segment (no ``/``) isn't overridable."""
    app, _, rest = name.partition("/")
    if rest:
        return f"{app}/prompts/{rest}"
    return
