from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
import voluptuous as vol
from homeassistant.exceptions import HomeAssistantError

from custom_components.rustyhama.api import (
    DeviceAssetView,
    DeviceWebSocketView,
    PanelFontView,
    PanelJavaScriptView,
    _configuration_references_path,
)
from custom_components.rustyhama.dashboard_compiler import Compilation
from custom_components.rustyhama.entity import local_privacy_locked
from custom_components.rustyhama.manager import (
    RustyManager,
    client_model,
    normalized_client_capabilities,
)
from custom_components.rustyhama.merge import apply_tab_order, merge_patch, redact_secrets
from custom_components.rustyhama.models import DeviceRecord
from custom_components.rustyhama.protocol import envelope, validate_message
from custom_components.rustyhama.schema import DashboardValidationError, validate_dashboard
from custom_components.rustyhama.select import RustySelect, WakeWordSelect
from custom_components.rustyhama.sensor import SENSORS, RustySensor
from custom_components.rustyhama.switch import RustySwitch


def test_merge_patch_vectors() -> None:
    vectors = json.loads(Path("test-vectors/merge-patch.json").read_text())
    for vector in vectors:
        assert merge_patch(vector["profile"], vector["patch"]) == vector["result"]


def test_partial_tab_order_preserves_unlisted_profile_tabs() -> None:
    config = {
        "tabs": [
            {"id": "overview"},
            {"id": "climate"},
            {"id": "music"},
            {"id": "settings"},
        ],
        "tab_order": ["music", "overview"],
    }
    assert [tab["id"] for tab in apply_tab_order(config)["tabs"]] == [
        "music",
        "overview",
        "climate",
        "settings",
    ]
    assert [tab["id"] for tab in config["tabs"]] == [
        "overview",
        "climate",
        "music",
        "settings",
    ]


def test_protocol_round_trip() -> None:
    message = envelope("heartbeat", {"sequence": 1}, revision=8)
    assert validate_message(message) == message


def test_protocol_rejects_other_version() -> None:
    message = envelope("heartbeat")
    message["version"] = 2
    with pytest.raises(vol.Invalid):
        validate_message(message)


def test_dashboard_validation() -> None:
    assert validate_dashboard({"schema_version": 1, "tabs": [{"id": "a", "widgets": []}]}) == []
    with pytest.raises(DashboardValidationError):
        validate_dashboard({"schema_version": 1, "tabs": []})
    assert validate_dashboard(
        {
            "schema_version": 1,
            "tabs": [{"id": "a", "widgets": []}, {"id": "b", "widgets": []}],
            "tab_order": ["b", "a"],
        }
    ) == []
    with pytest.raises(DashboardValidationError, match="unknown tab ids"):
        validate_dashboard(
            {
                "schema_version": 1,
                "tabs": [{"id": "a", "widgets": []}],
                "tab_order": ["missing"],
            }
        )


def test_secret_redaction_is_recursive() -> None:
    value = redact_secrets({"provider": {"api_key": "secret", "name": "photos"}})
    assert value == {"provider": {"api_key": "**REDACTED**", "name": "photos"}}


def test_live_local_privacy_locks_override_paired_capabilities() -> None:
    """A device can lock and unlock locally without HA changing the flag."""
    device = DeviceRecord(
        "device",
        "Tablet",
        "hash",
        "subentry",
        capabilities={"privacy_locks": {"camera": True, "voice_assist": True}},
    )
    assert local_privacy_locked(device, "camera") is True
    assert local_privacy_locked(device, "voice_assist") is True


@pytest.mark.asyncio
async def test_ha_cannot_enable_a_locally_locked_camera() -> None:
    """The HA entity refuses activation while the physical device lock is set."""
    device = DeviceRecord(
        "device",
        "Tablet",
        "hash",
        "subentry",
        telemetry={"privacy_locks": {"camera": True}},
    )
    entity = RustySwitch(object(), device, "camera_enabled")

    with pytest.raises(HomeAssistantError, match="local device privacy lock"):
        await entity.async_turn_on()

    device.telemetry["privacy_locks"] = {"camera": False, "voice_assist": True}
    assert local_privacy_locked(device, "camera") is False
    assert local_privacy_locked(device, "voice_assist") is True


@pytest.mark.asyncio
async def test_device_wake_word_select_publishes_selected_model() -> None:
    """Every paired device has an explicit server wake-word selector."""
    device = DeviceRecord("device", "Tablet", "hash", "subentry")

    class Storage:
        @staticmethod
        def effective_config(_device: DeviceRecord) -> dict[str, object]:
            return {"voice_assistant": {"active_wake_words": ["okay_nabu"]}}

    class Manager:
        storage = Storage()

        def __init__(self) -> None:
            self.patch: dict[str, object] | None = None

        async def async_update_device_config(
            self, _device_id: str, patch: dict[str, object]
        ) -> None:
            self.patch = patch

    manager = Manager()
    entity = WakeWordSelect(manager, device)
    entity._attr_options = ["okay_nabu", "hey_jarvis"]

    assert entity.current_option == "okay_nabu"
    await entity.async_select_option("hey_jarvis")
    assert manager.patch == {
        "voice_assistant": {"active_wake_words": ["hey_jarvis"]}
    }


def test_audio_route_select_exposes_bluetooth_communication_audio() -> None:
    device = DeviceRecord("device", "Tablet", "hash", "subentry")

    class Storage:
        @staticmethod
        def effective_config(_device: DeviceRecord) -> dict[str, object]:
            return {"voice_assistant": {"audio_route": "bluetooth"}}

    class Manager:
        storage = Storage()

    entity = RustySelect(Manager(), device, "audio_route")

    assert "bluetooth" in entity.options
    assert entity.current_option == "bluetooth"


@pytest.mark.asyncio
async def test_active_tab_select_uses_live_state_and_direct_command() -> None:
    """Active tab has one truth and never republishes the dashboard."""
    device = DeviceRecord(
        "device",
        "Tablet",
        "hash",
        "subentry",
        telemetry={"active_tab_index": 1, "active_tab": "Calendar"},
    )

    class Storage:
        @staticmethod
        def effective_config(_device: DeviceRecord) -> dict[str, object]:
            return {
                "runtime": {"active_tab": "overview"},
                "tabs": [{"id": "overview"}, {"id": "calendar"}],
            }

    class Manager:
        storage = Storage()

        def __init__(self) -> None:
            self.command: tuple[str, str, dict[str, str]] | None = None
            self.patch: dict[str, object] | None = None

        async def async_send_command(
            self, device_id: str, command: str, payload: dict[str, str]
        ) -> dict[str, bool]:
            self.command = (device_id, command, payload)
            return {"success": True}

        async def async_update_device_config(
            self, _device_id: str, patch: dict[str, object]
        ) -> None:
            self.patch = patch

    manager = Manager()
    entity = RustySelect(manager, device, "active_tab")

    assert entity.current_option == "calendar"
    await entity.async_select_option("overview")
    assert manager.command == (
        "device",
        "set_active_tab",
        {"tab_id": "overview"},
    )
    assert manager.patch is None


def test_wake_word_stream_without_match_releases_device() -> None:
    """A dead wake-word stream must not strand Android in the old session."""
    source = Path("custom_components/rustyhama/assist_satellite.py").read_text()
    no_match = source[
        source.index("if result is None:") : source.index("async def speech_audio")
    ]
    assert '"wake-word-timeout"' in no_match
    assert '_async_forward_event("run-end", {})' in no_match
    assert '"wake-word-end"' in no_match


def test_panel_module_can_be_loaded_without_auth_header() -> None:
    assert PanelJavaScriptView.requires_auth is False
    assert PanelFontView.requires_auth is False
    assert Path("custom_components/rustyhama/frontend/MaterialSymbolsOutlined.ttf").is_file()


def test_device_control_channel_uses_only_protocol_heartbeat() -> None:
    """Transport pings must not compete with the protocol liveness check."""
    source = Path("custom_components/rustyhama/api.py").read_text()
    control_view = source[source.index("class DeviceWebSocketView") : source.index("class DeviceStreamView")]
    assert "WebSocketResponse(" in control_view
    assert "heartbeat=" not in control_view
    assert DeviceWebSocketView.requires_auth is False


def test_device_asset_proxy_is_narrow_and_device_authenticated() -> None:
    source = Path("custom_components/rustyhama/api.py").read_text()
    asset = source[
        source.index("class DeviceAssetView") : source.index("class PanelJavaScriptView")
    ]
    assert DeviceAssetView.requires_auth is False
    assert "manager.authenticate(device_id, credential)" in asset
    assert "manager.allowed_entities(device)" in asset
    assert 'parsed.scheme or parsed.netloc' in asset
    assert "_MAX_BYTES + 1" in asset


async def test_device_asset_reads_short_chunks_and_enforces_limit(monkeypatch) -> None:
    from unittest.mock import AsyncMock

    from aiohttp import web

    monkeypatch.setattr(DeviceAssetView, "_MAX_BYTES", 8)
    stream = AsyncMock()
    stream.read.side_effect = [b"abc", b"d", b"efgh", b""]
    assert await DeviceAssetView._read_asset(stream) == b"abcdefgh"
    stream.read.assert_awaited_with(1)

    stream.read.side_effect = [b"abcd", b"efgh", b"i"]
    with pytest.raises(web.HTTPRequestEntityTooLarge):
        await DeviceAssetView._read_asset(stream)


async def test_bare_camera_picture_requires_paired_device_and_entity_scope(monkeypatch) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from aiohttp import web

    from custom_components.rustyhama import api

    manager = Mock()
    manager.allowed_entities.return_value = {"camera.map"}
    monkeypatch.setattr(api, "_manager", lambda _: manager)
    image = AsyncMock(return_value=("image/png", b"map"))
    monkeypatch.setattr(api, "_camera_picture", image)
    request = SimpleNamespace(
        secure=True,
        headers={"Authorization": "RustyHAMA demo.fixture"},
        query={"path": "/api/camera_proxy/camera.other"},
    )
    view = DeviceAssetView()
    with pytest.raises(web.HTTPForbidden):
        await view.get(request)
    request.query["path"] = "/api/camera_proxy/camera.map"
    manager.authenticate.return_value = None
    with pytest.raises(web.HTTPUnauthorized):
        await view.get(request)
    image.assert_not_awaited()
    manager.authenticate.return_value = object()
    response = await view.get(request)
    image.assert_awaited_once_with(manager.hass, "camera.map")
    assert response.body == b"map"
    assert response.content_type == "image/png"


def test_dashboard_asset_path_matching_is_exact() -> None:
    config = {"tabs": [{"widgets": [{"image_url": "/local/family/photo.jpg"}]}]}
    assert _configuration_references_path(
        config, "/local/family/photo.jpg", "/local/family/photo.jpg"
    )
    assert not _configuration_references_path(
        config, "/local/family/photo", "/local/family/photo"
    )
    assert not _configuration_references_path(
        config, "/local/family/photo.jpg/child", "/local/family/photo.jpg/child"
    )


def test_device_protocol_has_one_authoritative_transport() -> None:
    source = Path("custom_components/rustyhama/api.py").read_text()
    manager = Path("custom_components/rustyhama/manager.py").read_text()
    assert "class DeviceMessageView" not in source
    assert "pull_fallback_messages" not in manager
    assert "_queue_fallback" not in manager
    assert "outbox" not in manager


def test_provider_proxies_preserve_android_compatibility_contract() -> None:
    source = Path("custom_components/rustyhama/api.py").read_text()
    immich = source[
        source.index("class ImmichProviderView") : source.index(
            "class MusicAssistantProviderView"
        )
    ]
    music = source[
        source.index("class MusicAssistantProviderView") : source.index(
            "def register_http_views"
        )
    ]
    assert 'for name in ("Accept", "Content-Type")' in immich
    assert 'tail != "imageproxy"' in music
    assert 'tail != "api"' in music
    assert "session.post(" in music
    assert "_external_image" in music
    downstream = music[music.index("downstream =") : music.index("await downstream.prepare")]
    assert "heartbeat=" not in downstream


def test_initial_states_are_json_serializable() -> None:
    class State:
        def as_dict(self) -> dict[str, object]:
            return {
                "entity_id": "media_player.bedroom",
                "attributes": {
                    "media_position_updated_at": datetime(
                        2026, 8, 2, 12, 30, tzinfo=UTC
                    )
                },
            }

    class States:
        @staticmethod
        def get(entity_id: str) -> State | None:
            return State() if entity_id == "media_player.bedroom" else None

    manager = object.__new__(RustyManager)
    manager.hass = type("Hass", (), {"states": States()})()
    compilation = Compilation(
        {}, frozenset({"media_player.bedroom"}), False, "{}"
    )

    values = manager._initial_states(compilation)
    json.dumps(values)
    assert values[0]["attributes"]["media_position_updated_at"] == (
        "2026-08-02T12:30:00+00:00"
    )


def test_last_seen_timestamp_sensor_returns_datetime() -> None:
    device = DeviceRecord("device", "Tablet", "hash", "subentry")
    device.last_seen = "2026-08-02T12:30:00+00:00"
    spec = next(item for item in SENSORS if item.key == "last_seen")

    value = RustySensor(object(), device, spec).native_value

    assert value == datetime(2026, 8, 2, 12, 30, tzinfo=UTC)


def test_linux_pairing_metadata_is_platform_neutral() -> None:
    capabilities = normalized_client_capabilities(
        {
            "platform": "linux",
            "model": "Raspberry Pi Zero 2 W",
            "os_version": "Raspberry Pi OS",
            "architecture": "arm",
            "app_version": "0.1.0",
            "capabilities": {"sensors": ["temperature"]},
        }
    )

    assert capabilities["platform"] == "linux"
    assert capabilities["client_version"] == "0.1.0"
    assert client_model(capabilities) == "Raspberry Pi Zero 2 W"

    device = DeviceRecord(
        "linux-device",
        "Hall display",
        "hash",
        "subentry",
        capabilities=capabilities,
    )
    platform_spec = next(item for item in SENSORS if item.key == "platform")
    assert RustySensor(object(), device, platform_spec).native_value == "linux"


def test_unknown_pairing_platform_is_rejected() -> None:
    with pytest.raises(ValueError, match="unsupported_client_platform"):
        normalized_client_capabilities({"platform": "unknown"})
