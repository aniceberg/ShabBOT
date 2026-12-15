"""Speaking a sentence on speakers with a text-to-speech engine (the Omer and the reminders share this).

Before speaking, ShabBOT unmutes the speakers and sets the announcement volume. Afterwards it puts back
what it changed:

- Sonos: `sonos.snapshot` before and `sonos.restore` after, which brings back the volume, mute and
  whatever was playing. (Sonos already plays text-to-speech as an announcement over the music.)
- Alexa (Alexa Media Player): Echo speakers can't play Home Assistant's text-to-speech audio, so the
  sentence goes through `notify.alexa_media` as an announcement, in Alexa's own voice. Alexa resumes
  its music itself; ShabBOT puts back the volume and mute.
- Google Cast: when the "Resume music on Google speakers" setting is on and TheFes's Google Home Resume
  script (script.google_home_resume) is installed, the announcement is handed to it. It saves what the speaker was playing, sets the announcement volume,
  waits for the speech to end and resumes the music. Without it, the volume and mute are put back but
  music doesn't resume. https://github.com/TheFes/Google-Home-Resume
- Everything else: the volume and mute are put back.

Text for a voice that isn't Hebrew (and for Alexa) goes through the pronunciation list first.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.components.media_player import DATA_COMPONENT as MEDIA_PLAYERS
from homeassistant.helpers import entity_registry as er

from .core import pronounce

if TYPE_CHECKING:
    from .manager import ShabbotManager

_LOGGER = logging.getLogger(__name__)
SERVICE_TIMEOUT = 60
SONOS = "sonos"
ALEXA = "alexa_media"
CAST = "cast"
RESUME_SCRIPT = "google_home_resume"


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


def speaking_seconds(text: str) -> float:
    """About how long a sentence takes to say, to know when to put the speakers back."""
    return max(6.0, len(text.split()) * 0.5 + 3.0, len(text) / 12 + 3.0)


@dataclass(slots=True)
class Saved:
    """What a speaker was like before the announcement."""

    entity_id: str
    platform: str
    volume: float | None = None
    muted: bool | None = None
    snapshot: bool = False


def _platform(m: ShabbotManager, entity_id: str) -> str:
    entry = er.async_get(m.hass).async_get(entity_id)
    return entry.platform if entry else ""


def _current(m: ShabbotManager, entity_id: str) -> tuple[float | None, bool | None]:
    """Volume and mute. A player that is off hides them from its state, so ask the entity itself."""
    state = m.hass.states.get(entity_id)
    attrs = state.attributes if state else {}
    volume, muted = attrs.get("volume_level"), attrs.get("is_volume_muted")
    if volume is None or muted is None:
        component = m.hass.data.get(MEDIA_PLAYERS)
        entity = component.get_entity(entity_id) if component else None
        if entity is not None:
            volume = entity.volume_level if volume is None else volume
            muted = entity.is_volume_muted if muted is None else muted
    return (float(volume) if isinstance(volume, (int, float)) else None,
            bool(muted) if isinstance(muted, bool) else None)


async def _call(m: ShabbotManager, domain: str, service: str, data: dict[str, Any], what: str) -> bool:
    if not m.hass.services.has_service(domain, service):
        return False
    try:
        async with asyncio.timeout(SERVICE_TIMEOUT):
            await m.hass.services.async_call(domain, service, data, blocking=True)
    except Exception as err:  # noqa: BLE001 - a speaker failure must not stop the announcement
        _LOGGER.warning("Couldn't %s: %s", what, err)
        return False
    return True


async def prepare(m: ShabbotManager, players: list[str], volume: int | None,
                  own_volume: list[str] | None = None) -> list[Saved]:
    """Save what we're about to change, then unmute and set the announcement volume.

    Players in `own_volume` (handed to Google Home Resume) get their volume set and put back by that script.
    """
    saved = []
    for entity_id in players:
        vol, muted = _current(m, entity_id)
        saved.append(Saved(entity_id, _platform(m, entity_id), None if entity_id in (own_volume or ()) else vol, muted))
    # Sonos announces over the music by itself, so a snapshot is only needed when we change volume or mute.
    sonos = [s for s in saved if s.platform == SONOS and (volume is not None or s.muted)]
    if sonos and await _call(m, SONOS, "snapshot", {"entity_id": [s.entity_id for s in sonos], "with_group": True},
                             "save the Sonos speakers"):
        for s in sonos:
            s.snapshot = True
    muted = [s.entity_id for s in saved if s.muted]
    if muted:
        await _call(m, "media_player", "volume_mute", {"entity_id": muted, "is_volume_muted": False},
                    "unmute the speakers")
    ours = [p for p in players if p not in (own_volume or ())]
    if volume is not None and ours:
        await _call(m, "media_player", "volume_set", {"entity_id": ours, "volume_level": _level(volume)},
                    "set the announcement volume")
    return saved


def _level(volume: int) -> float:
    return round(max(0, min(100, volume)) / 100, 2)


def resume_players(m: ShabbotManager, players: list[str]) -> list[str]:
    """The Google speakers Google Home Resume will look after, if it's turned on and installed."""
    if not m.settings.get("google_home_resume") or not m.hass.services.has_service("script", RESUME_SCRIPT):
        return []
    return [p for p in players if _platform(m, p) == CAST]


def resume_call(calls: list[tuple[str, str, dict[str, Any]]], volume: int | None) -> dict[str, Any]:
    """The data for script.google_home_resume: our speech calls as its actions, one after another."""
    actions = []
    for i, (domain, service, data) in enumerate(calls):
        data = dict(data)
        item: dict[str, Any] = {"action": f"{domain}.{service}", "target": {"entity_id": data.pop("entity_id")},
                                "data": data}
        extra: dict[str, Any] = {}
        if volume is not None:
            extra["volume"] = _level(volume)
        if i < len(calls) - 1:
            extra["wait"] = True  # finish this voice before the next one starts
        if extra:
            item["extra"] = extra
        actions.append(item)
    return {"action": actions}


async def restore(m: ShabbotManager, saved: list[Saved], volume_changed: bool) -> None:
    """Put back what `prepare` changed."""
    sonos = [s.entity_id for s in saved if s.snapshot]
    if sonos:
        await _call(m, SONOS, "restore", {"entity_id": sonos, "with_group": True}, "restore the Sonos speakers")
    for s in saved:
        if s.snapshot:
            continue
        if volume_changed and s.volume is not None:
            await _call(m, "media_player", "volume_set", {"entity_id": s.entity_id, "volume_level": s.volume},
                        f"put back the volume of {s.entity_id}")
        if s.muted:
            await _call(m, "media_player", "volume_mute", {"entity_id": s.entity_id, "is_volume_muted": True},
                        f"mute {s.entity_id} again")


def can_speak(m: ShabbotManager, cfg: dict[str, Any]) -> bool:
    """There are speakers, and an engine for any that aren't Alexa (which speaks in its own voice)."""
    players = list(cfg.get("players") or [])
    needs_engine = any(_platform(m, p) != ALEXA for p in players)
    return bool(players) and (not needs_engine or any(v.get("engine_id") for v in cfg.get("voices") or []))


async def async_speak(m: ShabbotManager, cfg: dict[str, Any], text: str, label: str, log_kind: str,
                      force: bool = False) -> bool:
    """Say `text` on cfg's players with each of cfg's voices in turn, at cfg's volume, then put the speakers back.

    `force` (a panel test) ignores dry run. Returns True when it was spoken.
    """
    players = list(cfg.get("players") or [])
    voices = [v for v in cfg.get("voices") or [] if v.get("engine_id")]
    alexa = [p for p in players if _platform(m, p) == ALEXA]
    others = [p for p in players if p not in alexa]
    if not players or (others and not voices):
        m.log("error", f"{label}: choose at least one speaker and a text-to-speech engine")
        return False
    if (mode := m.vacation()) and not force:
        m.log(log_kind, f"Skipped {label}: ShabBOT is paused for {mode['name']}")
        return False
    if m.settings.get("dry_run") and not force:
        m.log("dry_run", f"Would announce {label} on {', '.join(players)}: {text}")
        return False
    words = pronounce.merged(m.config.get("pronunciations"))
    pause = float(cfg.get("pause_s") or 0)
    volume = cfg.get("volume")
    resume = resume_players(m, others)
    plain = [p for p in others if p not in resume]
    saved = await prepare(m, players, volume, resume)
    sentences = [text if pronounce.is_hebrew_voice(v.get("language")) else pronounce.respell(text, words)
                 for v in voices]
    spoken = 0.0

    async def speak_plain() -> None:
        nonlocal spoken
        for i, (voice, said) in enumerate(zip(voices, sentences, strict=True)):
            if i:
                await asyncio.sleep(pause)
            domain, service, data = tts_call(voice, plain, said)
            await m.hass.services.async_call(domain, service, data, blocking=True)
            spoken = speaking_seconds(said)

    async def speak_resume() -> None:
        # Blocks until the speech has ended and the music is back.
        data = resume_call([tts_call(v, resume, said) for v, said in zip(voices, sentences, strict=True)], volume)
        await m.hass.services.async_call("script", RESUME_SCRIPT, data, blocking=True)

    try:
        async with asyncio.timeout(SERVICE_TIMEOUT * 3 + len(voices) * pause):
            if alexa:
                said = pronounce.respell(text, words)
                await m.hass.services.async_call("notify", ALEXA, {
                    "message": said, "target": alexa, "data": {"type": "announce"}}, blocking=True)
                spoken = speaking_seconds(said) + 2  # Alexa's chime comes first
            await asyncio.gather(*([speak_plain()] if plain else []), *([speak_resume()] if resume else []))
        if any(s.snapshot or s.muted or (volume is not None and s.volume is not None) for s in saved):
            await asyncio.sleep(spoken)  # let the sentence finish before turning the volume back
    except Exception as err:  # noqa: BLE001 - a speaker failure must not stop the engine
        m.log("error", f"{label}: announcement failed: {err}")
        return False
    finally:
        await restore(m, saved, volume is not None)
    m.log(log_kind, f"Announced {label}{' (test)' if force else ''}: {text}")
    return True
