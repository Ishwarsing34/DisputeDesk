"""The whole backend in one process, for a free host that offers a single small service.

Normal deployments run the API, the worker and the mock PayKart separately (docs/deployment.md).
"""

import asyncio
import contextlib
import logging
import signal
import sys
from collections.abc import Awaitable, Callable, Iterator

import uvicorn
from fastapi import FastAPI

log = logging.getLogger(__name__)


class _Server(uvicorn.Server):
    """Two servers share the process, so neither may own its signals."""

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


async def _serve(server: _Server) -> None:
    try:
        await server.serve()
    except SystemExit as exc:  # how uvicorn reports a failed start; let the other parts close first
        raise RuntimeError(f"the server on port {server.config.port} did not start") from exc


def _server(app: FastAPI, host: str, port: int) -> _Server:
    return _Server(uvicorn.Config(app, host=host, port=port, log_config=None, access_log=False))


async def _keep_running(worker: Callable[[], Awaitable[None]], restart_after_s: float) -> None:
    """The free Redis restarts now and then. That must not take the site down with it."""
    while True:
        try:
            await worker()
            log.error("worker stopped; restarting")
        except Exception as exc:
            log.error("worker failed; restarting", exc_info=exc)
        await asyncio.sleep(restart_after_s)


async def serve_all(
    api: FastAPI,
    paykart: FastAPI,
    worker: Callable[[], Awaitable[None]],
    *,
    host: str,
    port: int,
    paykart_port: int,
    restart_after_s: float = 10,
) -> None:
    """Runs until a stop signal arrives or a server stops. PayKart is reachable from inside only."""
    servers = [_server(api, host, port), _server(paykart, "127.0.0.1", paykart_port)]

    def stop() -> None:
        for server in servers:
            server.should_exit = True

    if sys.platform != "win32":
        for name in (signal.SIGTERM, signal.SIGINT):
            asyncio.get_running_loop().add_signal_handler(name, stop)
    jobs = asyncio.create_task(_keep_running(worker, restart_after_s))
    running = [asyncio.create_task(_serve(server)) for server in servers]
    try:
        # A site without its payment system is broken: stop both, and the host starts us again.
        await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
    finally:
        stop()
        jobs.cancel()
        await asyncio.gather(jobs, *running, return_exceptions=True)
    for task in running:
        task.result()
