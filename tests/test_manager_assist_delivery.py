"""Assist tool calls must not disconnect the satellite before its spoken reply."""

from __future__ import annotations

import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from homeassistant.helpers.llm import ToolInput

from custom_components.rustyhama.manager import RustyManager
from custom_components.rustyhama.models import DeviceSession


@pytest.mark.asyncio
async def test_tool_call_progress_preserves_tts_and_completion_delivery() -> None:
    """Serialize real HA tool inputs and keep delivering the rest of the reply."""
    delivered: list[dict[str, Any]] = []

    async def send_json(
        message: dict[str, Any], *, dumps: Callable[[Any], str] = json.dumps
    ) -> None:
        delivered.append(json.loads(dumps(message)))

    websocket = SimpleNamespace(closed=False, send_json=send_json, close=AsyncMock())
    session = DeviceSession("phone", websocket, 1)
    manager = object.__new__(RustyManager)
    manager.sessions = {"phone": session}
    manager.async_detach = AsyncMock()

    tool_input = ToolInput(
        tool_name="HassTurnOn", tool_args={"name": "Licht", "area": "Schlafzimmer"},
        id="call-1",
    )
    await manager.async_send_event(
        "phone", "assist_event",
        {"type": "intent-progress", "data": {"chat_log_delta": {"tool_calls": [tool_input]}}},
    )
    await manager.async_send_event(
        "phone", "assist_event",
        {"type": "tts-end", "data": {"tts_output": {"url": "/api/tts_proxy/reply.mp3"}}},
    )
    await manager.async_send_event("phone", "assist_event", {"type": "run-end", "data": {}})

    assert [message["payload"]["type"] for message in delivered] == [
        "intent-progress", "tts-end", "run-end",
    ]
    assert delivered[0]["payload"]["data"]["chat_log_delta"]["tool_calls"] == [
        {"tool_name": "HassTurnOn", "tool_args": {"name": "Licht", "area": "Schlafzimmer"},
         "id": "call-1", "external": False}
    ]
    assert delivered[1]["payload"]["data"]["tts_output"]["url"] == "/api/tts_proxy/reply.mp3"
    websocket.close.assert_not_awaited()
    manager.async_detach.assert_not_awaited()


@pytest.mark.asyncio
async def test_transport_failure_still_retires_the_broken_session() -> None:
    """HA-aware encoding must preserve genuine transport failure handling."""
    websocket = SimpleNamespace(
        closed=False, send_json=AsyncMock(side_effect=ConnectionResetError), close=AsyncMock()
    )
    session = DeviceSession("phone", websocket, 1)
    manager = object.__new__(RustyManager)
    manager.sessions = {"phone": session}
    manager.async_detach = AsyncMock()

    with pytest.raises(ConnectionError, match="device_channel_unavailable"):
        await manager.async_send_event("phone", "assist_event", {"type": "run-end", "data": {}})

    websocket.close.assert_awaited_once_with(code=1011, message=b"control channel write failed")
    manager.async_detach.assert_awaited_once_with(session)
