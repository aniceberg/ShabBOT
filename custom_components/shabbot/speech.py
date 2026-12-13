"""Speaking a sentence on speakers with a text-to-speech engine (the Omer and the reminders share this)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .manager import ShabbotManager

SERVICE_TIMEOUT = 60


def tts_call(voice: dict[str, Any], players: list[str], text: str) -> tuple[str, str, dict[str, Any]]:
    """The service call that speaks `text`: `tts.speak` for TTS entities, `tts.<engine>_say` for legacy engines."""
    engine = voice["engine_id"]
    if engine.startswith("tts."):
        service = "speak"
        data: dict[str, Any] = {"entity_id": engine, "media_player_entity_id": players}
    else:
        service = f"{engine}_say"
        data = {"entity_id": players}
    data.update(message=text, cache=True)
    if voice.get("language"):
        data["language"] = voice["language"]
    if voice.get("voice"):
        data["options"] = {"voice": voice["voice"]}
    return "tts", service, data


async def async_speak(m: ShabbotManager, cfg: dict[str, Any], text: str, label: str, log_kind: str,
                      force: bool = False) -> bool:
    """Say `text` on cfg's players with each of cfg's voices in turn, at cfg's volume.

    `force` (a panel test) ignores dry run. Returns True when it was spoken.
    """
    players = list(cfg.get("players") or [])
    voices = [v for v in cfg.get("voices") or [] if v.get("engine_id")]
    if not players or not voices:
        m.log("error", f"{label}: choose at least one speaker and a text-to-speech engine")
        return False
    if m.settings.get("dry_run") and not force:
        m.log("dry_run", f"Would announce {label} on {', '.join(players)}: {text}")
        return False
    pause = float(cfg.get("pause_s") or 0)
    try:
        async with asyncio.timeout(SERVICE_TIMEOUT + len(voices) * pause):
            if cfg.get("volume") is not None:
                await m.hass.services.async_call("media_player", "volume_set", {
                    "entity_id": players, "volume_level": round(float(cfg["volume"]) / 100, 2)}, blocking=True)
            for i, voice in enumerate(voices):
                if i:
                    await asyncio.sleep(pause)
                domain, service, data = tts_call(voice, players, text)
                await m.hass.services.async_call(domain, service, data, blocking=True)
    except Exception as err:  # noqa: BLE001 - a speaker failure must not stop the engine
        m.log("error", f"{label}: announcement failed: {err}")
        return False
    m.log(log_kind, f"Announced {label}{' (test)' if force else ''}: {text}")
    return True
