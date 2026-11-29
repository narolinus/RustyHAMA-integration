"""Recognize local dashboard commands against the issuing tablet's profile."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .dashboard_compiler import TABBED_CARD_TYPES
from .entity import local_privacy_locked

if TYPE_CHECKING:
    from .manager import RustyManager
    from .models import DeviceRecord

_DE_SUBTAB = r"unter ?ta[bp]|sub ?ta[bp]|unteransicht"
_DE_TAB = r"ta[bpg]|tepp|reiter|ansicht|seite"
_DE_TARGET = (
    r"(?:bitte )?(?:(?:den|die|das|der|dem) )?"
    rf"(?:(?P<subtab>{_DE_SUBTAB}) |(?P<tab>{_DE_TAB}) )?"
    r"(?P<name>.+?)"
)
_NAVIGATION = {
    "de": re.compile(
        r"(?:bitte )?(?:(?P<show>zeig[et]?(?: mir| uns)?)|oeffne|offne|"
        r"(?:wechsle|wechsel|spring[et]?|gehe?) (?:bitte |jetzt )*(?:zu|zum|zur|auf|in)|"
        r"(?:ich )?schalt(?:e)? (?:bitte |jetzt )*(?:um )?(?:zu|zum|zur|auf)|"
        r"(?:du sollst (?:bitte )?)?(?:die ansicht|den tab) "
        r"(?:wechseln|umschalten) (?:zu|zum|zur|auf|in)) "
        + _DE_TARGET + r"(?: um)?(?: bitte)?"
    ),
    "en": re.compile(
        r"(?:please )?(?:(?P<show>show(?: me)?)|open|switch to|go to|jump to) "
        r"(?:the )?(?:(?P<subtab>sub ?tab) |(?P<tab>tab|view|page) )?"
        r"(?P<name>.+?)(?: please)?"
    ),
    "fr": re.compile(
        r"(?:ouvre|(?P<show>affiche|montre(?: moi)?)|passe a|va a) "
        r"(?:(?:le|la|l|au) )?(?:(?P<subtab>sous onglet) |(?P<tab>onglet|vue|page) )?"
        r"(?P<name>.+?)(?: s il te plait)?"
    ),
}
_POSTFIX = re.compile(
    r"(?:bitte )?(?:zu|zum|zur|auf|in) " + _DE_TARGET
    + r" (?:wechseln|springen|gehen|umschalten)(?: bitte)?"
)
_SUBTAB_CORRECTION = re.compile(
    rf"ich meinte (?:(?:den|die|das) )?(?P<subtab>{_DE_SUBTAB}) (?P<name>.+?)(?: bitte)?"
)
_SCREENSAVER = {
    "de": (
        r"(?:(?:aktiviere|starte) (?:den )?bildschirmschoner|"
        r"(?:den )?bildschirmschoner (?:aktivieren|einschalten|starten)|"
        r"schalte (?:den )?bildschirmschoner ein)",
        r"(?:(?:deaktiviere|beende) (?:den )?bildschirmschoner|"
        r"(?:den )?bildschirmschoner (?:deaktivieren|ausschalten|beenden)|"
        r"schalte (?:den )?bildschirmschoner aus)",
    ),
    "en": (
        r"(?:start|enable|activate|turn on) (?:the )?(?:screen ?saver)",
        r"(?:stop|disable|deactivate|turn off) (?:the )?(?:screen ?saver)",
    ),
    "fr": (
        r"(?:active|demarre) (?:l |le )?(?:ecran de veille|economiseur d ecran)",
        r"(?:desactive|arrete) (?:l |le )?(?:ecran de veille|economiseur d ecran)",
    ),
}
_SPEECH = {
    "de": (
        "Geöffnet.",
        "Bildschirmschoner aktiviert.",
        "Bildschirmschoner beendet.",
        "Welchen Tab meinst du?",
        "Das Tablet konnte den Befehl nicht ausführen.",
        "Der Bildschirmschoner ist auf diesem Tablet nicht eingerichtet.",
    ),
    "en": (
        "Opened.",
        "Screen saver started.",
        "Screen saver stopped.",
        "Which tab do you mean?",
        "The tablet could not complete the command.",
        "The screen saver is not configured on this tablet.",
    ),
    "fr": (
        "Ouvert.",
        "Écran de veille activé.",
        "Écran de veille arrêté.",
        "Quel onglet veux-tu ouvrir ?",
        "La tablette n'a pas pu exécuter la commande.",
        "L'écran de veille n'est pas configuré sur cette tablette.",
    ),
}
_UPDATE = {
    "de": "Für Untertabs braucht dieses Gerät RustyHAMA ab Version 0.1.37.",
    "en": "This device needs RustyHAMA 0.1.37 or later to open subtabs.",
    "fr": "Cette tablette doit utiliser RustyHAMA 0.1.37 ou une version ultérieure.",
}
_UNSUPPORTED = {
    "de": "Dieser RustyHAMA-Client unterstützt das Öffnen von Untertabs nicht.",
    "en": "This RustyHAMA client cannot open subtabs.",
    "fr": "Ce client RustyHAMA ne peut pas ouvrir les sous-onglets.",
}
# Common profile names stay usable with the longer spoken forms.
_COMMON_NAMES = (
    ("haus", "hausübersicht", "startseite"),
    ("home", "home overview", "home page"),
    ("accueil", "page d'accueil"),
    ("wetter", "wetterseite", "wetterübersicht"),
    ("musik", "musikkarte", "musikseite", "musikübersicht", "music assistant"),
    (
        "rückblick",
        "radar rückblick",
        "regenradar rückblick",
        "regenradarrückblick",
        "regenbadar rückblick",
    ),
    (
        "vorschau +2 h",
        "vorschau",
        "radarvorschau",
        "regenradar vorschau",
        "regenradarvorschau",
        "vorschau für zwei stunden",
    ),
)


def _normalize(value: str) -> str:
    plain = unicodedata.normalize("NFKD", value.casefold())
    plain = "".join(character for character in plain if not unicodedata.combining(character))
    return " ".join(re.findall(r"[^\W_]+", plain))


def _name(value: str) -> str:
    return " ".join(word for word in _normalize(value).split() if word not in {"und", "and", "et"})


def _names(*values: Any) -> set[str]:
    result = {_name(value) for value in values if isinstance(value, str) and _name(value)}
    for group in _COMMON_NAMES:
        equivalents = {_name(value) for value in group}
        if result & equivalents:
            result.update(equivalents)
    return result


@dataclass(slots=True)
class TabTarget:
    """One selectable destination and its parent main tab."""

    tab_id: str
    label: str
    names: set[str]
    parent_names: set[str]
    subtab_id: str = ""

    @property
    def command_id(self) -> str:
        """Return the path understood by the app."""
        return f"{self.tab_id}/{self.subtab_id}" if self.subtab_id else self.tab_id


def _subtabs(value: Any) -> list[tuple[str, str, set[str]]]:
    if isinstance(value, list):
        return [target for child in value for target in _subtabs(child)]
    if not isinstance(value, dict):
        return []
    if str(value.get("type", "")).lower() not in TABBED_CARD_TYPES:
        return [target for child in value.values() for target in _subtabs(child)]

    targets = []
    defaults = value.get("attributes")
    defaults = defaults if isinstance(defaults, dict) else {}
    for entry in value.get("tabs") or []:
        card = entry.get("card") if isinstance(entry, dict) else None
        if not isinstance(card, dict):
            continue
        overrides = entry.get("attributes")
        attrs = defaults | (overrides if isinstance(overrides, dict) else {})
        if (card_id := card.get("id")) and isinstance(card_id, str):
            label = attrs.get("label") or card.get("title") or card_id
            targets.append((card_id, str(label), _names(attrs.get("label"), card.get("title"), card_id)))
        targets.extend(_subtabs(card))
    return targets


def tab_targets(config: dict[str, Any]) -> list[TabTarget]:
    """Return the available titles and destination IDs of the compiled profile."""
    targets = []
    for index, tab in enumerate(config.get("tabs") or []):
        if not isinstance(tab, dict):
            continue
        tab_id = tab.get("id") or f"tab_{index}"
        label = str(tab.get("title") or tab_id)
        names = _names(tab.get("title"), tab_id)
        targets.append(TabTarget(tab_id, label, names, names))
        targets.extend(
            TabTarget(tab_id, f"{label} / {subtab_label}", names_subtab, names, subtab_id)
            for subtab_id, subtab_label, names_subtab in _subtabs(tab.get("widgets"))
        )
    return targets


def resolve_tabs(
    config: dict[str, Any], name: str, *, subtab: bool, active_tab: str
) -> list[TabTarget]:
    """Resolve a spoken label, including a qualified or locally unique subtab."""
    targets = tab_targets(config)
    wanted = _name(name)
    matches = [item for item in targets if wanted in item.names and (item.subtab_id or not subtab)]
    if not matches:
        for separator in (" in ", " im ", " unter ", " on ", " dans ", " sur "):
            child, found, parent = wanted.rpartition(separator)
            if found:
                parent = re.sub(r"^(?:den|der|dem|das|die|the|le|la|l) ", "", parent)
                matches.extend(
                    item
                    for item in targets
                    if item.subtab_id and child in item.names and parent in item.parent_names
                )
    if not subtab and (top := [item for item in matches if not item.subtab_id]):
        return top
    if len(matches) > 1 and active_tab:
        if local := [item for item in matches if _name(active_tab) in item.parent_names]:
            return local
    return matches


async def async_handle_navigation(
    manager: RustyManager, device: DeviceRecord, text: str, language: str,
    *, explicit_only: bool = False,
) -> tuple[str, bool] | None:
    """Perform a recognized dashboard operation or allow ordinary Assist handling."""
    if local_privacy_locked(device, "voice_assist"):
        return None
    lang = language.replace("_", "-").split("-", 1)[0].lower()
    if lang not in _NAVIGATION:
        return None
    ambiguous = _SPEECH[lang][3]
    text = _normalize(text)
    match = _NAVIGATION[lang].fullmatch(text)
    if not match and lang == "de":
        match = _POSTFIX.fullmatch(text) or _SUBTAB_CORRECTION.fullmatch(text)
    if match:
        config = manager.dashboard_config(device)
        postfix = r" reiter$" if lang == "de" else r" (?:tab|onglet)$"
        name = re.sub(postfix, "", match["name"])
        groups = match.groupdict()
        marked = bool(groups.get("tab") or groups["subtab"] or name != match["name"])
        active_tab = str(device.telemetry.get("active_tab", ""))
        candidates = resolve_tabs(
            config, name, subtab=bool(match["subtab"]), active_tab=active_tab
        )
        # German transcripts can combine the navigation keyword with the tab name.
        if not candidates and lang == "de":
            if prefix := re.match(rf"(?P<subtab>{_DE_SUBTAB})(?=\w)|tab(?=\w)", name):
                marked = True
                candidates = resolve_tabs(
                    config, name[prefix.end():], subtab=bool(match["subtab"] or prefix["subtab"]),
                    active_tab=active_tab,
                )
            elif suffix := re.search(rf"(?<=\w) *(?:(?P<subtab>{_DE_SUBTAB})|tab)$", name):
                marked = True
                candidates = resolve_tabs(
                    config, name[:suffix.start()], subtab=bool(match["subtab"] or suffix["subtab"]),
                    active_tab=active_tab,
                )
        if not candidates or (explicit_only and groups.get("show") and not marked):
            return None
        if len(candidates) > 1:
            return ambiguous, True
        return await async_open_tab(manager, device, candidates[0], lang)
    on, off = (re.fullmatch(pattern, text) for pattern in _SCREENSAVER[lang])
    if on or off:
        return await async_set_screensaver(manager, device, bool(on), lang)
    return None


async def async_open_tab(
    manager: RustyManager, device: DeviceRecord, target: TabTarget, lang: str
) -> tuple[str, bool]:
    """Open a resolved dashboard tab or subtab on the issuing tablet."""
    if target.subtab_id:
        if device.capabilities.get("platform", "android") != "android":
            return _UNSUPPORTED[lang], True
        version = device.telemetry.get("app_version") or device.capabilities.get("client_version")
        if version and (parts := re.match(r"^(\d+)\.(\d+)\.(\d+)", str(version))):
            if tuple(map(int, parts.groups())) < (0, 1, 37):
                return _UPDATE[lang], True
    return await _async_send_navigation(
        manager, device, "set_active_tab", {"tab_id": target.command_id},
        _SPEECH[lang][0], _SPEECH[lang][4],
    )


async def async_set_screensaver(
    manager: RustyManager, device: DeviceRecord, enabled: bool, lang: str
) -> tuple[str, bool]:
    """Change the configured screensaver on the issuing tablet."""
    config = manager.dashboard_config(device)
    screensaver = (config.get("app") or {}).get("screensaver") or config.get("screensaver") or {}
    if enabled and not screensaver.get("enabled"):
        return _SPEECH[lang][5], True
    return await _async_send_navigation(
        manager, device, "set_screensaver", {"state": "on" if enabled else "off"},
        _SPEECH[lang][1 if enabled else 2], _SPEECH[lang][4],
    )


async def _async_send_navigation(
    manager: RustyManager, device: DeviceRecord, command: str, payload: dict[str, str],
    speech: str, failed: str,
) -> tuple[str, bool]:
    if (local_privacy_locked(device, "voice_assist") or not device.online
            or device.acknowledged_revision != device.config_revision):
        return failed, True
    try:
        result = await manager.async_send_command(device.device_id, command, payload, timeout=3)
    except ConnectionError, TimeoutError:
        return failed, True
    return (speech, False) if result.get("success", True) else (failed, True)
