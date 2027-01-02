import re
from collections.abc import Awaitable, Callable
from inspect import Parameter, signature
from itertools import count
from typing import TYPE_CHECKING
from urllib.parse import quote

from druks.registry import find_declaring_app

from .exceptions import PageRouteError
from .schemas import Page

if TYPE_CHECKING:
    from druks.apps import App
    from druks.durable.datastructures import Subject
    from druks.models import StoredSubject

PageFunction = Callable[..., Awaitable[Page]]

# A route parameter — ``{note_id}``, or the catch-all ``{rest:path}``.
_PARAMETER = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)(:path)?\}")


def list_route_parameters(route: str) -> list[str]:
    """The names of the parameters of ``route``, in the order that it holds them."""
    return [name for name, _ in _PARAMETER.findall(route)]


def get_route_path(route: str, arguments: dict) -> str:
    """``route`` with each parameter filled from ``arguments`` and encoded, as the shell
    fills it."""
    return _PARAMETER.sub(lambda match: quote(str(arguments[match[1]]), safe=""), route)


class Route:
    """What ``route``, the whole path of a page, says by itself. The declaration of a page
    and its record in the catalog share it."""

    @property
    def parameters(self) -> list[str]:
        """The names of the route's parameters, in the order the route holds them."""
        return list_route_parameters(self.route)

    def get_path(self, arguments: dict[str, str]) -> str:
        """The route with each parameter filled from ``arguments`` and encoded, as
        the shell fills it."""
        return get_route_path(self.route, arguments)

    @property
    def match_key(self) -> tuple[tuple[int, str], ...]:
        """Sort key that puts literal segments before parameters and catch-alls
        at every depth, so a match never follows the order an app declared in."""
        key: list[tuple[int, str]] = []
        for segment in self.route.strip("/").split("/"):
            if "{" not in segment:
                key.append((0, segment))
            elif ":path}" in segment:
                key.append((2, ""))
            else:
                key.append((1, ""))
        return tuple(key)


# The order the app declared its pages in, which sets tab order. A parent's
# children all come from one ``pages.py``, and a module runs top to bottom, so
# the count follows the source.
_declared = count()

# The parameter kinds FastAPI can fill by name. A positional-only or variadic
# parameter would take the route value only by position, and the endpoint is
# called with keywords.
_CALLABLE_BY_NAME = frozenset({Parameter.POSITIONAL_OR_KEYWORD, Parameter.KEYWORD_ONLY})


class PageRoute(Route):
    """One page an app declares: the route it answers, the function that
    projects it, and the parent it hangs under."""

    def __init__(
        self,
        path: str,
        function: PageFunction,
        *,
        label: str = "",
        parent: "PageRoute | None" = None,
        subject: "type[Subject] | type[StoredSubject] | None" = None,
    ) -> None:
        self.path = path
        self.function = function
        self.parent = parent
        self.name = function.__name__
        self.module = function.__module__
        self.label = label or self.name.replace("_", " ")
        self.order = next(_declared)
        self.subject = subject
        # The pages declared under this one, in the order the app declared them.
        # The static ones are this page's tabs.
        self.children: list[PageRoute] = []

    def child(self, path: str, *, label: str = "") -> Callable[[PageFunction], "PageRoute"]:
        """Declare a page under this one, at ``path`` relative to this route."""
        if self.parent:
            raise PageRouteError(
                f"page {self.name!r} is already a child of {self.parent.name!r}, and one "
                f"child level is allowed. Declare {path!r} with @page instead."
            )

        def declare(function: PageFunction) -> PageRoute:
            child = _declare(PageRoute(path, function, label=label, parent=self))
            self.children.append(child)
            return child

        return declare

    @property
    def key(self) -> str:
        """What the app's declarations file this page under. Module, name, and route
        together, so two pages that share a name both reach the boot check."""
        return f"{self.module}.{self.name}.{self.route}"

    @property
    def route(self) -> str:
        """The page's whole path — a child joins its parent's route."""
        if self.parent:
            return f"{self.parent.route.rstrip('/')}{self.path}"
        return self.path

    @property
    def is_static(self) -> bool:
        """Whether the page's own path segment carries no parameter. A static
        child renders as a tab; a parameterized one is a detail page a Link reaches."""
        return "{" not in self.path

    @property
    def subject_type(self) -> str | None:
        """The type of the subject whose questions open this page."""
        return self.subject.subject_type if self.subject else None

    def check(self, app_name: str) -> None:
        """Everything this page decides on its own: its catch-all sits last, and
        it takes one required name-callable parameter for each parameter of its
        route. Extra parameters must have defaults — they are query filters. A
        child inherits its parent's; an extra required one comes from the child
        path."""
        if any(":path}" in segment for segment in self.route.split("/")[:-1]):
            raise PageRouteError(
                f"app {app_name!r} routes {self.name!r} at {self.route!r}, and its catch-all "
                "is not the last segment, so it would swallow every route under it. Put the "
                "catch-all last."
            )
        route_parameters = set(self.parameters)
        if self.subject and len(self.parameters) != 1:
            raise PageRouteError(
                f"page {self.name!r} declares a subject destination. "
                "Use exactly one route parameter for its subject id."
            )
        declared = signature(self.function).parameters
        by_name = {
            name for name, parameter in declared.items() if parameter.kind in _CALLABLE_BY_NAME
        }
        if set(declared) != by_name:
            raise PageRouteError(
                f"app {app_name!r} page {self.name!r} takes {sorted(declared)}, and its route "
                f"{self.route!r} carries {sorted(route_parameters)}. Take one parameter for "
                "each route parameter, each one callable by name."
            )
        required = {
            name for name, parameter in declared.items() if parameter.default is Parameter.empty
        }
        if required == route_parameters:
            return
        raise PageRouteError(
            f"app {app_name!r} page {self.name!r} takes {sorted(declared)}, and its route "
            f"{self.route!r} carries {sorted(route_parameters)}. Take one parameter for "
            "each route parameter, each one callable by name. Extra parameters must have "
            "defaults — they are query filters."
        )


def page(
    path: str,
    *,
    label: str = "",
    subject: "type[Subject] | type[StoredSubject] | None" = None,
) -> Callable[[PageFunction], PageRoute]:
    """Declare a top-level page at ``path``. The label defaults to the function
    name with its underscores as spaces. ``subject`` selects this page for that
    subject type's questions in the Inbox. Its route must have one ID parameter."""

    def declare(function: PageFunction) -> PageRoute:
        return _declare(PageRoute(path, function, label=label, subject=subject))

    return declare


def _declare(page_route: PageRoute) -> PageRoute:
    try:
        app = find_declaring_app(page_route.module)
    except LookupError:
        raise PageRouteError(
            f"{page_route.module} declares page {page_route.name!r} outside every app "
            "package. Declare it in a module of the app's package, and import that module "
            "after the App class."
        ) from None
    return app.page_routes.register(page_route)


def list_pages_for_app(app: "type[App]") -> list[PageRoute]:
    """The pages the app declares, in route-match order: literal segments
    before parameters before catch-alls, at every depth. What an app declared
    first never decides a match. Raises ``PageRouteError`` on a table a request
    could not resolve."""
    app_name = app.name
    declared = app.page_routes.all()
    if not declared:
        return []

    landing = [page_route for page_route in declared if page_route.route == "/"]
    if len(landing) > 1:
        named = sorted(page_route.name for page_route in landing)
        raise PageRouteError(
            f"app {app_name!r} declares {len(landing)} pages at '/' ({named}). Declare "
            "at most one: it is the page the app opens on. An app whose shell home is "
            "a React route may declare none."
        )

    by_name: dict[str, PageRoute] = {}
    by_shape: dict[str, PageRoute] = {}
    by_subject: dict[str, PageRoute] = {}
    for page_route in declared:
        page_route.check(app_name)
        if page_route.subject:
            subject_type = page_route.subject.subject_type
            if subject_type in by_subject:
                raise PageRouteError(
                    f"app {app_name!r} declares two destinations for {subject_type!r}. "
                    "Declare one subject decision page."
                )
            by_subject[subject_type] = page_route
        clash = by_name.get(page_route.name)
        if clash:
            raise PageRouteError(
                f"app {app_name!r} declares two pages named {page_route.name!r} "
                f"({clash.module} and {page_route.module}). A Link and a navigation "
                "entry address a page by name, so rename one."
            )
        by_name[page_route.name] = page_route
        # Drop each parameter's name but keep the catch-all marker: a catch-all
        # spans segments, so it is not the same shape as a plain parameter.
        shape = _PARAMETER.sub(r"{\2}", page_route.route)
        clash = by_shape.get(shape)
        if clash:
            raise PageRouteError(
                f"app {app_name!r} routes {clash.route!r} and {page_route.route!r} to the "
                "same shape, so no request could tell them apart. Give one a literal segment."
            )
        by_shape[shape] = page_route

    return sorted(declared, key=lambda page_route: page_route.match_key)
