"""Recovery after Home Assistant was down: missed changes, reboots, offline devices, wrong clocks."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import Context, CoreState, HomeAssistant, ServiceCall
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.shabbot import links, outage
from custom_components.shabbot.const import DOMAIN, STORAGE_KEY_CONFIG, STORAGE_KEY_HEARTBEAT
from custom_components.shabbot.core import planner
from custom_components.shabbot.manager import ShabbotManager
from custom_components.shabbot.store import starter_config

TZ = ZoneInfo("America/New_York")
type Boot = Callable[..., Awaitable[ShabbotManager]]


def _at(day: int, hour: int, minute: int = 0) -> datetime:
    """October 2026: Shabbat is the 10th, candle lighting Friday 18:06, havdalah ≈ 19:14."""
    return datetime(2026, 10, day, hour, minute, tzinfo=TZ)


def _row(name: str, start: str, end: str, state: str = "on", **extra: Any) -> dict:
    return {"id": name, "entity_id": f"switch.{name}", "state": state, "start": start, "end": end, **extra}


ROWS = [
    _row("outlet", "10:30am", "2pm"),  # should have gone on during the outage
    _row("hotplate", "8am", "10:30am"),  # should have gone off
    _row("early", "6am", "8am"),  # went off before a 9am outage
    _row("fan", "8am", "10am", end_state="leave"),  # due on, then left alone
]
NAMES = [r["id"] for r in ROWS]


@pytest.fixture
def sent() -> list[tuple[str, str]]:
    """The commands the fake switches got."""
    return []


def _fake_switches(hass: HomeAssistant, calls: list[tuple[str, str]]) -> None:
    async def _handle(call: ServiceCall) -> None:
        if hass.states.is_state(call.data["entity_id"], "unavailable"):
            return  # Home Assistant doesn't pass commands to unavailable entities
        state = call.service.removeprefix("turn_")
        calls.append((call.data["entity_id"].split(".")[1], state))
        hass.states.async_set(call.data["entity_id"], state, context=call.context)

    for service in ("turn_on", "turn_off"):
        hass.services.async_register("switch", service, _handle)


@pytest.fixture
def boot(hass: HomeAssistant, freezer: FrozenDateTimeFactory, hass_storage: dict, sent: list,
         monkeypatch: pytest.MonkeyPatch) -> Boot:
    async def _boot(now: datetime, alive: datetime | None, states: dict[str, str], *, rebooted: bool = False,
                    rows: list[dict] | None = None, protect: bool = True, modes: list | None = None,
                    boot_id: str | None = "new", **settings: Any) -> ShabbotManager:
        monkeypatch.setattr(outage, "read_boot_id", lambda: boot_id)
        config = starter_config({"dry_run": False, "candle_lighting_min": 18, **settings})
        config["routines"]["day_standard"]["actions"] = ROWS if rows is None else rows
        config["devices"] = {f"switch.{n}": {"protect": protect} for n in NAMES}
        config["modes"] = modes or []
        hass_storage[STORAGE_KEY_CONFIG] = {"version": 1, "key": STORAGE_KEY_CONFIG, "data": config}
        if alive:
            hass_storage[STORAGE_KEY_HEARTBEAT] = {"version": 1, "key": STORAGE_KEY_HEARTBEAT, "data": {
                "alive": alive.isoformat(), "boot_id": "old" if rebooted else boot_id}}
        freezer.move_to(now)
        await hass.config.async_set_time_zone("America/New_York")
        hass.config.latitude, hass.config.longitude, hass.config.elevation = 40.6501, -73.94958, 18
        for name, state in states.items():
            hass.states.async_set(f"switch.{name}", state)
        hass.set_state(CoreState.starting)
        entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data={})
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        _fake_switches(hass, sent)  # after setup, which registers the real switch services
        assert sent == []  # nothing until Home Assistant has started
        hass.set_state(CoreState.running)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done()
        return entry.runtime_data
    return _boot


async def _minutes(hass: HomeAssistant, freezer: FrozenDateTimeFactory, count: int) -> None:
    for _ in range(count):
        freezer.tick(timedelta(seconds=60))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()


def _kinds(m: ShabbotManager, kind: str) -> list[str]:
    return [e["message"] for e in m.store.activity if e["kind"] == kind]


async def test_restart_sends_missed_changes(boot: Boot, sent: list) -> None:
    states = {"outlet": "off", "hotplate": "on", "early": "on", "fan": "off"}
    m = await boot(_at(10, 11), _at(10, 9), states)
    # "early" went off on time and was turned on since; the fan's "on" (8am) was before the outage.
    assert sorted(sent) == [("hotplate", "off"), ("outlet", "on")]
    (message,) = _kinds(m, "outage")
    assert message == "ShabBOT wasn't running from 9:00 AM to 11:00 AM; set 2 devices"


async def test_row_missed_entirely_is_replayed(boot: Boot, sent: list) -> None:
    await boot(_at(10, 11), _at(10, 1, 10), {"outlet": "on", "hotplate": "off", "early": "off", "fan": "off"})
    assert sent == [("fan", "on")]


async def test_power_cut_resends_the_last_off(boot: Boot, sent: list) -> None:
    # Friday night to Saturday 11am. Every state is sent, even those that already look right.
    m = await boot(_at(10, 11), _at(10, 9), {"outlet": "on", "hotplate": "off", "early": "on", "fan": "off"},
                   rebooted=True)
    assert sorted(sent) == [("early", "off"), ("hotplate", "off"), ("outlet", "on")]
    assert "the machine rebooted (perhaps a power cut)" in _kinds(m, "outage")[0]


async def test_no_boot_id_is_an_ordinary_restart(boot: Boot, sent: list) -> None:
    await boot(_at(10, 11), _at(10, 10, 58), {"outlet": "on", "hotplate": "on", "early": "on", "fan": "off"},
               boot_id=None)
    assert sent == []


async def test_first_run_has_no_outage(boot: Boot, sent: list) -> None:
    m = await boot(_at(10, 11), None, {"outlet": "off", "hotplate": "on"})
    assert sent == [("outlet", "on")]
    assert _kinds(m, "outage") == []


@pytest.mark.parametrize("rebooted", [False, True])
async def test_after_shabbat(boot: Boot, sent: list, rebooted: bool) -> None:
    """Sunday noon: old missed changes are dropped, but outlets that may have come back on go off."""
    await boot(_at(11, 12), _at(10, 7), {"outlet": "on", "hotplate": "on", "early": "on", "fan": "off"},
               rebooted=rebooted)
    assert sorted(sent) == ([("early", "off"), ("hotplate", "off"), ("outlet", "off")] if rebooted else [])


async def test_weekday_reboot_touches_nothing(boot: Boot, sent: list) -> None:
    await boot(_at(12, 10), _at(12, 9), dict.fromkeys(NAMES, "on"), rebooted=True)
    assert sent == []


@pytest.mark.parametrize("protect", [False, True])
async def test_offline_devices_are_retried(hass: HomeAssistant, boot: Boot, sent: list,
                                           freezer: FrozenDateTimeFactory, protect: bool) -> None:
    m = await boot(_at(10, 11), _at(10, 9), {"outlet": "unavailable", "hotplate": "unavailable"}, protect=protect)
    assert sent == []
    assert "still offline, retrying for 30 min" in _kinds(m, "outage")[0]
    await _minutes(hass, freezer, 5)
    hass.states.async_set("switch.outlet", "off")
    hass.states.async_set("switch.hotplate", "on")
    await _minutes(hass, freezer, 2)
    assert sorted(sent) == [("hotplate", "off"), ("outlet", "on")]  # once each
    assert _kinds(m, "revert") == []
    # Gives up on the rest ("early" and "fan" had nothing to do)
    assert m.outage.pending == {}


async def test_retry_gives_up_after_30_minutes(hass: HomeAssistant, boot: Boot, sent: list,
                                               freezer: FrozenDateTimeFactory) -> None:
    m = await boot(_at(10, 11), _at(10, 9), {"outlet": "on", "hotplate": "unavailable"}, protect=False)
    await _minutes(hass, freezer, 31)
    assert _kinds(m, "error") == ["Still offline 30 minutes after starting, so not set: switch.hotplate"]
    hass.states.async_set("switch.hotplate", "on")
    await _minutes(hass, freezer, 2)
    assert sent == []


async def test_scheduled_change_replaces_a_missed_one(hass: HomeAssistant, boot: Boot, sent: list,
                                                      freezer: FrozenDateTimeFactory) -> None:
    rows = [_row("outlet", "10:30am", "11:03am")]
    await boot(_at(10, 11), _at(10, 9), {"outlet": "unavailable"}, rows=rows, protect=False)
    await _minutes(hass, freezer, 5)
    hass.states.async_set("switch.outlet", "on")
    sent.clear()
    await _minutes(hass, freezer, 1)
    assert sent == [("outlet", "off")]


async def test_dry_run_only_logs(boot: Boot, sent: list) -> None:
    m = await boot(_at(10, 11), _at(10, 9), {"outlet": "off", "hotplate": "on"}, dry_run=True)
    assert sent == []
    assert len(_kinds(m, "dry_run")) == 2
    assert "would set 2 devices" in _kinds(m, "outage")[0]


async def test_vacation_pause_is_left_alone(boot: Boot, sent: list) -> None:
    modes = [{"id": "v", "name": "Away", "enabled": True, "start": None, "end": None}]
    await boot(_at(10, 11), _at(10, 9), {"outlet": "off", "hotplate": "on"}, modes=modes, rebooted=True)
    assert sent == []


async def test_heartbeat_is_saved(hass: HomeAssistant, boot: Boot, hass_storage: dict,
                                  freezer: FrozenDateTimeFactory) -> None:
    await boot(_at(10, 11), None, {})
    await _minutes(hass, freezer, 3)
    beat = hass_storage[STORAGE_KEY_HEARTBEAT]["data"]
    assert datetime.fromisoformat(beat["alive"]) == _at(10, 11, 3)
    assert beat["boot_id"] == "new"


async def test_clock_corrected_after_start(hass: HomeAssistant, boot: Boot, sent: list,
                                           freezer: FrozenDateTimeFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """A Pi without a clock battery starts at the time power was lost, then jumps to the real time."""
    states = {"outlet": "off", "hotplate": "on", "early": "off", "fan": "off"}
    m = await boot(_at(10, 9, 1), _at(10, 9), states, rebooted=True)
    sent.clear()
    before = outage.time.monotonic()
    freezer.move_to(_at(10, 11))
    monkeypatch.setattr(outage.time, "monotonic", lambda: before + 60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("switch.outlet").state == "on"
    assert hass.states.get("switch.hotplate").state == "off"
    assert any("9:01 AM to 11:00 AM" in x for x in _kinds(m, "outage"))


async def test_newer_command_for_the_same_device_wins(hass: HomeAssistant, boot: Boot, sent: list,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    """The hotplate's missed "off" isn't sent when another entity for that device is due on now."""
    monkeypatch.setattr(links, "linked_pairs",
                        lambda *_: [planner.Link("switch.outlet", "switch.hotplate", "device")])
    await boot(_at(10, 11), _at(10, 9), {"outlet": "off", "hotplate": "off"}, rebooted=True)
    assert sent == [("outlet", "on")]


async def test_notification(hass: HomeAssistant, boot: Boot, sent: list) -> None:
    messages: list[str] = []
    hass.services.async_register("notify", "phone", lambda call: messages.append(call.data["message"]))
    await boot(_at(10, 11), _at(9, 23), {"outlet": "off", "hotplate": "on"}, rebooted=True,
               notify_service="notify.phone")
    await hass.async_block_till_done()
    assert messages and messages[0].startswith("ShabBOT wasn't running from Fri 11:00 PM to Sat 11:00 AM")


async def test_manual_change_after_recovery_is_unaffected(hass: HomeAssistant, boot: Boot, sent: list,
                                                          freezer: FrozenDateTimeFactory) -> None:
    await boot(_at(10, 11), _at(10, 9), {"outlet": "on", "hotplate": "on"}, protect=False)
    sent.clear()
    hass.states.async_set("switch.hotplate", "on", context=Context())
    await _minutes(hass, freezer, 3)
    assert sent == []
