"""Check which paired tablet the conversation model is allowed to control."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from homeassistant.core import Context
from homeassistant.helpers import llm

from custom_components.rustyhama import llm_navigation
from custom_components.rustyhama.models import DeviceRecord


@pytest.fixture
def dashboard(monkeypatch):
    kitchen = DeviceRecord("kitchen", "Küchentab", "hash", "test", online=True)
    bedroom = DeviceRecord("bedroom", "Schlafzimmer", "hash", "other", online=True)
    configs = {
        "kitchen": {
            "tabs": [{"id": "weather", "title": "Wetter", "widgets": [{
                "type": "tabbed_card", "tabs": [{
                    "attributes": {"label": "Pollenflug"}, "card": {"id": "pollen"},
                }],
            }]}],
            "app": {"screensaver": {"enabled": True}},
        },
        "bedroom": {"tabs": [{"id": "bed", "title": "Schlafzimmer"}]},
    }
    devices = {device.device_id: device for device in (kitchen, bedroom)}
    registry = {f"ha-{key}": SimpleNamespace(identifiers={("rustyhama", key)}) for key in devices}
    monkeypatch.setattr(llm_navigation.dr, "async_get", lambda hass: SimpleNamespace(async_get=registry.get))
    manager = SimpleNamespace(storage=SimpleNamespace(devices=devices),
        dashboard_config=lambda device: configs[device.device_id],
        async_send_command=AsyncMock(return_value={"success": True}))
    hass = SimpleNamespace(data={"rustyhama": {"manager": manager}})
    api = llm_navigation.DashboardAPI(hass=hass, id="rustyhama", name="RustyHAMA Dashboard")
    context = llm.LLMContext(platform="openai_conversation", context=Context(), language="de-DE",
        assistant="conversation", device_id="ha-kitchen")
    return api, context, manager, configs


async def test_llm_uses_current_profile_on_originating_tablet(dashboard):
    api, context, manager, configs = dashboard
    instance = await api.async_get_api_instance(context)
    assert '"open:weather/pollen": "Wetter / Pollenflug"' in instance.api_prompt
    assert "Schlafzimmer" not in instance.api_prompt
    (tool,) = instance.tools
    input = llm.ToolInput(tool.name, {"action": "open:weather/pollen"})
    assert (await tool.async_call(api.hass, input, context))["success"]
    manager.async_send_command.assert_awaited_once_with(
        "kitchen", "set_active_tab", {"tab_id": "weather/pollen"}, timeout=3
    )
    manager.async_send_command.reset_mock()
    configs["kitchen"]["tabs"].clear()
    assert not (await tool.async_call(api.hass, input, context))["success"]
    manager.async_send_command.assert_not_awaited()


async def test_llm_has_no_remote_tablet_control_for_other_sources(dashboard):
    api, context, manager, _configs = dashboard
    for device_id in (None, "non-rusty-tablet"):
        instance = await api.async_get_api_instance(replace(context, device_id=device_id))
        assert not instance.tools and not instance.api_prompt
    tool = (await api.async_get_api_instance(context)).tools[0]
    input = llm.ToolInput(tool.name, {"action": "open:weather/pollen"})
    assert not (await tool.async_call(api.hass, input, replace(context, device_id="ha-bedroom")))["success"]
    manager.storage.devices["kitchen"].online = False
    assert not (await tool.async_call(api.hass, input, context))["success"]
    manager.async_send_command.assert_not_awaited()


async def test_llm_can_start_the_configured_local_screensaver(dashboard):
    api, context, manager, _configs = dashboard
    (tool,) = (await api.async_get_api_instance(context)).tools
    input = llm.ToolInput(tool.name, {"action": "screensaver:on"})
    assert (await tool.async_call(api.hass, input, context))["success"]
    manager.async_send_command.assert_awaited_once_with(
        "kitchen", "set_screensaver", {"state": "on"}, timeout=3
    )
