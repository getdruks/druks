import asyncio

from conftest import format_task_stacks


async def wait_for_an_answer(answer: asyncio.Event) -> None:
    await answer.wait()


async def hold_a_fixture(answer: asyncio.Event):
    yield
    await wait_for_an_answer(answer)


async def end_the_fixture(fixture) -> None:
    async for _ in fixture:
        pass


def list_awaits(stacks: str) -> list[list[str]]:
    """The names of the functions of each task in ``stacks``, outermost first."""
    return [
        [line.rsplit(" in ", 1)[1] for line in stack.splitlines()[1:]]
        for stack in stacks.split("Task ")[1:]
    ]


async def test_the_stacks_name_the_await_where_a_task_and_a_fixture_wait():
    answer = asyncio.Event()
    fixture = hold_a_fixture(answer)
    await anext(fixture)
    tasks = [
        asyncio.create_task(wait_for_an_answer(answer)),
        asyncio.create_task(end_the_fixture(fixture)),
    ]
    await asyncio.sleep(0)
    awaits = list_awaits(format_task_stacks())
    assert ["wait_for_an_answer", "wait"] in awaits
    assert ["end_the_fixture", "hold_a_fixture", "wait_for_an_answer", "wait"] in awaits

    answer.set()
    await asyncio.gather(*tasks)
    # A task that ended is in no stack.
    assert not [names for names in list_awaits(format_task_stacks()) if "wait" in names]
