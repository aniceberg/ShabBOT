"""End-to-end behaviour inside Home Assistant: executor, protection, overrides."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import Context, Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.shabbot.const import DOMAIN
from custom_components.shabbot.manager import ShabbotManager

TZ = ZoneInfo("America/New_York")
# Friday 2026-10-09, Shabbat Bereshit. Sunset ≈ 18:24, candle lighting 18:06, havdalah Sat ≈ 19:14.
FRIDAY_AFTERNOON = datetime(2026, 10, 9, 16, 0, tzinfo=TZ)

DEVICES = ["chandelier", "bedroom", "hotplate"]


def _action(aid: str, entity: str, start: str, end: str, state: str = "on") -> dict:
    return {"id": aid, "entity_id": entity, "state": state, "start": start, "end": end}


@pytest.fixture
async def manager(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> ShabbotManager:
    freezer.move_to(FRIDAY_AFTERNOON)
    await hass.config.async_set_time_zone("America/New_York")
    hass.config.latitude, hass.config.longitude, hass.config.elevation = 40.6501, -73.94958, 18
    assert await async_setup_component(hass, "input_boolean", {"input_boolean": {d: {} for d in DEVICES}})
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data={"candle_lighting_min": 18})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    m: ShabbotManager = entry.runtime_data
    m.config["routines"]["fri_standard"]["actions"] = [
        _action("a1", "input_boolean.chandelier", "sunset+18m", "11:45pm"),
        _action("a2", "input_boolean.hotplate", "sunset", "sunset+2h"),
    ]
    m.config["routines"]["baseline"]["actions"] = [
        _action("b1", "input_boolean.bedroom", "block_start", "block_end", state="off"),
        _action("b2", "input_boolean.chandelier", "block_start", "block_end", state="off"),
    ]
    m.settings.update(dry_run=False, grace_seconds=4)
    m.config_changed(reconcile=False)
    await hass.async_block_till_done()
    return m


async def _advance(hass: HomeAssistant, freezer: FrozenDateTimeFactory, to: datetime | timedelta) -> None:
    if isinstance(to, timedelta):
        freezer.tick(to)
    else:
        freezer.move_to(to)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def _user_toggle(hass: HomeAssistant, entity: str, on: bool) -> None:
    """Simulate someone flipping a switch (a context ShabBOT didn't create)."""
    await hass.services.async_call("input_boolean", "turn_on" if on else "turn_off",
                                   {"entity_id": f"input_boolean.{entity}"}, blocking=True, context=Context())
    await hass.async_block_till_done()


def _state(hass: HomeAssistant, entity: str) -> str:
    return hass.states.get(f"input_boolean.{entity}").state


def _block_times(m: ShabbotManager):
    (block,) = m.upcoming_blocks(3)
    night = block.slots[0]
    return block, night.anchors["sunset"]


async def test_location_uses_home_assistant_time_zone(hass: HomeAssistant, manager: ShabbotManager) -> None:
    """The zone comes from HA as an object, and follows a change to HA's zone."""
    assert manager.location.tzinfo is dt_util.get_default_time_zone()
    assert manager.now().tzinfo is dt_util.get_default_time_zone()

    await hass.config.async_set_time_zone("Asia/Jerusalem")
    assert str(manager.location.tzinfo) == "Asia/Jerusalem"
    assert str(manager.now().tzinfo) == "Asia/Jerusalem"
    assert manager.status()["location"]["time_zone"] == "Asia/Jerusalem"


async def test_entities_created(hass: HomeAssistant, manager: ShabbotManager) -> None:
    assert hass.states.get("binary_sensor.shabbot_issur_melacha").state == "off"
    candle = hass.states.get("sensor.shabbot_next_candle_lighting").state
    assert candle.startswith("2026-10-09T22:06")  # 18:06 EDT in UTC
    assert hass.states.get("select.shabbot_mode").state == "Normal"
    assert hass.states.get("switch.shabbot_dry_run").state == "off"
    assert hass.states.get("calendar.shabbot_shabbat_yom_tov").attributes["message"] == "Shabbat"


async def test_executor_follows_schedule(hass: HomeAssistant, manager: ShabbotManager,
                                         freezer: FrozenDateTimeFactory) -> None:
    block, sunset = _block_times(manager)
    await _user_toggle(hass, "bedroom", True)
    await _user_toggle(hass, "chandelier", True)
    await _advance(hass, freezer, block.start + timedelta(seconds=1))
    assert hass.states.get("binary_sensor.shabbot_issur_melacha").state == "on"
    assert _state(hass, "bedroom") == "off"  # baseline
    assert _state(hass, "chandelier") == "off"
    await _advance(hass, freezer, sunset + timedelta(seconds=1))
    assert _state(hass, "hotplate") == "on"
    await _advance(hass, freezer, sunset + timedelta(minutes=18, seconds=1))
    assert _state(hass, "chandelier") == "on"
    await _advance(hass, freezer, sunset + timedelta(hours=2, seconds=1))
    assert _state(hass, "hotplate") == "off"  # one-shot end state
    await _advance(hass, freezer, datetime(2026, 10, 9, 23, 45, 1, tzinfo=TZ))
    assert _state(hass, "chandelier") == "off"  # baseline takes over again


async def test_dry_run_changes_nothing(hass: HomeAssistant, manager: ShabbotManager,
                                       freezer: FrozenDateTimeFactory) -> None:
    manager.settings["dry_run"] = True
    _, sunset = _block_times(manager)
    await _advance(hass, freezer, sunset + timedelta(minutes=18, seconds=1))
    assert _state(hass, "chandelier") == "off"
    assert any(e["kind"] == "dry_run" and e["entity_id"] == "input_boolean.chandelier"
               for e in manager.store.activity)


async def test_protection_reverts_after_grace(hass: HomeAssistant, manager: ShabbotManager,
                                              freezer: FrozenDateTimeFactory) -> None:
    block, _ = _block_times(manager)
    await _advance(hass, freezer, block.start + timedelta(minutes=5))
    await _user_toggle(hass, "bedroom", True)
    await _advance(hass, freezer, timedelta(seconds=2))
    assert _state(hass, "bedroom") == "on"  # still within grace window
    await _advance(hass, freezer, timedelta(seconds=3))
    assert _state(hass, "bedroom") == "off"
    assert manager.store.activity[-1]["kind"] == "revert"


async def test_protection_poll_catches_missed_events(hass: HomeAssistant, manager: ShabbotManager,
                                                     freezer: FrozenDateTimeFactory) -> None:
    block, _ = _block_times(manager)
    await _advance(hass, freezer, block.start + timedelta(minutes=5))
    # Write state directly (no state_changed listener path through a service) and drop pending reverts.
    hass.states.async_set("input_boolean.bedroom", "on", context=Context())
    await hass.async_block_till_done()
    manager._cancel_revert("input_boolean.bedroom")
    await _advance(hass, freezer, timedelta(seconds=61))
    assert hass.states.get("input_boolean.bedroom").state == "off"


async def test_no_protection_outside_issur(hass: HomeAssistant, manager: ShabbotManager,
                                           freezer: FrozenDateTimeFactory) -> None:
    await _user_toggle(hass, "bedroom", True)
    await _advance(hass, freezer, timedelta(seconds=10))
    assert _state(hass, "bedroom") == "on"


async def test_flip_pattern_override(hass: HomeAssistant, manager: ShabbotManager,
                                     freezer: FrozenDateTimeFactory) -> None:
    manager.config["devices"]["input_boolean.bedroom"] = {
        "override": {"detector": "flip_pattern", "count": 3, "window_s": 6}, "override_minutes": 20}
    manager.config_changed(reconcile=False)
    block, _ = _block_times(manager)
    await _advance(hass, freezer, block.start + timedelta(seconds=1))
    await _advance(hass, freezer, timedelta(minutes=5))
    for on in (True, False, True):
        await _user_toggle(hass, "bedroom", on)
        await _advance(hass, freezer, timedelta(seconds=1))
    assert "input_boolean.bedroom" in manager.overrides
    await _advance(hass, freezer, timedelta(minutes=10))
    assert _state(hass, "bedroom") == "on"  # housekeeper is cleaning
    await _advance(hass, freezer, timedelta(minutes=11))
    assert "input_boolean.bedroom" not in manager.overrides
    assert _state(hass, "bedroom") == "off"  # re-asserted when the override expired


async def test_persistence_override(hass: HomeAssistant, manager: ShabbotManager,
                                    freezer: FrozenDateTimeFactory) -> None:
    manager.config["devices"]["input_boolean.bedroom"] = {
        "override": {"detector": "persistence", "count": 3, "window_s": 120}}
    manager.config_changed(reconcile=False)
    block, _ = _block_times(manager)
    await _advance(hass, freezer, block.start + timedelta(minutes=5))
    for _ in range(2):
        await _user_toggle(hass, "bedroom", True)
        await _advance(hass, freezer, timedelta(seconds=5))
        assert _state(hass, "bedroom") == "off"
    await _user_toggle(hass, "bedroom", True)  # third time: intentional
    await _advance(hass, freezer, timedelta(seconds=5))
    assert _state(hass, "bedroom") == "on"
    assert "input_boolean.bedroom" in manager.overrides


async def test_zwave_triple_tap_override(hass: HomeAssistant, manager: ShabbotManager,
                                         freezer: FrozenDateTimeFactory) -> None:
    base = {"device_id": "dev1", "command_class": 91, "value": "KeyPressed3x"}
    manager.config["devices"]["input_boolean.bedroom"] = {"override": {
        "detector": "event",
        "start": {"event_type": "zwave_js_value_notification", "data": {**base, "property_key": "001"}},
        "end": {"event_type": "zwave_js_value_notification", "data": {**base, "property_key": "002"}},
    }, "override_group": ["input_boolean.chandelier"]}
    manager.config_changed(reconcile=False)
    block, _ = _block_times(manager)
    await _advance(hass, freezer, block.start + timedelta(minutes=5))
    # Triple-tap up: the switch's local control turns the load on, and the scene event arrives.
    await _user_toggle(hass, "bedroom", True)
    hass.bus.async_fire("zwave_js_value_notification", {**base, "property_key": "001", "node_id": 7})
    await _advance(hass, freezer, timedelta(seconds=10))
    assert _state(hass, "bedroom") == "on"
    assert set(manager.overrides) == {"input_boolean.bedroom", "input_boolean.chandelier"}
    # A different paddle/press count is ignored.
    hass.bus.async_fire("zwave_js_value_notification", {**base, "property_key": "002", "value": "KeyPressed"})
    await hass.async_block_till_done()
    assert "input_boolean.bedroom" in manager.overrides
    # Triple-tap down ends it early and re-asserts.
    hass.bus.async_fire("zwave_js_value_notification", {**base, "property_key": "002"})
    await _advance(hass, freezer, timedelta(seconds=1))
    assert manager.overrides == {}
    assert _state(hass, "bedroom") == "off"


async def test_storm_guard(hass: HomeAssistant, manager: ShabbotManager, freezer: FrozenDateTimeFactory) -> None:
    manager.settings.update(storm_max_reverts=3, storm_window_min=10)
    block, _ = _block_times(manager)
    await _advance(hass, freezer, block.start + timedelta(minutes=5))
    for _ in range(4):
        await _user_toggle(hass, "bedroom", True)
        await _advance(hass, freezer, timedelta(seconds=5))
    assert manager.paused.get("input_boolean.bedroom") == "storm"
    assert _state(hass, "bedroom") == "on"
    assert any(e["kind"] == "storm" for e in manager.store.activity)


async def test_restart_mid_shabbat_reconciles(hass: HomeAssistant, manager: ShabbotManager,
                                              freezer: FrozenDateTimeFactory) -> None:
    _, sunset = _block_times(manager)
    freezer.move_to(sunset + timedelta(minutes=30))
    await manager.async_reconcile("test restart")
    await hass.async_block_till_done()
    assert _state(hass, "chandelier") == "on"
    assert _state(hass, "hotplate") == "on"
    assert _state(hass, "bedroom") == "off"


async def test_skip_meal_only_once(hass: HomeAssistant, manager: ShabbotManager,
                                   freezer: FrozenDateTimeFactory) -> None:
    await hass.services.async_call(DOMAIN, "skip_slot", {"slot": "2026-10-10/night"}, blocking=True)
    await hass.async_block_till_done()
    _, sunset = _block_times(manager)
    await _advance(hass, freezer, sunset + timedelta(minutes=20))
    assert _state(hass, "chandelier") == "off"
    _, instances = manager.plan(datetime(2026, 10, 17).date(), datetime(2026, 10, 17).date())
    nxt = next(i for i in instances if i.target.key == "2026-10-17/night")
    assert nxt.routine and nxt.routine["id"] == "fri_standard"


async def test_websocket_plan_and_routine_save(hass: HomeAssistant, manager: ShabbotManager, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "shabbot/plan", "start": "2026-10-01", "end": "2026-10-31"})
    res = await client.receive_json()
    assert res["success"]
    keys = {i["key"] for i in res["result"]["instances"]}
    assert "2026-10-10/night" in keys
    await client.send_json_auto_id({"type": "shabbot/routine/save", "routine": {
        "name": "Bad", "part": "night", "actions": [{"entity_id": "light.x", "state": "on",
                                                      "start": "sunsett", "end": "midnight"}]}})
    res = await client.receive_json()
    assert not res["success"] and "Unknown time" in res["error"]["message"]
    await client.send_json_auto_id({"type": "shabbot/preview", "expr": "sunset+18m", "part": "night"})
    res = await client.receive_json()
    assert res["result"]["time"].startswith("2026-10-09T18:4")


async def test_websocket_rejects_backwards_routine(hass: HomeAssistant, manager: ShabbotManager, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    routine = {"name": "Backwards", "part": "night", "actions": [
        {"entity_id": "light.x", "state": "on", "start": "slot_end", "end": "slot_start"}]}
    await client.send_json_auto_id({"type": "shabbot/routine/save", "routine": routine})
    res = await client.receive_json()
    assert not res["success"] and "never after the start time" in res["error"]["message"]
    await client.send_json_auto_id({"type": "shabbot/routine/check", "part": "night",
                                    "actions": [{"start": "sunset", "end": "sunrise"}]})
    res = await client.receive_json()
    (check,) = res["result"]
    assert check["first"]["start"].startswith("2026-10-09T18:2")
    assert check["first"]["end"].startswith("2026-10-10T07:0") and check["first"]["next_day"]
    assert check["next_day"] == check["total"] and not check["always_invalid"]


async def test_early_shabbat_setting_moves_candle_lighting(hass: HomeAssistant, manager: ShabbotManager,
                                                           hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "shabbot/settings/save", "settings": {
        "early_shabbat": True, "early_shabbat_time": "19:00", "early_shabbat_after": "19:15"}})
    assert (await client.receive_json())["success"]
    await client.send_json_auto_id({"type": "shabbot/plan", "start": "2027-06-25", "end": "2027-06-26"})
    (block,) = (await client.receive_json())["result"]["blocks"]
    assert block["start"].startswith("2027-06-25T19:00") and block["normal_start"].startswith("2027-06-25T20:1")
    await client.send_json_auto_id({"type": "shabbot/settings/save", "settings": {"early_shabbat_time": "7pm"}})
    assert not (await client.receive_json())["success"]


async def test_every_day_baseline_row_runs_each_morning(hass: HomeAssistant, manager: ShabbotManager,
                                                        freezer: FrozenDateTimeFactory, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    baseline = {**manager.config["routines"]["baseline"], "actions": [
        {"entity_id": "input_boolean.hotplate", "state": "on", "start": "7:00am", "end": "10:00am", "repeat": "day"}]}
    await client.send_json_auto_id({"type": "shabbot/routine/save", "routine": baseline})
    res = await client.receive_json()
    assert res["success"] and res["result"]["actions"][0]["repeat"] == "day"
    # Meal routines don't repeat: the field is dropped on save.
    meal = {**manager.config["routines"]["fri_standard"], "actions": [
        {"entity_id": "input_boolean.hotplate", "state": "on", "start": "sunset", "end": "midnight", "repeat": "day"}]}
    await client.send_json_auto_id({"type": "shabbot/routine/save", "routine": meal})
    assert "repeat" not in (await client.receive_json())["result"]["actions"][0]

    # Pesach 2027 + Shabbat: Thu, Fri, Sat. The device comes on each morning at 7.
    freezer.move_to(datetime(2027, 4, 21, 12, 0, tzinfo=TZ))
    manager.config["routines"]["fri_standard"]["actions"] = []
    manager.rebuild()
    for day in (22, 23, 24):
        await _advance(hass, freezer, datetime(2027, 4, day, 7, 0, 1, tzinfo=TZ))
        assert _state(hass, "hotplate") == "on", day
        await _advance(hass, freezer, datetime(2027, 4, day, 10, 0, 1, tzinfo=TZ))
        assert _state(hass, "hotplate") == "off", day


async def test_routine_rows_store_device_lists(hass: HomeAssistant, manager: ShabbotManager, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    routine = {**manager.config["routines"]["fri_standard"], "actions": [
        {"entity_id": "input_boolean.chandelier", "state": "on", "start": "sunset", "end": "11pm"},
        {"entity_ids": ["input_boolean.hotplate", "input_boolean.bedroom"], "state": "on",
         "start": "sunset", "end": "sunset+2h"}]}
    await client.send_json_auto_id({"type": "shabbot/routine/save", "routine": routine})
    res = await client.receive_json()
    assert [a["entity_ids"] for a in res["result"]["actions"]] == [
        ["input_boolean.chandelier"], ["input_boolean.hotplate", "input_boolean.bedroom"]]
    assert all("entity_id" not in a for a in res["result"]["actions"])
    await client.send_json_auto_id({"type": "shabbot/routine/save", "routine": {
        **routine, "actions": [{"entity_ids": [], "state": "on", "start": "sunset", "end": "11pm"}]}})
    res = await client.receive_json()
    assert not res["success"] and "at least one device" in res["error"]["message"]


async def test_routines_reorder(hass: HomeAssistant, manager: ShabbotManager, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    ids = list(manager.config["routines"])
    wanted = [ids[1], ids[0], "missing"]
    await client.send_json_auto_id({"type": "shabbot/routines/reorder", "routine_ids": wanted})
    res = await client.receive_json()
    assert res["success"]
    assert res["result"] == list(manager.config["routines"]) == [ids[1], ids[0], *ids[2:]]
    await client.send_json_auto_id({"type": "shabbot/config"})
    assert (await client.receive_json())["result"]["config"]["routine_order"] == res["result"]



async def test_simulation_api_switches_devices_even_in_dry_run(hass: HomeAssistant, manager: ShabbotManager,
                                                               hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    manager.settings["dry_run"] = True  # the test still moves real devices
    await client.send_json_auto_id({"type": "shabbot/simulate/steps", "start": "2026-10-09T17:00",
                                    "end": "2026-10-10T21:00"})
    steps = (await client.receive_json())["result"]
    chandelier_on = next(s for s in steps for c in s["commands"]
                         if c["entity_id"] == "input_boolean.chandelier" and c["state"] == "on")
    assert chandelier_on["commands"][0]["expr"] == "sunset+18m"

    await client.send_json_auto_id({"type": "shabbot/simulate/apply", "commands": chandelier_on["commands"]})
    assert not (await client.receive_json())["success"]  # only while test mode runs
    await client.send_json_auto_id({"type": "shabbot/simulate/start"})
    assert (await client.receive_json())["success"]
    await client.send_json_auto_id({"type": "shabbot/simulate/apply", "commands": chandelier_on["commands"]})
    assert (await client.receive_json())["success"]
    assert _state(hass, "chandelier") == "on"
    assert manager.status()["simulation"]

    await client.send_json_auto_id({"type": "shabbot/simulate/stop"})
    assert (await client.receive_json())["success"]
    await hass.async_block_till_done()
    assert _state(hass, "chandelier") == "off"  # back to how it was before the test
    assert not manager.status()["simulation"]


async def test_simulation_pauses_schedule_and_protection(hass: HomeAssistant, manager: ShabbotManager,
                                                         freezer: FrozenDateTimeFactory) -> None:
    block, _ = _block_times(manager)
    await _advance(hass, freezer, block.start - timedelta(minutes=5))
    manager.start_simulation()
    await manager.async_simulate_apply([{"entity_id": "input_boolean.bedroom", "state": "on"}])
    # Shabbat starts mid-test: the baseline "off" isn't sent and nothing is reverted.
    await _advance(hass, freezer, block.start + timedelta(seconds=1))
    await _advance(hass, freezer, timedelta(minutes=2))
    assert _state(hass, "bedroom") == "on"
    manager.stop_simulation()
    await hass.async_block_till_done()
    assert _state(hass, "bedroom") == "off"  # the schedule now wants it off
    with pytest.raises(ValueError, match="can't run during"):
        manager.start_simulation()


async def test_simulation_restores_and_expires(hass: HomeAssistant, manager: ShabbotManager,
                                               freezer: FrozenDateTimeFactory) -> None:
    manager.start_simulation()
    await manager.async_simulate_apply([{"entity_id": "input_boolean.hotplate", "state": "on"}])
    assert _state(hass, "hotplate") == "on"
    await _advance(hass, freezer, timedelta(minutes=31))
    assert not manager.simulating
    assert _state(hass, "hotplate") == "off"  # no schedule before Shabbat: back to how it was


async def _one_light_two_entities(hass: HomeAssistant, manager: ShabbotManager) -> None:
    """Make chandelier and bedroom behave like Friday's Stairwell: one light shown as two entities.

    They share a device and a name, and switching either switches the other (a fresh context, as a
    physical device reporting back does). The meal turns one on; the baseline keeps the other off.
    """
    entry = MockConfigEntry(domain="zwave_js")
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(config_entry_id=entry.entry_id, identifiers={("zwave_js", "1")})
    reg = er.async_get(hass)
    for e in ("input_boolean.chandelier", "input_boolean.bedroom"):
        reg.async_update_entity(e, device_id=device.id, name="Stairwell")
    await hass.async_block_till_done()

    @callback
    def mirror(event: Event) -> None:
        new = event.data["new_state"]
        other = "input_boolean.bedroom" if event.data["entity_id"] == "input_boolean.chandelier" else \
            "input_boolean.chandelier"
        if new is not None and hass.states.get(other).state != new.state:
            hass.async_create_task(hass.services.async_call(
                "input_boolean", f"turn_{new.state}", {"entity_id": other}, context=Context()))

    from homeassistant.helpers.event import async_track_state_change_event
    async_track_state_change_event(hass, ["input_boolean.chandelier", "input_boolean.bedroom"], mirror)
    manager.config["routines"]["fri_standard"]["actions"] = [
        _action("s3", "input_boolean.chandelier", "sunset", "midnight-2H")]
    manager.config["routines"]["baseline"]["actions"] = [
        _action("b9", "input_boolean.bedroom", "block_start", "block_end", state="off")]
    manager.config_changed(reconcile=False)
    await hass.async_block_till_done()


async def test_linked_entities_with_opposite_schedules_do_not_flicker(
        hass: HomeAssistant, manager: ShabbotManager, freezer: FrozenDateTimeFactory) -> None:
    await _one_light_two_entities(hass, manager)
    block, sunset = _block_times(manager)
    await _advance(hass, freezer, block.start + timedelta(minutes=1))  # baseline keeps it off
    await _advance(hass, freezer, sunset + timedelta(seconds=1))  # the meal turns the other entity on
    for _ in range(12):  # five minutes of grace periods and polls
        await _advance(hass, freezer, timedelta(seconds=30))
    kinds = [e["kind"] for e in manager.store.activity]
    assert "revert" not in kinds
    conflicts = [e for e in manager.store.activity if e["kind"] == "storm"]
    assert len(conflicts) == 1 and "control the same device" in conflicts[0]["message"]
    assert manager.paused.get("input_boolean.bedroom") == "conflict"  # the baseline side stops fighting
    assert _state(hass, "chandelier") == _state(hass, "bedroom") == "on"  # the meal's change stands


async def test_conflicts_api_reports_linked_rows(hass: HomeAssistant, manager: ShabbotManager,
                                                 hass_ws_client) -> None:
    await _one_light_two_entities(hass, manager)
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "shabbot/conflicts"})
    res = (await client.receive_json())["result"]
    assert len(res) == 1 and res[0]["kind"] == "device" and res[0]["count"] >= 40
    sides = {s["routine_id"]: s for s in (res[0]["a"], res[0]["b"])}
    assert sides["fri_standard"]["row"] == 0 and sides["baseline"]["row"] == 0
    assert sides["fri_standard"]["name"] == "Stairwell"

    # A draft that switches the meal row to the same entity as the baseline: layering, not a conflict.
    draft = {**manager.config["routines"]["fri_standard"], "actions": [
        {"entity_ids": ["input_boolean.bedroom"], "state": "on", "start": "sunset", "end": "midnight-2H"},
        {"entity_ids": [], "state": "on", "start": "sunset", "end": "11pm"}]}  # unfinished row is skipped
    await client.send_json_auto_id({"type": "shabbot/conflicts", "routine": draft})
    assert (await client.receive_json())["result"] == []

    # A new, unsaved row keeps its place: row 2 of the draft.
    draft["actions"][0]["entity_ids"] = ["input_boolean.hotplate"]
    draft["actions"][1] = {"entity_ids": ["input_boolean.chandelier"], "state": "on", "start": "sunset",
                           "end": "11pm"}
    await client.send_json_auto_id({"type": "shabbot/conflicts", "routine": draft})
    (c,) = (await client.receive_json())["result"]
    side = c["a"] if c["a"]["routine_id"] == "fri_standard" else c["b"]
    assert side["row"] == 1 and side["action_id"] == "__row1"


async def _silent_zwave_switch(hass: HomeAssistant, manager: ShabbotManager) -> list[dict]:
    """Make bedroom behave like an HS-WS100+ shown as a light: a press at the wall turns it on, but HA only
    hears a Central Scene event. A zwave_js.refresh_value call reads the real state. Returns the calls made."""
    entry = MockConfigEntry(domain="zwave_js")
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(config_entry_id=entry.entry_id, identifiers={("zwave_js", "53")})
    reg = er.async_get(hass)
    reg.async_update_entity("input_boolean.bedroom", device_id=device.id)  # the switch_as_x light
    reg.async_get_or_create("switch", "zwave_js", "53-37-0-currentValue", config_entry=entry,
                            device_id=device.id, suggested_object_id="girls_light")
    calls: list[dict] = []
    real_state = {"on": False}

    async def refresh_value(call) -> None:
        calls.append(dict(call.data))
        if real_state["on"]:
            await hass.services.async_call("input_boolean", "turn_on", {"entity_id": "input_boolean.bedroom"},
                                           context=Context())

    hass.services.async_register("zwave_js", "refresh_value", refresh_value)
    manager.real_state = real_state  # type: ignore[attr-defined]
    manager.zwave_device_id = device.id  # type: ignore[attr-defined]
    manager.config_changed(reconcile=False)
    await hass.async_block_till_done()
    return calls


def _press(hass: HomeAssistant, device_id: str, scene: str = "001", value: str = "KeyPressed") -> None:
    hass.bus.async_fire("zwave_js_value_notification", {
        "device_id": device_id, "node_id": 53, "command_class": 91, "property_key": scene, "value": value})


async def test_press_on_silent_switch_is_read_back_and_reverted(
        hass: HomeAssistant, manager: ShabbotManager, freezer: FrozenDateTimeFactory) -> None:
    calls = await _silent_zwave_switch(hass, manager)
    block, _ = _block_times(manager)
    await _advance(hass, freezer, block.start + timedelta(minutes=5))
    manager.real_state["on"] = True  # someone presses the paddle up; HA still shows off
    for value in ("KeyHeldDown", "KeyReleased", "KeyPressed"):
        _press(hass, manager.zwave_device_id, value=value)
        await _advance(hass, freezer, timedelta(seconds=0.5))
    assert calls == []  # waits until the presses stop
    await _advance(hass, freezer, timedelta(seconds=2))
    assert calls == [{"entity_id": ["switch.girls_light"]}]  # one read, of the Z-Wave entity only
    assert _state(hass, "bedroom") == "on"
    await _advance(hass, freezer, timedelta(seconds=5))
    assert _state(hass, "bedroom") == "off"
    assert manager.store.activity[-1]["kind"] == "revert"


async def test_press_outside_protection_is_not_read(
        hass: HomeAssistant, manager: ShabbotManager, freezer: FrozenDateTimeFactory) -> None:
    calls = await _silent_zwave_switch(hass, manager)
    _press(hass, manager.zwave_device_id)  # Friday afternoon, before Shabbat
    await _advance(hass, freezer, timedelta(seconds=5))
    _press(hass, "some-other-device")
    block, _ = _block_times(manager)
    await _advance(hass, freezer, block.start + timedelta(minutes=5))
    _press(hass, "some-other-device")  # a device ShabBOT doesn't manage
    await _advance(hass, freezer, timedelta(seconds=5))
    assert calls == []


async def _device_check_setup(hass: HomeAssistant, manager: ShabbotManager) -> dict[str, list]:
    """A Z-Wave switch shown as a light (switch_as_x) kept off by the baseline, plus fake read services."""
    zw = MockConfigEntry(domain="zwave_js")
    zw.add_to_hass(hass)
    reg = er.async_get(hass)
    reg.async_get_or_create("switch", "zwave_js", "53-37-0-currentValue", config_entry=zw,
                            suggested_object_id="girls_light")
    wrap = MockConfigEntry(domain="switch_as_x", options={"entity_id": "switch.girls_light", "target_domain": "light"})
    wrap.add_to_hass(hass)
    reg.async_get_or_create("light", "switch_as_x", wrap.entry_id, config_entry=wrap,
                            suggested_object_id="girls_room")
    hass.states.async_set("light.girls_room", "off")
    manager.config["routines"]["baseline"]["actions"].append(
        _action("b3", "light.girls_room", "block_start", "block_end", state="off"))
    calls: dict[str, list] = {"refresh_value": [], "update_entity": []}

    async def record(call) -> None:
        calls[call.service].append(sorted(call.data["entity_id"]))

    hass.services.async_register("zwave_js", "refresh_value", record)
    hass.services.async_register("homeassistant", "update_entity", record)
    manager.config_changed(reconcile=False)
    await hass.async_block_till_done()
    return calls


async def test_device_check_asks_protected_devices(
        hass: HomeAssistant, manager: ShabbotManager, freezer: FrozenDateTimeFactory) -> None:
    calls = await _device_check_setup(hass, manager)
    await _advance(hass, freezer, timedelta(minutes=10))  # Friday afternoon: nothing is protected yet
    assert calls == {"refresh_value": [], "update_entity": []}
    block, _ = _block_times(manager)
    await _advance(hass, freezer, block.start + timedelta(minutes=1))
    manager.start_override(["input_boolean.chandelier"])  # someone is using the chandelier
    await _advance(hass, freezer, timedelta(minutes=10))
    # The light is read through the Z-Wave switch it wraps; the chandelier is skipped while overridden.
    assert calls["refresh_value"][-1] == ["switch.girls_light"]
    assert calls["update_entity"][-1] == ["input_boolean.bedroom"]


async def test_device_check_interval_setting(
        hass: HomeAssistant, manager: ShabbotManager, freezer: FrozenDateTimeFactory) -> None:
    calls = await _device_check_setup(hass, manager)
    manager.settings["device_check_min"] = 30
    manager.config_changed(reconcile=False)
    block, _ = _block_times(manager)
    await _advance(hass, freezer, block.start + timedelta(minutes=1))
    calls["refresh_value"].clear()
    await _advance(hass, freezer, timedelta(minutes=20))
    assert calls["refresh_value"] == []
    await _advance(hass, freezer, timedelta(minutes=11))
    assert len(calls["refresh_value"]) == 1
    manager.settings["device_check_min"] = 0  # Never
    manager.config_changed(reconcile=False)
    await _advance(hass, freezer, timedelta(minutes=120))
    assert len(calls["refresh_value"]) == 1


async def test_vacation_pause_stops_everything_until_it_ends(hass: HomeAssistant, manager: ShabbotManager,
                                                             freezer: FrozenDateTimeFactory) -> None:
    """Pause through Friday: nothing happens Friday night, and Saturday it picks up where it should be."""
    block, sunset = _block_times(manager)
    manager.config["modes"] = [{"id": "v", "name": "Vacation", "enabled": True, "start": None, "end": "2026-10-09"}]
    manager.config_changed(reconcile=False)
    await hass.async_block_till_done()
    assert manager.vacation() is not None
    assert manager.status()["vacation"]["name"] == "Vacation"
    assert "Paused for Vacation" in manager.store.activity[-1]["message"]
    await _user_toggle(hass, "bedroom", True)
    await _advance(hass, freezer, block.start + timedelta(seconds=1))
    assert _state(hass, "bedroom") == "on"  # the baseline didn't run
    await _advance(hass, freezer, sunset + timedelta(minutes=30))
    assert _state(hass, "chandelier") == "off" and _state(hass, "hotplate") == "off"  # nor the meal
    await _user_toggle(hass, "chandelier", True)
    await _advance(hass, freezer, timedelta(seconds=30))
    assert _state(hass, "chandelier") == "on"  # and no protection
    assert manager.protected_desired("input_boolean.chandelier", manager.now()) is None
    # Saturday 00:05: the pause is over, and ShabBOT puts everything where it belongs now.
    await _advance(hass, freezer, datetime(2026, 10, 10, 0, 5, 1, tzinfo=TZ))
    assert manager.vacation() is None
    assert _state(hass, "bedroom") == "off" and _state(hass, "chandelier") == "off"
    assert any(e["message"] == "Vacation pause ended" for e in manager.store.activity)


async def test_vacation_select_and_saved_pauses(hass: HomeAssistant, manager: ShabbotManager,
                                                hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    # A pause with no dates, and an old-style mode with per-meal routines: those fields are dropped.
    await client.send_json_auto_id({"type": "shabbot/modes/save", "modes": [
        {"name": "Pause", "enabled": False},
        {"name": "Old", "enabled": False, "start": "2026-11-01", "end": None, "night": "fri_away", "protection": False},
    ]})
    saved = (await client.receive_json())["result"]
    assert [(m["name"], m["start"], m["end"]) for m in saved] == [("Pause", None, None), ("Old", "2026-11-01", None)]
    assert "night" not in saved[1] and "protection" not in saved[1]
    await client.send_json_auto_id({"type": "shabbot/modes/save", "modes": [
        {"name": "Bad", "start": "2026-11-05", "end": "2026-11-01"}]})
    assert not (await client.receive_json())["success"]
    await hass.services.async_call("select", "select_option", {"entity_id": "select.shabbot_mode", "option": "Pause"},
                                   blocking=True)
    await hass.async_block_till_done()
    assert manager.vacation()["name"] == "Pause"
    assert hass.states.get("select.shabbot_mode").state == "Pause"
    await hass.services.async_call("select", "select_option", {"entity_id": "select.shabbot_mode", "option": "Normal"},
                                   blocking=True)
    await hass.async_block_till_done()
    assert manager.vacation() is None
