"""TCL RPC client for OpenOCD (port 6666).

OpenOCD's TCL RPC uses a simple framing protocol:
  - Client sends: command_string + \\x1a
  - Server replies: response_string + \\x1a
The \\x1a (ASCII SUB / Ctrl-Z) byte acts as an unambiguous delimiter.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable

from openocd.connection.base import Connection
from openocd.errors import ConnectionError
from openocd.errors import TimeoutError as OcdTimeoutError

log = logging.getLogger(__name__)

SEPARATOR = b"\x1a"
DEFAULT_TIMEOUT = 10.0


class TclRpcConnection(Connection):
    """Async TCP client speaking OpenOCD's TCL RPC protocol."""

    def __init__(self, timeout: float = DEFAULT_TIMEOUT) -> None:
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._timeout = timeout
        self._notification_callbacks: list[Callable[[str], None]] = []
        self._notification_task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()
        self._host: str = ""
        self._port: int = 0

    # ------------------------------------------------------------------
    # Connection lifecycle
    # ------------------------------------------------------------------

    async def connect(self, host: str = "localhost", port: int = 6666) -> None:
        self._host = host
        self._port = port
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(host, port),
                timeout=self._timeout,
            )
        except OSError as exc:
            raise ConnectionError(
                f"Cannot connect to OpenOCD TCL RPC at {host}:{port}: {exc}"
            ) from exc
        except TimeoutError as exc:
            raise OcdTimeoutError(
                f"Timed out connecting to OpenOCD TCL RPC at {host}:{port}"
            ) from exc
        log.debug("Connected to OpenOCD TCL RPC at %s:%d", host, port)

    async def close(self) -> None:
        if self._notification_task and not self._notification_task.done():
            self._notification_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._notification_task
            self._notification_task = None

        if self._writer:
            self._writer.close()
            with contextlib.suppress(OSError):
                await self._writer.wait_closed()
            self._writer = None
            self._reader = None
        log.debug("TCL RPC connection closed")

    # ------------------------------------------------------------------
    # Command send/receive
    # ------------------------------------------------------------------

    async def send(self, command: str) -> str:
        """Send a command and return the response string.

        The protocol appends \\x1a after the command and reads until
        \\x1a appears in the response stream.
        """
        if not self._writer or not self._reader:
            raise ConnectionError("Not connected — call connect() first")

        async with self._lock:
            payload = command.encode("utf-8") + SEPARATOR
            self._writer.write(payload)
            await self._writer.drain()
            log.debug("TX: %s", command)

            try:
                raw = await asyncio.wait_for(
                    self._read_until_separator(),
                    timeout=self._timeout,
                )
            except TimeoutError as exc:
                raise OcdTimeoutError(
                    f"Timed out waiting for response to: {command}"
                ) from exc

            response = raw.decode("utf-8", errors="replace")
            log.debug("RX: %s", response[:200])
            return response

    async def _read_until_separator(self) -> bytes:
        """Read from the stream until the \\x1a separator is found."""
        assert self._reader is not None
        buf = bytearray()
        while True:
            chunk = await self._reader.read(4096)
            if not chunk:
                raise ConnectionError("OpenOCD closed the connection")
            buf.extend(chunk)
            idx = buf.find(SEPARATOR)
            if idx != -1:
                return bytes(buf[:idx])

    # ------------------------------------------------------------------
    # Notifications (async events from OpenOCD)
    # ------------------------------------------------------------------

    async def enable_notifications(self) -> None:
        """Enable TCL event notifications and start the listener loop.

        Sends ``tcl_notifications on`` which causes OpenOCD to push
        target-state-change events over the same socket.
        """
        await self.send("tcl_notifications on")
        self._notification_task = asyncio.create_task(self._notification_loop())

    async def _notification_loop(self) -> None:
        """Background task that reads unsolicited notifications."""
        assert self._reader is not None
        buf = bytearray()
        try:
            while True:
                chunk = await self._reader.read(4096)
                if not chunk:
                    break
                buf.extend(chunk)
                while True:
                    idx = buf.find(SEPARATOR)
                    if idx == -1:
                        break
                    msg = buf[:idx].decode("utf-8", errors="replace")
                    buf = buf[idx + 1 :]
                    log.debug("Notification: %s", msg)
                    for cb in self._notification_callbacks:
                        try:
                            cb(msg)
                        except Exception:
                            log.exception("Notification callback error")
        except asyncio.CancelledError:
            return
        except Exception:
            log.exception("Notification loop crashed")

    def on_notification(self, callback: Callable[[str], None]) -> None:
        self._notification_callbacks.append(callback)
