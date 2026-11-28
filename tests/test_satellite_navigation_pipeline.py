"""Exercise navigation in Home Assistant's actual Assist pipeline."""

from dataclasses import replace
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

from homeassistant.components.assist_pipeline import PipelineStage, async_get_pipeline
from homeassistant.components.assist_pipeline.pipeline import PipelineRun
from homeassistant.components.homeassistant.const import DATA_EXPOSED_ENTITIES
from homeassistant.components.homeassistant.exposed_entities import ExposedEntities
from homeassistant.setup import async_setup_component

from custom_components.rustyhama import assist_satellite
from custom_components.rustyhama.models import DeviceRecord


async def test_satellite_routes_tabs_and_allows_normal_assist(hass, monkeypatch):
    exposed = ExposedEntities(hass)
    await exposed.async_initialize()
    hass.data[DATA_EXPOSED_ENTITIES] = exposed
    assert await async_setup_component(hass, "assist_pipeline", {})
    selected = replace(
        async_get_pipeline(hass), stt_engine="test", stt_language="de", tts_engine="test",
        conversation_language="de",
    )
    monkeypatch.setattr(assist_satellite, "async_get_pipeline", lambda *args: selected)
    stages = PipelineRun
    if not hasattr(stages, "recognize_intent"):
        stages = import_module(
            "homeassistant.components.assist_pipeline.default_pipeline"
        )._DefaultPipelineProcessor
    stt = AsyncMock()
    tts = AsyncMock()
    fallback = AsyncMock(return_value=("Kalenderantwort", False))
    monkeypatch.setattr(stages, "prepare_speech_to_text", AsyncMock())
    monkeypatch.setattr(stages, "speech_to_text", stt)
    monkeypatch.setattr(stages, "prepare_recognize_intent", AsyncMock())
    monkeypatch.setattr(stages, "recognize_intent", fallback)
    monkeypatch.setattr(stages, "prepare_text_to_speech", AsyncMock())
    monkeypatch.setattr(stages, "text_to_speech", tts)

    device = DeviceRecord("kitchen", "Küchentab", "test", "test", online=True)
    config = {"tabs": [
        {"id": "agenda", "title": "Kalender"},
        {"id": "weather", "title": "Wetter", "widgets": [{
            "type": "tabbed_card", "tabs": [
                {"attributes": {"label": "Pollenflug"}, "card": {"id": "pollen"}},
            ],
        }]},
    ]}
    manager = SimpleNamespace(
        dashboard_config=lambda device: config,
        async_send_command=AsyncMock(return_value={"success": True}),
    )
    satellite = assist_satellite.RustyAssistSatellite(manager, device)
    satellite.hass = hass
    satellite.entity_id = "assist_satellite.kitchen"
    satellite.platform = SimpleNamespace(config_entry=SimpleNamespace(
        async_create_background_task=lambda hass, coro, name: hass.async_create_task(coro, name),
    ))
    events = []
    monkeypatch.setattr(satellite, "_internal_on_pipeline_event", events.append)

    async def audio():
        yield bytes(640)

    for phrase, destination in [
        ("Wechsel bitte zum Tabkalender.", "agenda"),
        ("Zeige mir den Untertab Pollenflug.", "weather/pollen"),
    ]:
        stt.return_value = phrase
        await satellite._async_accept_dashboard_pipeline(
            audio(), PipelineStage.STT, PipelineStage.TTS, None
        )
        assert not [event.data for event in events if event.type == "error"]
        assert events[-1].type == "run-end"
        intent_start = next(event for event in events if event.type == "intent-start")
        intent_end = next(event for event in events if event.type == "intent-end")
        assert intent_start.data["engine"] == "rustyhama"
        assert intent_end.data["processed_locally"]
        manager.async_send_command.assert_awaited_once_with(
            "kitchen", "set_active_tab", {"tab_id": destination}, timeout=3
        )
        tts.assert_awaited_once_with("Geöffnet.")
        manager.async_send_command.reset_mock()
        tts.reset_mock()
        events.clear()
    fallback.assert_not_awaited()

    stt.return_value = "Welche Termine stehen im Kalender?"
    await satellite._async_accept_dashboard_pipeline(
        audio(), PipelineStage.STT, PipelineStage.TTS, None
    )
    assert fallback.await_args.args[0] == "Welche Termine stehen im Kalender?"
    manager.async_send_command.assert_not_awaited()
    tts.assert_awaited_once_with("Kalenderantwort")
