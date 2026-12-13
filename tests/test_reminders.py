"""Spoken reminders: which sentences are said and when (core), and speaking them inside Home Assistant."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.shabbot.const import DOMAIN
from custom_components.shabbot.core import astro, jcal, reminders
from custom_components.shabbot.manager import ShabbotManager

TZ = ZoneInfo("America/New_York")
LOC = astro.Location(40.6501, -73.94958, TZ, 18)
MINHAG = jcal.Minhag(candle_lighting_min=18)


def _block(block_id: str, minhag: jcal.Minhag = MINHAG) -> jcal.Block:
    first = date.fromisoformat(block_id)
    return next(b for b in jcal.blocks_between(first - timedelta(days=2), first + timedelta(days=4), LOC, minhag)
                if b.id == block_id)


def _kinds(rs: list[reminders.Reminder]) -> list[str]:
    return [r.kind for r in rs]


# ---------------------------------------------------------------- wording


@pytest.mark.parametrize(("minutes", "said"), [
    (1, "about a minute"), (3, "about a few minutes"), (14, "about fifteen minutes"), (30, "about half an hour"),
    (60, "about an hour"), (90, "about an hour and a half"), (75, "about an hour and fifteen minutes"),
    (120, "about 2 hours"),
])
def test_about_minutes(minutes: int, said: str) -> None:
    assert reminders.about_minutes(minutes) == said


@pytest.mark.parametrize(("hm", "said"), [
    ((18, 8), "at 6:08"), ((18, 0), "at six"), ((18, 2), "a little after six"), ((18, 58), "just before seven"),
    ((12, 30), "at 12:30"),
])
def test_natural_time(hm: tuple[int, int], said: str) -> None:
    assert reminders.natural_time(datetime(2026, 10, 9, *hm, tzinfo=TZ)) == said


def test_holiday_name_drops_the_day_number() -> None:
    assert reminders.holiday_name("Pesach VIII") == "Pesach"
    assert reminders.holiday_name("Rosh Hashana II") == "Rosh Hashana"
    assert reminders.holiday_name("Shmini Atzeret") == "Shmini Atzeret"


# ---------------------------------------------------------------- planning


def test_plain_shabbat() -> None:
    block = _block("2026-10-10")
    night = block.slots[0]
    candle, sunset = night.start, night.anchors["sunset"]
    rs = reminders.plan([block], MINHAG, {})
    assert _kinds(rs) == ["candle"] * 4 + ["candle_now", "shkia", "shkia", "shkia_final", "motzei"]
    assert [r.at for r in rs[:5]] == [candle - timedelta(minutes=m) for m in (60, 30, 15, 5, 0)]
    assert rs[0].text == f"About an hour until candle lighting, {reminders.natural_time(candle)}."
    # Candles are lit 18 minutes before shkia, so only the 15- and 5-minute shkia marks are said.
    assert [r.minutes for r in rs if r.kind == "shkia"] == [15, 5]
    assert rs[7].at == sunset - timedelta(minutes=1)
    assert rs[7].text == "Shkia is in about a minute. Time to stop all melacha."
    assert rs[-1].at == block.end and rs[-1].text == "It's motzei Shabbat. Melacha is permitted."


def test_shabbat_into_yom_tov_prepares_the_next_meal() -> None:
    """Shabbat + Shmini Atzeret: Saturday night isn't a second candle lighting before shkia."""
    block = _block("2026-10-03")
    rs = reminders.plan([block], MINHAG, {})
    saturday = block.slots[2]
    meal = [r for r in rs if r.kind in ("next_meal", "next_meal_now")]
    assert [r.minutes for r in meal] == [60, 30, 15, 5, 0]
    assert meal[-1].at == saturday.start  # Shabbat's havdalah
    assert meal[-1].text == "You can start getting the next meal ready now."
    assert not [r for r in rs if r.kind in ("shkia", "shkia_final") and r.at.date() == saturday.start.date()]
    assert _kinds(rs).count("motzei") == 1 and rs[-1].text == "It's motzei Simchat Torah. Melacha is permitted."


def test_yom_tov_into_shabbat_has_no_motzei_on_friday() -> None:
    """Shavuot 5787 (Fri + Sat): Friday night still lights before shkia, and melacha isn't permitted until Saturday."""
    block = _block("2027-06-11")
    rs = reminders.plan([block], MINHAG, {})
    friday_night = block.slots[2]
    assert friday_night.start < friday_night.anchors["sunset"]
    assert _kinds(rs).count("candle_now") == 2  # Thursday and Friday nights
    assert _kinds(rs).count("shkia_final") == 2
    assert "next_meal" not in _kinds(rs)
    assert _kinds(rs).count("motzei") == 1 and rs[-1].text == "It's motzei Shabbat. Melacha is permitted."


def test_second_yom_tov_night_and_motzei_name() -> None:
    block = _block("2027-04-28")  # Pesach VII + VIII, Wednesday and Thursday
    rs = reminders.plan([block], MINHAG, {})
    assert _kinds(rs).count("candle_now") == 1 and _kinds(rs).count("next_meal_now") == 1
    assert rs[-1].text == "It's motzei Pesach. Melacha is permitted."


def test_switches_marks_and_wording() -> None:
    block = _block("2026-10-10")
    cfg = {
        "groups": {"candle": False, "motzei": False},
        "marks": {"shkia": [10]},
        "final_min": 2,
        "templates": {"candle_now": "", "shkia": "{minutes_words} to shkia on {occasion}", "shkia_final": "Stop {"},
    }
    rs = reminders.plan([block], MINHAG, cfg)
    assert _kinds(rs) == ["shkia", "shkia_final"]  # blank candle_now wording: not said
    assert rs[0].text == "ten minutes to shkia on Shabbat"
    assert rs[1].text == "Shkia is in about a couple of minutes. Time to stop all melacha."  # broken wording falls back


def test_havdalah_minutes_in_minutes_mode() -> None:
    minhag = jcal.Minhag(candle_lighting_min=18, havdalah_mode="minutes", havdalah_minutes=72)
    rs = reminders.plan([_block("2026-10-10", minhag)], minhag, {"templates": {"motzei": "Havdalah, {about} after shkia."}})
    assert rs[-1].text == "Havdalah, about an hour and ten minutes after shkia."


def test_coerce_marks() -> None:
    assert reminders.coerce_marks([5, 60, 5, "30"]) == [60, 30, 5]
    with pytest.raises(ValueError):
        reminders.coerce_marks([0])


# ---------------------------------------------------------------- inside Home Assistant

FRIDAY_AFTERNOON = datetime(2026, 10, 9, 16, 0, tzinfo=TZ)


@pytest.fixture
async def manager(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> ShabbotManager:
    freezer.move_to(FRIDAY_AFTERNOON)
    await hass.config.async_set_time_zone("America/New_York")
    hass.config.latitude, hass.config.longitude, hass.config.elevation = 40.6501, -73.94958, 18
    assert await async_setup_component(hass, "homeassistant", {})
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data={"candle_lighting_min": 18})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    m: ShabbotManager = entry.runtime_data
    m.settings["dry_run"] = False
    return m


def _spoken(hass: HomeAssistant) -> list[ServiceCall]:
    calls: list[ServiceCall] = []

    async def record(call: ServiceCall) -> None:
        calls.append(call)

    hass.services.async_register("tts", "speak", record)
    return calls


async def _advance(hass: HomeAssistant, freezer: FrozenDateTimeFactory, to: datetime) -> None:
    freezer.move_to(to)
    async_fire_time_changed(hass, dt_util.as_utc(to))
    await hass.async_block_till_done()


def _enable(m: ShabbotManager, **extra) -> None:
    m.config["reminders"].update(enabled=True, players=["media_player.kitchen"],
                                 voices=[{"engine_id": "tts.cloud", "language": "en-US", "voice": None}], **extra)
    m.config_changed(reconcile=False)


async def test_reminders_are_spoken_on_time(hass: HomeAssistant, manager: ShabbotManager, freezer) -> None:
    calls = _spoken(hass)
    _enable(manager, lead_s=3)
    candle = manager.upcoming_blocks(3)[0].start
    assert manager.reminders.next[0].kind == "candle"
    first = candle - timedelta(minutes=60, seconds=3)  # an hour before, early by the lead
    await _advance(hass, freezer, first - timedelta(seconds=1))
    assert calls == []
    await _advance(hass, freezer, first)
    assert len(calls) == 1
    assert calls[0].data["entity_id"] == "tts.cloud"
    assert calls[0].data["media_player_entity_id"] == ["media_player.kitchen"]
    assert calls[0].data["message"].startswith("About an hour until candle lighting")
    await _advance(hass, freezer, first + timedelta(seconds=2))
    assert manager.reminders.next[0].minutes == 30  # moved on to the next mark
    assert manager.store.activity[-1]["kind"] == "reminder"


async def test_dry_run_only_logs(hass: HomeAssistant, manager: ShabbotManager, freezer) -> None:
    calls = _spoken(hass)
    _enable(manager)
    manager.settings["dry_run"] = True
    candle = manager.upcoming_blocks(3)[0].start
    await _advance(hass, freezer, candle - timedelta(minutes=60))
    assert calls == []
    assert manager.store.activity[-1]["kind"] == "dry_run"
    assert "About an hour until candle lighting" in manager.store.activity[-1]["message"]


async def test_missed_reminders_are_not_spoken_late(hass: HomeAssistant, manager: ShabbotManager, freezer) -> None:
    candle = manager.upcoming_blocks(3)[0].start
    freezer.move_to(candle - timedelta(minutes=20))  # Home Assistant was down until now
    _enable(manager)
    assert [r.minutes for r in manager.reminders.next] == [15]


async def test_websocket_upcoming_uses_the_draft_and_save_validates(hass: HomeAssistant, manager: ShabbotManager,
                                                                    hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "shabbot/reminders/upcoming",
                                    "reminders": {"groups": {"candle": False}, "templates": {"motzei": "Done."}}})
    result = (await client.receive_json())["result"]["reminders"]
    assert result[0]["kind"] == "candle_now"
    assert result[-1]["kind"] == "motzei" and result[-1]["text"] == "Done."
    assert {"at", "fire_at", "text", "minutes"} <= set(result[0])
    await client.send_json_auto_id({"type": "shabbot/reminders/save", "reminders": {"enabled": True}})
    result = await client.receive_json()
    assert not result["success"] and "speaker" in result["error"]["message"]
    await client.send_json_auto_id({"type": "shabbot/reminders/save", "reminders": {"marks": {"candle": [0]}}})
    assert not (await client.receive_json())["success"]


async def test_websocket_test_speaks_even_in_dry_run(hass: HomeAssistant, manager: ShabbotManager,
                                                     hass_ws_client) -> None:
    calls = _spoken(hass)
    manager.settings["dry_run"] = True
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "shabbot/reminders/test", "text": "It's candle lighting time.",
                                    "reminders": {"players": ["media_player.kitchen"],
                                                  "voices": [{"engine_id": "tts.cloud"}]}})
    assert (await client.receive_json())["success"]
    await hass.async_block_till_done()
    assert [c.data["message"] for c in calls] == ["It's candle lighting time."]


async def test_test_mode_skips_reminders(hass: HomeAssistant, manager: ShabbotManager, freezer) -> None:
    calls = _spoken(hass)
    _enable(manager)
    manager.simulation = {}
    candle = manager.upcoming_blocks(3)[0].start
    await _advance(hass, freezer, candle - timedelta(minutes=60))
    assert calls == []
    assert manager.store.activity[-1]["message"].startswith("Skipped reminder")
