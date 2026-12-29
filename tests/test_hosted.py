"""The one-process setup for a free host."""

import asyncio
import socket

import httpx
import pytest
from fastapi import FastAPI

from api.hosted import serve_all


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def app(name: str) -> FastAPI:
    result = FastAPI()
    result.get("/")(lambda: name)
    return result


async def test_a_failed_worker_restarts_while_the_site_keeps_answering():
    starts, third_start = 0, asyncio.Event()
    port, paykart_port = free_port(), free_port()

    async def worker():
        nonlocal starts
        starts += 1
        if starts < 3:
            raise ConnectionError("redis restarted")
        third_start.set()
        await asyncio.Event().wait()

    everything = asyncio.create_task(
        serve_all(
            app("api"), app("paykart"), worker,
            host="127.0.0.1", port=port, paykart_port=paykart_port, restart_after_s=0.01,
        )
    )  # fmt: skip
    try:
        async with httpx.AsyncClient() as client, asyncio.timeout(10):
            for number, name in ((port, "api"), (paykart_port, "paykart")):
                while True:
                    try:
                        reply = await client.get(f"http://127.0.0.1:{number}/")
                        break
                    except httpx.TransportError:
                        await asyncio.sleep(0.05)
                assert reply.json() == name
            await third_start.wait()
        assert not everything.done()
    finally:
        everything.cancel()
        with pytest.raises(asyncio.CancelledError):
            await everything


async def test_everything_stops_when_a_server_cannot_run():
    async def worker():
        await asyncio.Event().wait()

    broken = FastAPI()
    broken.router.on_startup.append(lambda: 1 / 0)
    ports = {"port": free_port(), "paykart_port": free_port()}
    async with asyncio.timeout(10):
        with pytest.raises(RuntimeError, match="did not start"):
            await serve_all(app("api"), broken, worker, host="127.0.0.1", **ports)
