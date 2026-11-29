"""Contract tests for local commands on a paired Assist satellite."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.rustyhama.dashboard_compiler import DashboardCompiler
from custom_components.rustyhama.models import DeviceRecord
from custom_components.rustyhama.voice_navigation import async_handle_navigation


def tabbed(*labels):
    return {
        "type": "tabbed_card",
        "tabs": [
            {"attributes": {"label": label}, "card": {"type": "entities", "id": card_id}}
            for label, card_id in labels
        ],
    }


@pytest.fixture
def tablet():
    return DeviceRecord("kitchen", "Kitchen tablet", "hash", "subentry", online=True)


@pytest.fixture
def manager():
    configs = {
        "kitchen": {
            "tabs": [
                {"id": "home", "title": "Haus"},
                {"id": "agenda", "title": "Kalender"},
                {
                    "id": "weather",
                    "title": "Wetter",
                    "widgets": [tabbed(
                        ("Vorschau +2 h", "nowcast"), ("Sonne & Mond", "sky"),
                        ("Rückblick", "radar-history"), ("Pollenflug", "pollen"),
                    )],
                },
                {"id": "spotify", "title": "Musik"},
                {"id": "office", "title": "Büro", "widgets": [tabbed(("Licht", "office-lights"))]},
                {
                    "id": "cuisine",
                    "title": "Küche",
                    "widgets": [tabbed(("Licht", "kitchen-lights"))],
                },
            ],
            "app": {"screensaver": {"enabled": True}},
        },
        "study": {
            "tabs": [
                {"id": "different-agenda", "title": "Kalender"},
                {"id": "reading", "title": "Lecture", "widgets": [tabbed(("Météo", "meteo"))]},
            ]
        },
    }
    return SimpleNamespace(
        dashboard_config=lambda device: configs[device.device_id],
        async_send_command=AsyncMock(return_value={"success": True}),
    )


@pytest.mark.parametrize(
    ("phrase", "tab_id"),
    [
        ("Wechsel bitte zum Tab Kalender.", "agenda"),
        ("Wechsel bitte zum Tabkalender.", "agenda"),
        ("Zum Kalender wechseln.", "agenda"),
        ("Wechsel zur Hausübersicht.", "home"),
        ("Schalte jetzt um auf das Tab Küche.", "cuisine"),
        ("Du sollst die Ansicht wechseln auf das Tab Küche.", "cuisine"),
        ("Wechsle zum Tag Wetter.", "weather"),
        ("Wechsel zum Tepp-Haus.", "home"),
        ("Zeig mir das Wetter.", "weather"),
        ("Spring zum Musiktab.", "spotify"),
        ("Springt zur Musikkarte!", "spotify"),
        ("Spring zum Tap, Musik!", "spotify"),
        ("Ich schalte jetzt um zum Tap Musik.", "spotify"),
        ("Wechsle zum Musik-Tab.", "spotify"),
        ("Öffne die Musikseite.", "spotify"),
        ("Öffne den Kalender-Tab.", "agenda"),
        ("Zeige mir die Regenradar-Vorschau.", "weather/nowcast"),
        ("Öffne den Untertab Sonne und Mond.", "weather/sky"),
        ("Öffne den Untertabsonne und Mond.", "weather/sky"),
        ("Zeigt mir den Regenbadar-Rückblick.", "weather/radar-history"),
        ("Ich meinte das Sub-Tab Rückblick.", "weather/radar-history"),
        ("Zeige mir das Sub-Tab Pollenflug.", "weather/pollen"),
        ("Zeige mir das Sub-Tap Pollenflug.", "weather/pollen"),
        ("Zeige mir den Pollenflug-Sub-Tab.", "weather/pollen"),
        ("Zeige mir Licht in der Küche.", "cuisine/kitchen-lights"),
    ],
)
async def test_opens_profile_destination(manager, tablet, phrase, tab_id):
    assert await async_handle_navigation(manager, tablet, phrase, "de-DE") == ("Geöffnet.", False)
    manager.async_send_command.assert_awaited_once_with(
        "kitchen", "set_active_tab", {"tab_id": tab_id}, timeout=3
    )


async def test_same_label_routes_to_the_issuing_tablet(manager, tablet):
    other = DeviceRecord("study", "Study tablet", "hash", "other-entry", online=True)
    phrase = "Öffne den Kalender"
    await async_handle_navigation(manager, tablet, phrase, "de")
    await async_handle_navigation(manager, other, phrase, "de")
    assert [call.args for call in manager.async_send_command.await_args_list] == [
        ("kitchen", "set_active_tab", {"tab_id": "agenda"}),
        ("study", "set_active_tab", {"tab_id": "different-agenda"}),
    ]
    assert await async_handle_navigation(manager, other, "Ouvre le sous-onglet Météo.", "fr") == (
        "Ouvert.",
        False,
    )
    assert manager.async_send_command.await_args.args == (
        "study",
        "set_active_tab",
        {"tab_id": "reading/meteo"},
    )


async def test_duplicates_prefer_the_current_main_tab(manager, tablet):
    assert await async_handle_navigation(manager, tablet, "Zeig mir Licht", "de") == (
        "Welchen Tab meinst du?",
        True,
    )
    manager.async_send_command.assert_not_awaited()
    tablet.telemetry["active_tab"] = "Büro"
    await async_handle_navigation(manager, tablet, "Zeig mir Licht", "de")
    assert manager.async_send_command.await_args.args == (
        "kitchen",
        "set_active_tab",
        {"tab_id": "office/office-lights"},
    )


@pytest.mark.parametrize(
    "phrase",
    [
        "Welche Termine stehen im Kalender?",
        "Zeig mir meine Termine im Kalender.",
        "Zeig mir das Wetter morgen.",
        "Wie hoch ist der Pollenflug morgen?",
        "Sagt mir den Pollenflug.",
        "Schalte das Licht in der Küche ein.",
        "Schalte jetzt das Licht in der Küche ein.",
        "Spiel Musik.",
    ],
)
async def test_ordinary_queries_and_home_control_are_not_consumed(manager, tablet, phrase):
    assert await async_handle_navigation(manager, tablet, phrase, "de") is None
    manager.async_send_command.assert_not_awaited()


async def test_screensaver_and_old_android_client(manager, tablet):
    assert await async_handle_navigation(manager, tablet, "Activate the screen saver", "en") == (
        "Screen saver started.",
        False,
    )
    manager.async_send_command.assert_awaited_once_with(
        "kitchen", "set_screensaver", {"state": "on"}, timeout=3
    )
    manager.async_send_command.reset_mock()
    tablet.telemetry["app_version"] = "0.1.36"
    result = await async_handle_navigation(manager, tablet, "Zeig mir die Vorschau.", "de")
    assert result is not None and "0.1.37" in result[0] and result[1]
    manager.async_send_command.assert_not_awaited()


async def test_rejected_or_pending_commands_do_not_report_success(manager, tablet):
    tablet.acknowledged_revision, tablet.config_revision = 2, 3
    failed = ("Das Tablet konnte den Befehl nicht ausführen.", True)
    assert await async_handle_navigation(manager, tablet, "Öffne den Kalender.", "de") == failed
    manager.async_send_command.assert_not_awaited()
    tablet.acknowledged_revision = tablet.config_revision
    manager.async_send_command.side_effect = TimeoutError
    assert await async_handle_navigation(manager, tablet, "Öffne den Kalender.", "de") == failed


def test_unnamed_subtabs_receive_stable_unique_ids():
    compiler = DashboardCompiler(SimpleNamespace(states=SimpleNamespace(async_all=list)))
    widgets = [tabbed(("Fester Tab", "rustyhama_subtab_0"), ("Ohne ID", None))]
    config = {
        "tabs": [
            {"id": "first", "widgets": widgets},
            {"id": "other", "widgets": [tabbed(("Weitere Karte", None))]},
        ]
    }
    first = compiler.compile(config).config
    assert first == compiler.compile(config).config
    actual = [
        entry["card"]["id"]
        for tab in first["tabs"]
        for widget in tab["widgets"]
        for entry in widget["tabs"]
    ]
    assert len(actual) == len(set(actual)) == 3
    assert actual[0] == "rustyhama_subtab_0"
    assert widgets[0]["tabs"][1]["card"]["id"] is None
