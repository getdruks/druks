import re

from jinja2 import Environment, TemplateRuntimeError


def compile_pattern(pattern: str) -> re.Pattern[str]:
    try:
        return re.compile(pattern)
    except (re.error, OverflowError, RecursionError, TypeError, ValueError) as error:
        raise TemplateRuntimeError(
            f"Druks cannot compile the pattern {pattern!r} ({error})"
        ) from error


def _regex_text(value: object) -> str:
    return str(value) if value or type(value) in (bool, int, float) else ""


def regex_search(value: object, pattern: str) -> str | None:
    if match := compile_pattern(pattern).search(_regex_text(value)):
        if groups := match.groups():
            # A group can match an empty text.
            # ast-grep-ignore: rule-2
            return next((group for group in groups if group is not None), None)
        return match[0]


def regex_replace(value: object, pattern: str, replacement: str) -> str:
    return compile_pattern(pattern).sub(replacement, _regex_text(value))


def regex_escape(value: object) -> str:
    return re.escape(_regex_text(value))


def add_regex_filters(environment: Environment) -> None:
    environment.filters.update(
        regex_search=regex_search, regex_replace=regex_replace, regex_escape=regex_escape
    )
