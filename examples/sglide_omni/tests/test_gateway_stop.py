"""Regression tests for stopping input before the first browser action."""

import asyncio
import json
import unittest
from array import array
from unittest.mock import AsyncMock, patch

import httpx
from gateway import server
from gateway.executor import Tabs


class GatewayStopTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.gateway = server.Gateway()
        await self.gateway.http.aclose()
        self.page = AsyncMock()
        self.gateway.tabs = Tabs([self.page])
        self.gateway.broadcast = AsyncMock()
        self.started = asyncio.Event()
        self.resume = asyncio.Event()

        async def respond(request: httpx.Request) -> httpx.Response:
            self.started.set()
            await self.resume.wait()
            if request.url.path.endswith("/audio/transcriptions"):
                return httpx.Response(200, json={"text": "全选"})
            else:
                command = (
                    "<function=press_key><parameter=key>Enter</parameter></function>"
                )
                return httpx.Response(
                    200, json={"choices": [{"message": {"content": command}}]}
                )

        self.gateway.http = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        self.addAsyncCleanup(self.gateway.http.aclose)

    async def send_text(self, text: str) -> None:
        socket = AsyncMock()
        socket.receive.side_effect = [
            {
                "type": "websocket.receive",
                "text": json.dumps({"type": "text", "text": text}),
            },
            {"type": "websocket.disconnect"},
        ]
        with (
            patch.object(server, "gateway", self.gateway),
            patch.object(server, "FRONT_WS", ""),
        ):
            await server.client_socket(socket)

    async def test_stop_during_routing(self) -> None:
        """A late router response used to press a key after the stop acknowledgement."""
        await self.send_text("press enter")
        await asyncio.wait_for(self.started.wait(), timeout=5)
        await self.gateway.stop("button")
        self.resume.set()
        await asyncio.sleep(0)
        self.page.keyboard.press.assert_not_awaited()

    async def test_stop_before_route_starts(self) -> None:
        """A queued command could run after stop, but new commands must still work."""
        await self.send_text("全选")
        await self.gateway.stop("button")
        await self.send_text("换行")
        await asyncio.sleep(0)
        self.page.keyboard.press.assert_awaited_once_with("Enter")

    async def test_stop_during_transcription(self) -> None:
        """A finalized recording used to trigger a key press after the user stopped it."""
        await self.gateway.on_mic(array("h", [2000] * 2048).tobytes())
        for _ in range(5):
            await self.gateway.on_mic(bytes(4096))
        await asyncio.wait_for(self.started.wait(), timeout=5)
        await self.gateway.stop("button")
        self.resume.set()
        await asyncio.sleep(0)
        self.page.keyboard.press.assert_not_awaited()

    async def test_stop_discards_buffered_speech(self) -> None:
        """Silence after stop used to submit audio from before stop for recognition."""
        await self.gateway.on_mic(array("h", [2000] * 2048).tobytes())
        await self.gateway.stop("button")
        for _ in range(5):
            await self.gateway.on_mic(bytes(4096))
        await asyncio.sleep(0)
        self.assertFalse(self.started.is_set())
