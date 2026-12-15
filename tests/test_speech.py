"""Speaking: the pronunciation list, and saving, unmuting and restoring Sonos, Alexa and Cast speakers."""

from __future__ import annotations

from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.shabbot import speech
from custom_components.shabbot.const import DOMAIN
from custom_components.shabbot.core import pronounce
from custom_components.shabbot.manager import ShabbotManager

# ---------------------------------------------------------------- pronunciation


def test_respell_whole_words_longest_first() -> None:
    words = pronounce.merged({})
    assert pronounce.respell("It's motzei Shabbat. Melacha is permitted.", words) == \
        "It's moht-zay shah-baht. meh-lah-khah is permitted."
    assert pronounce.respell("Shkia soon; shkiaville stays", words) == "shkee-ah soon; shkiaville stays"
    # One pass: a respelling is never respelled again by a shorter word.
    assert pronounce.respell("Yom Tov", {"yom tov": "yohm tov", "tov": "TOV"}) == "yohm tov"


def test_user_rows_override_and_say_as_written() -> None:
    words = pronounce.merged({"Shkia": "shkee-yah", "shabbat": "shabbat", "kugel": "koo-gul"})
    assert pronounce.respell("Shkia, Shabbat, kugel", words) == "shkee-yah, shabbat, koo-gul"


def test_hebrew_voices_are_left_alone() -> None:
    assert pronounce.is_hebrew_voice("he-IL") and pronounce.is_hebrew_voice("iw")
    assert not pronounce.is_hebrew_voice("en-US-AndrewMultilingualNeural")
    assert not pronounce.is_hebrew_voice(None)


def test_coerce_rows() -> None:
    assert pronounce.coerce_rows({" Motzei  Shabbat ": "x", "blank": " "}) == {"motzei shabbat": "x"}
    with pytest.raises(ValueError):
        pronounce.coerce_rows({"<b>": "x"})


# ---------------------------------------------------------------- speakers


@pytest.fixture
async def manager(hass: HomeAssistant) -> ShabbotManager:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data={"candle_lighting_min": 18})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    m: ShabbotManager = entry.runtime_data
    m.settings["dry_run"] = False
    return m


def _player(hass: HomeAssistant, platform: str, name: str, state: str = "idle", **attrs) -> str:
    entry = er.async_get(hass).async_get_or_create("media_player", platform, name, suggested_object_id=name)
    hass.states.async_set(entry.entity_id, state, attrs)
    return entry.entity_id


@pytest.fixture
def calls(hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict]]:
    monkeypatch.setattr(speech, "speaking_seconds", lambda _text: 0)
    seen: list[tuple[str, dict]] = []

    async def record(call: ServiceCall) -> None:
        seen.append((f"{call.domain}.{call.service}", dict(call.data)))

    for domain, service in (("tts", "speak"), ("media_player", "volume_set"), ("media_player", "volume_mute"),
                            ("sonos", "snapshot"), ("sonos", "restore"), ("notify", "alexa_media")):
        hass.services.async_register(domain, service, record)
    return seen


VOICE = [{"engine_id": "tts.cloud", "language": "en-US", "voice": None}]


async def test_volume_mute_and_restore_for_each_kind(hass: HomeAssistant, manager: ShabbotManager, calls) -> None:
    sonos = _player(hass, "sonos", "kitchen", "playing", volume_level=0.2, is_volume_muted=False)
    cast = _player(hass, "cast", "girls_room", "idle", volume_level=0.3, is_volume_muted=True)
    echo = _player(hass, "alexa_media", "echo", "idle", volume_level=0.4, is_volume_muted=False)
    cfg = {"players": [sonos, cast, echo], "voices": VOICE, "volume": 70, "pause_s": 0}
    assert await speech.async_speak(manager, cfg, "Shkia is in about a minute.", "reminder", "reminder")
    names = [c[0] for c in calls]
    assert names == ["sonos.snapshot", "media_player.volume_mute", "media_player.volume_set", "notify.alexa_media",
                     "tts.speak", "sonos.restore", "media_player.volume_set", "media_player.volume_mute",
                     "media_player.volume_set"]
    assert calls[0][1] == {"entity_id": [sonos], "with_group": True}
    assert calls[1][1] == {"entity_id": [cast], "is_volume_muted": False}  # only the muted one
    assert calls[2][1] == {"entity_id": [sonos, cast, echo], "volume_level": 0.7}
    # Alexa speaks in its own voice, with the respelling; the others get the TTS engine.
    assert calls[3][1] == {"message": "shkee-ah is in about a minute.", "target": [echo], "data": {"type": "announce"}}
    assert calls[4][1]["media_player_entity_id"] == [sonos, cast]
    assert calls[4][1]["message"] == "shkee-ah is in about a minute."
    # Sonos comes back from its snapshot; the Cast and Echo get their volume and mute back.
    assert calls[6][1] == {"entity_id": cast, "volume_level": 0.3}
    assert calls[7][1] == {"entity_id": cast, "is_volume_muted": True}
    assert calls[8][1] == {"entity_id": echo, "volume_level": 0.4}


async def test_nothing_to_put_back(hass: HomeAssistant, manager: ShabbotManager, calls) -> None:
    sonos = _player(hass, "sonos", "kitchen", "playing", volume_level=0.2, is_volume_muted=False)
    cast_off = _player(hass, "cast", "boys", "off")  # an off player hides its volume; nothing known to restore
    cfg = {"players": [sonos, cast_off], "voices": VOICE, "volume": None}
    assert await speech.async_speak(manager, cfg, "It's candle lighting time.", "reminder", "reminder")
    assert [c[0] for c in calls] == ["tts.speak"]  # Sonos announces over its music by itself


async def test_hebrew_voice_gets_the_text_as_written(hass: HomeAssistant, manager: ShabbotManager, calls) -> None:
    cast = _player(hass, "cast", "kitchen", "idle", volume_level=0.3, is_volume_muted=False)
    voices = [{"engine_id": "tts.hila", "language": "he-IL", "voice": None},
              {"engine_id": "tts.cloud", "language": "en-US", "voice": None}]
    manager.config["pronunciations"] = {"omer": "OH-mer"}
    cfg = {"players": [cast], "voices": voices, "volume": None, "pause_s": 0}
    await speech.async_speak(manager, cfg, "Tonight is the 8th night of the Omer", "Omer", "omer")
    assert [c[1]["message"] for c in calls] == ["Tonight is the 8th night of the Omer",
                                                "Tonight is the 8th night of the OH-mer"]


async def test_alexa_only_needs_no_engine(hass: HomeAssistant, manager: ShabbotManager, calls) -> None:
    echo = _player(hass, "alexa_media", "echo", "idle", volume_level=0.4, is_volume_muted=False)
    cfg = {"players": [echo], "voices": [], "volume": None}
    assert await speech.async_speak(manager, cfg, "Motzei Shabbat", "reminder", "reminder")
    assert calls == [("notify.alexa_media", {"message": "moht-zay shah-baht", "target": [echo],
                                             "data": {"type": "announce"}})]


async def test_restores_even_when_speaking_fails(hass: HomeAssistant, manager: ShabbotManager, calls) -> None:
    cast = _player(hass, "cast", "kitchen", "idle", volume_level=0.3, is_volume_muted=False)

    async def broken(call: ServiceCall) -> None:
        raise RuntimeError("speaker offline")

    hass.services.async_register("tts", "speak", broken)
    cfg = {"players": [cast], "voices": VOICE, "volume": 80}
    assert not await speech.async_speak(manager, cfg, "Hi", "reminder", "reminder")
    assert calls[-1] == ("media_player.volume_set", {"entity_id": cast, "volume_level": 0.3})
    assert manager.store.activity[-1]["kind"] == "error"


async def test_pronunciations_websocket(hass: HomeAssistant, manager: ShabbotManager, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "shabbot/pronunciations/preview", "text": "Motzei Shabbat",
                                    "rows": {"motzei shabbat": "mot-zy shah-bus"}})
    assert (await client.receive_json())["result"] == {"spoken": "mot-zy shah-bus"}
    await client.send_json_auto_id({"type": "shabbot/pronunciations/save", "rows": {"Kugel": "koo-gul"}})
    assert (await client.receive_json())["result"] == {"kugel": "koo-gul"}
    assert manager.config["pronunciations"] == {"kugel": "koo-gul"}
    await client.send_json_auto_id({"type": "shabbot/pronunciations/save", "rows": {"<x>": "y"}})
    assert not (await client.receive_json())["success"]


async def test_can_speak(hass: HomeAssistant, manager: ShabbotManager) -> None:
    echo = _player(hass, "alexa_media", "echo")
    cast = _player(hass, "cast", "kitchen")
    assert speech.can_speak(manager, {"players": [echo], "voices": []})
    assert not speech.can_speak(manager, {"players": [echo, cast], "voices": []})
    assert speech.can_speak(manager, {"players": [echo, cast], "voices": VOICE})
    assert not speech.can_speak(manager, {"players": [], "voices": VOICE})


async def test_google_home_resume_takes_the_cast_speakers(hass: HomeAssistant, manager: ShabbotManager,
                                                          calls) -> None:
    async def record(call: ServiceCall) -> None:
        calls.append((f"{call.domain}.{call.service}", dict(call.data)))

    hass.services.async_register("script", "google_home_resume", record)
    manager.settings["google_home_resume"] = True
    cast = _player(hass, "cast", "kitchen", "playing", volume_level=0.3, is_volume_muted=True)
    other = _player(hass, "unifiprotect", "doorbell", "idle", volume_level=1.0, is_volume_muted=False)
    voices = [{"engine_id": "tts.hila", "language": "he-IL", "voice": None}, VOICE[0]]
    cfg = {"players": [cast, other], "voices": voices, "volume": 60, "pause_s": 0}
    assert await speech.async_speak(manager, cfg, "Omer tonight", "Omer", "omer")
    by_name = {}
    for name, data in calls:
        by_name.setdefault(name, []).append(data)
    # Our volume change only touches the other speaker, and only it gets its volume back from us.
    assert by_name["media_player.volume_set"] == [{"entity_id": [other], "volume_level": 0.6},
                                                  {"entity_id": other, "volume_level": 1.0}]
    # We still unmute the Cast speaker first and mute it again afterwards.
    assert by_name["media_player.volume_mute"] == [{"entity_id": [cast], "is_volume_muted": False},
                                                   {"entity_id": cast, "is_volume_muted": True}]
    # The script gets both voices, the first one waiting for the second, with its volume.
    assert by_name["script.google_home_resume"] == [{"action": [
        {"action": "tts.speak", "target": {"entity_id": "tts.hila"}, "extra": {"volume": 0.6, "wait": True},
         "data": {"media_player_entity_id": [cast], "message": "Omer tonight", "cache": True, "language": "he-IL"}},
        {"action": "tts.speak", "target": {"entity_id": "tts.cloud"}, "extra": {"volume": 0.6},
         "data": {"media_player_entity_id": [cast], "message": "oh-mer tonight", "cache": True,
                  "language": "en-US"}},
    ]}]
    # The other speaker is spoken to directly.
    assert [d["media_player_entity_id"] for d in by_name["tts.speak"]] == [[other], [other]]


async def test_without_the_script_cast_is_spoken_to_directly(hass: HomeAssistant, manager: ShabbotManager,
                                                             calls) -> None:
    cast = _player(hass, "cast", "kitchen", "idle", volume_level=0.3, is_volume_muted=False)
    assert speech.resume_players(manager, [cast]) == []
    assert await speech.async_speak(manager, {"players": [cast], "voices": VOICE, "volume": None}, "Hi", "x", "x")
    assert [c[0] for c in calls] == ["tts.speak"]


async def test_google_home_resume_is_off_by_default(hass: HomeAssistant, manager: ShabbotManager, calls) -> None:
    async def record(call: ServiceCall) -> None:
        calls.append((f"{call.domain}.{call.service}", dict(call.data)))

    hass.services.async_register("script", "google_home_resume", record)
    cast = _player(hass, "cast", "kitchen", "idle", volume_level=0.3, is_volume_muted=False)
    assert manager.settings.get("google_home_resume") is False
    assert speech.resume_players(manager, [cast]) == []
    assert await speech.async_speak(manager, {"players": [cast], "voices": VOICE, "volume": None}, "Hi", "x", "x")
    assert [c[0] for c in calls] == ["tts.speak"]


async def test_vacation_pause_skips_announcements(hass: HomeAssistant, manager: ShabbotManager, calls) -> None:
    cast = _player(hass, "cast", "kitchen", "idle", volume_level=0.3, is_volume_muted=False)
    cfg = {"players": [cast], "voices": VOICE, "volume": None}
    manager.config["modes"] = [{"id": "v", "name": "Vacation", "enabled": True, "start": None, "end": None}]
    assert not await speech.async_speak(manager, cfg, "Hi", "Omer night 3", "omer")
    assert calls == []
    assert manager.store.activity[-1]["message"] == "Skipped Omer night 3: ShabBOT is paused for Vacation"
    # A test from the panel still plays.
    assert await speech.async_speak(manager, cfg, "Hi", "Omer night 3", "omer", force=True)
    assert [c[0] for c in calls] == ["tts.speak"]
