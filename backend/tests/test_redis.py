import asyncio

from druks.redis import get_client


async def ping():
    return await get_client().ping()


async def test_a_loop_does_not_get_the_connection_of_another_loop():
    await asyncio.to_thread(asyncio.run, ping())
    assert await ping()


async def test_a_loop_of_a_client_test_does_not_get_the_connection_of_another_loop(druks_client):
    await asyncio.to_thread(asyncio.run, ping())
    assert await ping()
