"""A normal presence message must not restart the session validation clock."""

import unittest
from unittest.mock import AsyncMock, patch

from starlette.websockets import WebSocketDisconnect

from app import mirror_manager


class EventSessionExpiry(unittest.IsolatedAsyncioTestCase):
    async def _check_after_heartbeat(self, valid):
        manager = mirror_manager.MirrorManager()
        socket = AsyncMock()
        socket.receive_text.side_effect = ["ping", WebSocketDisconnect(1000)]
        verify = AsyncMock(return_value=valid)
        with (
            patch.object(mirror_manager, "event_user_devices", return_value=[]),
            patch.object(mirror_manager, "EVENT_SESSION_RECHECK_SECONDS", 10),
            patch.object(mirror_manager, "time") as clock,
        ):
            # A virtual clock makes the test independent of scheduler timing.
            clock.monotonic.side_effect = [0, 1, 11, 11, 12]
            await manager.register_event_ws(socket, "viewer", session_check=verify)
        verify.assert_awaited_once()
        self.assertFalse(manager.events)
        return socket

    async def test_valid_session_keeps_its_connection(self):
        socket = await self._check_after_heartbeat(True)
        socket.close.assert_not_awaited()

    async def test_expired_session_closes(self):
        socket = await self._check_after_heartbeat(False)
        socket.close.assert_awaited_once_with(code=4403, reason="session revoked")
