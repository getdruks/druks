import pytest
from druks.prompts import render_prompt
from druks.prompts.resolver import get_template_from_text
from jinja2.exceptions import SecurityError


async def _serve_override(body: str, monkeypatch) -> None:
    # A repo override is fetched from the monitored repo; serve one directly.
    async def fetch_file(**_: object) -> str:
        return body

    monkeypatch.setattr("druks.prompts.resolver.fetch_file", fetch_file)


async def test_override_cannot_reach_globals(monkeypatch):
    # The RCE: an override walking __globals__ to os.system. The sandbox stops it.
    await _serve_override(
        "{{ self.__init__.__globals__['os'].system('touch /tmp/pwned') }}", monkeypatch
    )
    with pytest.raises(SecurityError):
        await render_prompt("software_factory/build/setup.md", repo="owner/repo")


async def test_override_cannot_mutate_context(monkeypatch):
    # Immutable sandbox: an override can't mutate a live object from context either.
    await _serve_override("{{ items.append(1) }}", monkeypatch)
    with pytest.raises(SecurityError):
        await render_prompt("software_factory/build/setup.md", repo="owner/repo", items=[])


@pytest.mark.parametrize(
    "value", ["{{ items.__class__.__mro__ }}", "{{ items.append(1) }}"], ids=["walk", "mutate"]
)
async def test_a_typed_value_of_a_manifest_file_stays_in_the_sandbox(value):
    # The mode that keeps the type of an expression gives up no rule of the sandbox.
    with pytest.raises(SecurityError):
        await get_template_from_text(value, is_typed=True).render_async(items=[])


async def test_a_text_of_a_manifest_file_reads_a_null_as_empty_and_shows_0_and_false():
    template = get_template_from_text(
        "{{ note }}|{{ count }}|{{ is_open }}|{% if note %}set{% else %}unset{% endif %}"
    )

    assert await template.render_async(note=None, count=0, is_open=False) == "|0|False|unset"
