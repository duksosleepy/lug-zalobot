"""Minimal asyncio + h11 ASGI HTTP/1.1 server for running MicroPie apps directly."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Dict, Optional
from urllib.parse import unquote

import h11

logger = logging.getLogger(__name__)

ASGIApp = Callable[
    [
        Dict[str, Any],
        Callable[[], Awaitable[Dict[str, Any]]],
        Callable[[Dict[str, Any]], Awaitable[None]],
    ],
    Awaitable[None],
]


class _LifespanManager:
    """Drives the ASGI lifespan protocol for startup/shutdown handlers."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self._in_queue: asyncio.Queue[Dict[str, Any]] = asyncio.Queue()
        self._startup_done: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._shutdown_done: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._task: Optional[asyncio.Task[None]] = None

    async def _receive(self) -> Dict[str, Any]:
        return await self._in_queue.get()

    async def _send(self, message: Dict[str, Any]) -> None:
        msg_type = message["type"]
        if msg_type == "lifespan.startup.complete":
            if not self._startup_done.done():
                self._startup_done.set_result(None)
        elif msg_type == "lifespan.startup.failed":
            if not self._startup_done.done():
                self._startup_done.set_exception(
                    RuntimeError(message.get("message", "ASGI startup failed"))
                )
        elif msg_type == "lifespan.shutdown.complete":
            if not self._shutdown_done.done():
                self._shutdown_done.set_result(None)
        elif msg_type == "lifespan.shutdown.failed":
            if not self._shutdown_done.done():
                self._shutdown_done.set_exception(
                    RuntimeError(message.get("message", "ASGI shutdown failed"))
                )

    async def startup(self) -> None:
        scope = {"type": "lifespan", "asgi": {"version": "3.0", "spec_version": "2.0"}}
        self._task = asyncio.create_task(self.app(scope, self._receive, self._send))
        await self._in_queue.put({"type": "lifespan.startup"})
        await self._startup_done

    async def shutdown(self) -> None:
        if self._task is None:
            return
        await self._in_queue.put({"type": "lifespan.shutdown"})
        try:
            await asyncio.wait_for(self._shutdown_done, timeout=5.0)
        finally:
            if not self._task.done():
                self._task.cancel()
            try:
                await self._task
            except BaseException:
                pass


async def _handle_connection(
    app: ASGIApp,
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
) -> None:
    """Serve one or more HTTP/1.1 requests on a single TCP stream."""
    conn = h11.Connection(h11.SERVER)
    peer = writer.get_extra_info("peername")
    sock = writer.get_extra_info("sockname")
    client_addr = (str(peer[0]), int(peer[1])) if isinstance(peer, tuple) and len(peer) >= 2 else None
    server_addr = (str(sock[0]), int(sock[1])) if isinstance(sock, tuple) and len(sock) >= 2 else None

    try:
        while True:
            request_event: Optional[h11.Request] = None
            while request_event is None:
                event = conn.next_event()
                if event is h11.NEED_DATA:
                    chunk = await reader.read(65536)
                    if not chunk:
                        return
                    conn.receive_data(chunk)
                    continue
                if event is h11.PAUSED:
                    return
                if isinstance(event, h11.Request):
                    request_event = event
                elif isinstance(event, h11.ConnectionClosed):
                    return

            raw_target = request_event.target
            if b"?" in raw_target:
                raw_path, query_bytes = raw_target.split(b"?", 1)
            else:
                raw_path, query_bytes = raw_target, b""

            scope: Dict[str, Any] = {
                "type": "http",
                "asgi": {"version": "3.0", "spec_version": "2.3"},
                "http_version": request_event.http_version.decode("ascii", errors="replace"),
                "method": request_event.method.decode("ascii", errors="replace"),
                "scheme": "http",
                "path": unquote(raw_path.decode("latin-1")),
                "raw_path": raw_path,
                "query_string": query_bytes,
                "root_path": "",
                "headers": [(bytes(k).lower(), bytes(v)) for k, v in request_event.headers],
                "client": client_addr,
                "server": server_addr,
            }

            receive_queue: asyncio.Queue[Dict[str, Any]] = asyncio.Queue()

            def _drain_available_body_events() -> bool:
                """Drain already-buffered h11 body events; return True when EndOfMessage is reached."""
                while True:
                    ev = conn.next_event()
                    if ev is h11.NEED_DATA:
                        return False
                    if isinstance(ev, h11.Data):
                        receive_queue.put_nowait(
                            {
                                "type": "http.request",
                                "body": bytes(ev.data),
                                "more_body": True,
                            }
                        )
                    elif isinstance(ev, h11.EndOfMessage):
                        receive_queue.put_nowait(
                            {
                                "type": "http.request",
                                "body": b"",
                                "more_body": False,
                            }
                        )
                        return True
                    elif isinstance(ev, h11.ConnectionClosed):
                        receive_queue.put_nowait({"type": "http.disconnect"})
                        return True

            async def _pump_body() -> None:
                try:
                    while True:
                        chunk = await reader.read(65536)
                        if not chunk:
                            await receive_queue.put({"type": "http.disconnect"})
                            break
                        conn.receive_data(chunk)
                        if _drain_available_body_events():
                            break
                except Exception as exc:
                    logger.debug("Error pumping HTTP request body: %s", exc)
                    await receive_queue.put({"type": "http.disconnect"})

            body_done = _drain_available_body_events()
            pump_task = None if body_done else asyncio.create_task(_pump_body())
            response_started = False
            suppress_body = False

            async def receive() -> Dict[str, Any]:
                return await receive_queue.get()

            async def send(message: Dict[str, Any]) -> None:
                nonlocal response_started, suppress_body
                msg_type = message["type"]
                if msg_type == "http.response.start":
                    response_started = True
                    status = int(message["status"])
                    suppress_body = (
                        request_event.method == b"HEAD"
                        or status in (204, 304)
                        or (request_event.method == b"CONNECT" and 200 <= status < 300)
                    )
                    headers = list(message.get("headers", []))
                    raw_out = conn.send(h11.Response(status_code=status, headers=headers))
                    writer.write(raw_out)
                    await writer.drain()
                elif msg_type == "http.response.body":
                    body = message.get("body", b"") or b""
                    if body and not suppress_body:
                        writer.write(conn.send(h11.Data(data=body)))
                    if not message.get("more_body", False):
                        writer.write(conn.send(h11.EndOfMessage()))
                    await writer.drain()

            try:
                await app(scope, receive, send)
            except Exception:
                logger.exception("Unhandled ASGI error")
                if not response_started and conn.our_state is h11.SEND_RESPONSE:
                    body = b"500 Internal Server Error"
                    writer.write(
                        conn.send(
                            h11.Response(
                                status_code=500,
                                headers=[
                                    (b"content-type", b"text/plain; charset=utf-8"),
                                    (b"content-length", str(len(body)).encode("ascii")),
                                ],
                            )
                        )
                    )
                    if request_event.method != b"HEAD":
                        writer.write(conn.send(h11.Data(data=body)))
                    writer.write(conn.send(h11.EndOfMessage()))
                    await writer.drain()
            finally:
                if pump_task is not None:
                    if not pump_task.done():
                        pump_task.cancel()
                    try:
                        await pump_task
                    except BaseException:
                        pass

            if conn.our_state is h11.DONE and conn.their_state is h11.DONE:
                conn.start_next_cycle()
            else:
                return
    except h11.RemoteProtocolError as exc:
        logger.debug("Malformed HTTP request: %s", exc)
    except (ConnectionResetError, BrokenPipeError):
        pass
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass


async def serve_asgi(app: ASGIApp, *, host: str = "0.0.0.0", port: int = 8000) -> None:
    """Run an ASGI application (such as a MicroPie ``App``) on ``host:port``."""
    lifespan = _LifespanManager(app)
    await lifespan.startup()
    server = await asyncio.start_server(
        lambda r, w: _handle_connection(app, r, w),
        host=host,
        port=port,
    )
    addrs = ", ".join(str(sock.getsockname()) for sock in (server.sockets or []))
    logger.info("MicroPie ASGI server listening on %s", addrs or f"{host}:{port}")

    try:
        async with server:
            await server.serve_forever()
    finally:
        await lifespan.shutdown()
