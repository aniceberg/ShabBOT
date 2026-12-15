"""Time expressions, rule resolution and the desired-state timeline."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from custom_components.shabbot.core import astro, jcal, planner, timeexpr

BROOKLYN = astro.Location(40.6501, -73.94958, ZoneInfo("America/New_York"), 18)
TZ = BROOKLYN.tzinfo
MINHAG = jcal.Minhag()


def _slot(day: date, part: str) -> jcal.Slot:
    (block,) = jcal.blocks_between(day, day, BROOKLYN, MINHAG)
    return next(s for s in block.slots if s.key == f"{day.isoformat()}/{part}")


def _eval(expr: str, slot: jcal.Slot) -> datetime:
    return timeexpr.evaluate(expr, slot.anchors, slot.base_date, slot.part is jcal.Part.NIGHT, TZ)


# ---------------------------------------------------------------- time expressions

FRI_NIGHT = date(2026, 10, 10)  # Shabbat Bereshit


def test_offsets_and_clock_times() -> None:
    slot = _slot(FRI_NIGHT, "night")
    sunset = slot.anchors["sunset"]
    assert sunset.date() == date(2026, 10, 9)
    assert _eval("sunset+18m", slot) == sunset + timedelta(minutes=18)
    assert _eval("sunset + 2h", slot) == sunset + timedelta(hours=2)
    assert _eval("Sunset+1h30m-5min", slot) == sunset + timedelta(minutes=85)
    assert _eval("11:45pm", slot) == datetime(2026, 10, 9, 23, 45, tzinfo=TZ)
    assert _eval("23:45", slot) == datetime(2026, 10, 9, 23, 45, tzinfo=TZ)
    # Night slots: morning clock times roll to the next day.
    assert _eval("1:30am", slot) == datetime(2026, 10, 10, 1, 30, tzinfo=TZ)
    assert _eval("midnight", slot) == datetime(2026, 10, 10, 0, 0, tzinfo=TZ)
    assert _eval("candles", slot) == slot.anchors["candle_lighting"]
    assert _eval("max(sunset+18m, 7pm)", slot) == datetime(2026, 10, 9, 19, 0, tzinfo=TZ)
    assert _eval("min(sunset+18m, 7pm)", slot) == sunset + timedelta(minutes=18)


def test_day_slot_clock_times() -> None:
    slot = _slot(FRI_NIGHT, "day")
    assert _eval("11:30am", slot) == datetime(2026, 10, 10, 11, 30, tzinfo=TZ)
    assert _eval("havdalah", slot) == slot.anchors["havdalah"]


@pytest.mark.parametrize("bad", ["sunrize", "sunset+", "sunset 18m", "25:00", "max(sunset", "sunset+18x", ""])
def test_invalid_expressions(bad: str) -> None:
    with pytest.raises(timeexpr.ExprError):
        timeexpr.validate(bad)


# ---------------------------------------------------------------- resolution


def _action(aid: str, entity: str, start: str, end: str, state: str = "on") -> dict:
    return {"id": aid, "entity_id": entity, "state": state, "start": start, "end": end}


CONFIG = {
    "routines": {
        "std_night": {"id": "std_night", "name": "Standard Friday night", "part": "night", "actions": [
            _action("a1", "light.chandelier", "sunset+18m", "11:45pm"),
            _action("a2", "switch.hotplate", "sunset", "sunset+2h"),
            _action("a3", "light.living_room", "sunset", "midnight"),
        ]},
        "hosting": {"id": "hosting", "name": "Friday night hosting", "part": "night", "actions": [
            _action("h1", "light.chandelier", "sunset+18m", "1:00am"),
        ]},
        "away": {"id": "away", "name": "Away", "part": "night", "actions": []},
        "yt_night": {"id": "yt_night", "name": "Yom Tov home", "part": "night", "actions": []},
        "lunch": {"id": "lunch", "name": "Lunch", "part": "day", "actions": [
            _action("l1", "switch.hotplate", "7am", "2pm"),
        ]},
        "baseline": {"id": "baseline", "name": "Baseline", "part": "block", "actions": [
            _action("b1", "light.bedroom", "block_start", "block_end", state="off"),
            _action("b2", "light.chandelier", "block_start", "block_end", state="off"),
        ]},
    },
    "rules": [
        {"id": "r1", "name": "Shabbat night", "part": "night", "match": {"day_type": "shabbat"}, "routine_id": "std_night"},
        {"id": "r2", "name": "YT night", "part": "night", "match": {"day_type": "yomtov"}, "routine_id": "yt_night"},
        {"id": "r3", "name": "Pesach 2nd night", "part": "night",
         "match": {"holiday_group": "pesach", "day_in_block": 2}, "routine_id": "hosting"},
        {"id": "r4", "name": "Lunch", "part": "day", "match": {}, "routine_id": "lunch"},
        {"id": "r5", "name": "Baseline", "part": "block", "match": {}, "routine_id": "baseline"},
    ],
    "modes": [],
    "assignments": {},
}


def _target(key: str) -> planner.Target:
    day = date.fromisoformat(key.split("/")[0])
    (block,) = jcal.blocks_between(day, day, BROOKLYN, MINHAG)
    return next(t for t in planner.targets_for_block(block) if t.key == key)


def test_rule_specificity() -> None:
    # Pesach 2027: Thu (YT1), Fri (YT2), Sat (Shabbat). Night 2 has the specific Pesach rule.
    assert planner.resolve(_target("2027-04-22/night"), CONFIG).routine_id == "yt_night"
    assert planner.resolve(_target("2027-04-23/night"), CONFIG).routine_id == "hosting"
    assert planner.resolve(_target("2027-04-24/night"), CONFIG).routine_id == "std_night"  # first matching rule wins ties
    assert planner.resolve(_target("2027-04-22/block"), CONFIG).routine_id == "baseline"


def test_assignment_overrides_and_skip() -> None:
    cfg = {**CONFIG, "assignments": {
        "2026-10-10/night": {"routine_id": "hosting"},
        "2026-10-10/day": {"skip": True},
    }}
    res = planner.resolve(_target("2026-10-10/night"), cfg)
    assert (res.routine_id, res.source, res.default_routine_id) == ("hosting", "assignment", "std_night")
    res = planner.resolve(_target("2026-10-10/day"), cfg)
    assert (res.routine_id, res.source, res.default_routine_id) == (None, "skipped", "lunch")
    # The general rule still applies the following week.
    assert planner.resolve(_target("2026-10-17/day"), cfg).routine_id == "lunch"


def _pause(start: str | None, end: str | None, **extra) -> dict:
    return {"id": "m1", "name": "Vacation", "enabled": True, "start": start, "end": end, **extra}


@pytest.mark.parametrize(("start", "end", "paused", "running"), [
    (None, None, ["2026-10-10", "2026-10-17"], []),                     # Pause
    (None, "2026-10-12", ["2026-10-10"], ["2026-10-17"]),               # Pause until
    ("2026-10-15", None, ["2026-10-17"], ["2026-10-10"]),               # Pause from
    ("2026-10-15", "2026-10-20", ["2026-10-17"], ["2026-10-10", "2026-10-24"]),  # Pause from/through
])
def test_pause_stops_every_routine(start, end, paused, running) -> None:
    # Old modes picked routines per meal; those fields are ignored now. A pause stops everything.
    cfg = {**CONFIG, "modes": [_pause(start, end, night="away", block=None)]}
    for day in paused:
        for part in ("night", "day", "block"):
            res = planner.resolve(_target(f"{day}/{part}"), cfg)
            assert (res.routine_id, res.source, res.source_name) == (None, "mode", "Vacation"), (day, part)
    for day in running:
        assert planner.resolve(_target(f"{day}/night"), cfg).routine_id == "std_night"
        assert planner.resolve(_target(f"{day}/block"), cfg).routine_id == "baseline"


def test_pause_beats_a_choice_on_the_calendar_and_can_be_turned_off() -> None:
    cfg = {**CONFIG, "modes": [_pause(None, None)], "assignments": {"2026-10-17/night": {"routine_id": "away"}}}
    assert planner.resolve(_target("2026-10-17/night"), cfg).routine_id is None
    cfg["modes"][0]["enabled"] = False
    assert planner.resolve(_target("2026-10-17/night"), cfg).routine_id == "away"


def test_pause_keeps_a_baseline_it_only_partly_covers() -> None:
    # Shemini Atzeret + Shabbat 2026: Oct 3-4. A pause through Oct 3 leaves the whole-block baseline in the
    # plan (the runtime ignores it while paused); a pause covering both days drops it.
    block = _target("2026-10-03/block").block
    assert [d.isoformat() for d in block.days] == ["2026-10-03", "2026-10-04"]
    assert planner.active_mode([_pause(None, "2026-10-03")], block.days[0], block.days[-1]) is None
    assert planner.active_mode([_pause(None, "2026-10-04")], block.days[0], block.days[-1]) is not None


# ---------------------------------------------------------------- timeline


def test_timeline_layers_meal_over_baseline() -> None:
    _, instances = planner.plan_range(date(2026, 10, 10), date(2026, 10, 10), BROOKLYN, MINHAG, CONFIG)
    tl = planner.Timeline(instances)
    night = _slot(FRI_NIGHT, "night")
    sunset = night.anchors["sunset"]
    # Before sunset+18m the baseline keeps the chandelier off; then the meal routine turns it on.
    assert tl.desired_at("light.chandelier", sunset + timedelta(minutes=5)).state == "off"
    assert tl.desired_at("light.chandelier", sunset + timedelta(minutes=30)).state == "on"
    assert tl.desired_at("light.chandelier", datetime(2026, 10, 9, 23, 50, tzinfo=TZ)).state == "off"
    # Hotplate: on for 2h, then unmanaged with a one-shot "off".
    assert tl.desired_at("switch.hotplate", sunset + timedelta(hours=1)).state == "on"
    assert tl.desired_at("switch.hotplate", sunset + timedelta(hours=3)) is None
    ending = tl.ending_at("switch.hotplate", sunset + timedelta(hours=2))
    assert ending is not None and ending.end_state == "off"
    nb = tl.next_boundary(sunset)
    assert nb == sunset + timedelta(minutes=18)
    assert "light.chandelier" in tl.entities_with_boundary(nb)


def test_instance_span_and_errors() -> None:
    cfg = {**CONFIG, "routines": {**CONFIG["routines"], "bad": {"id": "bad", "name": "Bad", "part": "night",
           "actions": [_action("x", "light.x", "slot_end", "slot_start"), _action("y", "light.y", "nope", "sunset"),
                       _action("z", "light.z", "sunset", "sunset-1h")]}},
           "assignments": {"2026-10-10/night": {"routine_id": "bad"}}}
    _, instances = planner.plan_range(date(2026, 10, 10), date(2026, 10, 10), BROOKLYN, MINHAG, cfg)
    inst = next(i for i in instances if i.target.key == "2026-10-10/night")
    assert inst.actions[0].error == "End is not after start"
    assert "Unknown time" in inst.actions[1].error
    assert inst.actions[2].error is None and inst.actions[2].next_day  # read as the next evening (23 h)
    std = next(i for i in instances if i.target.key == "2026-10-10/day")
    assert std.start == datetime(2026, 10, 10, 7, 0, tzinfo=TZ)
    assert std.end == datetime(2026, 10, 10, 14, 0, tzinfo=TZ)


def test_check_actions_reports_overnight_and_invalid_rows() -> None:
    blocks = jcal.blocks_between(date(2026, 10, 5), date(2027, 10, 4), BROOKLYN, MINHAG)
    checks = planner.check_actions("night", [
        _action("ok", "light.a", "sunset+18m", "11:45pm"),
        _action("overnight", "light.b", "6:15pm", "5:00pm"),  # read as 5:00 PM the next day
        _action("morning", "light.c", "11pm", "1:00am"),  # morning clock times already mean the next morning
        _action("seasonal", "light.d", "sunset", "7pm"),  # evening in winter, crosses midnight in summer
        _action("never", "light.e", "slot_end", "slot_start"),  # fixed times that can't fit
        _action("bad", "light.f", "sunsett", "midnight"),
    ], blocks, TZ)
    ok, overnight, morning, seasonal, never, bad = checks
    assert ok.total > 50 and ok.next_day == 0 and ok.invalid == 0
    assert overnight.next_day == overnight.total and overnight.invalid == 0
    assert morning.next_day == 0
    assert 0 < seasonal.next_day < seasonal.total
    assert seasonal.next_day_example and seasonal.next_day_example["key"] >= "2027-03"
    assert never.always_invalid
    assert bad.error and "Unknown time" in bad.error and bad.total == 0


def test_sunset_to_sunrise_crosses_midnight() -> None:
    cfg = {**CONFIG, "routines": {**CONFIG["routines"], "dark": {"id": "dark", "name": "Dark", "part": "night",
           "actions": [_action("bd", "light.bedroom", "sunset", "sunrise", state="off")]}},
           "assignments": {"2026-10-10/night": {"routine_id": "dark"}}}
    _, instances = planner.plan_range(date(2026, 10, 10), date(2026, 10, 10), BROOKLYN, MINHAG, cfg)
    (a,) = next(i for i in instances if i.target.key == "2026-10-10/night").actions
    assert a.error is None and a.next_day
    assert a.start.date() == date(2026, 10, 9) and a.start.hour == 18
    assert a.end.date() == date(2026, 10, 10) and a.end.hour == 7  # Saturday's sunrise, not Friday's


def test_havdalah_and_candle_lighting_in_meal_routines() -> None:
    # Pesach 2027: Thu (YT1), Fri (YT2), Sat (Shabbat).
    (block,) = jcal.blocks_between(date(2027, 4, 22), date(2027, 4, 22), BROOKLYN, MINHAG)
    night1, day1, night2 = block.slots[0], block.slots[1], block.slots[2]
    for slot in (night1, day1, night2):
        assert slot.anchors["havdalah"] == block.end  # always the real end of this Yom Tov/Shabbat
    assert night1.anchors["candle_lighting"] == block.start
    assert night2.anchors["candle_lighting"] == night2.start  # 2nd night: lit after tzeit
    assert night2.anchors["candle_lighting"] > night2.anchors["sunset"]


def test_instance_span_ignores_backwards_rows() -> None:
    cfg = {**CONFIG, "routines": {**CONFIG["routines"], "mixed": {"id": "mixed", "name": "Mixed", "part": "night",
           "actions": [_action("bw", "light.x", "slot_end", "slot_start")]}},
           "assignments": {"2026-10-10/night": {"routine_id": "mixed"}}}
    _, instances = planner.plan_range(date(2026, 10, 10), date(2026, 10, 10), BROOKLYN, MINHAG, cfg)
    inst = next(i for i in instances if i.target.key == "2026-10-10/night")
    assert inst.actions[0].error == "End is not after start"
    assert inst.end >= inst.start  # calendar events must never run backwards


def _baseline_cfg(*actions: dict) -> dict:
    return {**CONFIG, "routines": {**CONFIG["routines"], "baseline": {
        "id": "baseline", "name": "Baseline", "part": "block", "actions": list(actions)}}}


def _baseline_actions(day: date, cfg: dict) -> list[planner.PlannedAction]:
    _, instances = planner.plan_range(day, day, BROOKLYN, MINHAG, cfg)
    return next(i for i in instances if i.target.part == "block").actions


CLOSET_DAILY = {**_action("cl", "light.closet", "7:00am", "10:00am"), "repeat": "day"}


def test_every_day_row_runs_each_morning_of_two_day_yom_tov() -> None:
    # Pesach 2028 starts Monday night (Apr 10): Tuesday and Wednesday are Yom Tov.
    actions = _baseline_actions(date(2028, 4, 11), _baseline_cfg(CLOSET_DAILY))
    assert [(a.start, a.end) for a in actions] == [
        (datetime(2028, 4, 11, 7, 0, tzinfo=TZ), datetime(2028, 4, 11, 10, 0, tzinfo=TZ)),
        (datetime(2028, 4, 12, 7, 0, tzinfo=TZ), datetime(2028, 4, 12, 10, 0, tzinfo=TZ)),
    ]
    assert [a.occurrence_title for a in actions] == ["Pesach I — Day", "Pesach II — Day"]
    # The same row set to "once" only runs the first morning.
    once = _baseline_actions(date(2028, 4, 11), _baseline_cfg({**CLOSET_DAILY, "repeat": "once"}))
    assert [(a.start.date(), a.occurrence_key) for a in once] == [(date(2028, 4, 11), None)]


def test_every_day_row_runs_three_mornings_of_three_day_block() -> None:
    actions = _baseline_actions(date(2027, 4, 22), _baseline_cfg(CLOSET_DAILY))
    assert [a.start.date().isoformat() for a in actions] == ["2027-04-22", "2027-04-23", "2027-04-24"]
    tl = planner.Timeline(planner.plan_range(date(2027, 4, 22), date(2027, 4, 22), BROOKLYN, MINHAG,
                                             _baseline_cfg(CLOSET_DAILY))[1])
    assert tl.desired_at("light.closet", datetime(2027, 4, 23, 8, 0, tzinfo=TZ)).state == "on"
    assert tl.desired_at("light.closet", datetime(2027, 4, 23, 11, 0, tzinfo=TZ)) is None


def test_every_night_row_runs_each_night() -> None:
    night_off = {**_action("bd", "light.bedroom", "sunset", "sunrise", state="off"), "repeat": "night"}
    actions = _baseline_actions(date(2027, 4, 22), _baseline_cfg(night_off))
    assert len(actions) == 3 and all(a.next_day and a.error is None for a in actions)
    assert [a.end.date().isoformat() for a in actions] == ["2027-04-22", "2027-04-23", "2027-04-24"]


def test_check_actions_respects_repeat_and_flags_outside_block() -> None:
    blocks = jcal.blocks_between(date(2026, 10, 5), date(2027, 10, 4), BROOKLYN, MINHAG)
    daily, nightly_wrong, early = planner.check_actions("block", [
        CLOSET_DAILY,
        {**_action("x", "light.x", "sunset", "sunrise"), "repeat": "day"},  # last day runs past havdalah
        _action("y", "light.y", "3:00pm", "havdalah"),  # "once": Friday 3 PM is before Shabbat
    ], blocks, TZ)
    assert daily.total > len(blocks) and daily.before_start == 0 and daily.after_end == 0
    assert nightly_wrong.after_end > 0
    assert early.before_start == early.total


def test_one_row_can_control_several_devices() -> None:
    row = {"id": "multi", "entity_ids": ["light.chandelier", "light.living_room", "light.chandelier"],
           "state": "on", "start": "sunset", "end": "11pm"}
    cfg = {**CONFIG, "routines": {**CONFIG["routines"], "std_night": {**CONFIG["routines"]["std_night"],
                                                                         "actions": [row]}}}
    _, instances = planner.plan_range(date(2026, 10, 10), date(2026, 10, 10), BROOKLYN, MINHAG, cfg)
    actions = next(i for i in instances if i.target.key == "2026-10-10/night").actions
    assert [a.entity_id for a in actions] == ["light.chandelier", "light.living_room"]  # de-duplicated
    assert len({(a.start, a.end) for a in actions}) == 1
    # Rows saved before multi-device support still work.
    assert planner.action_entities({"entity_id": "light.x"}) == ["light.x"]


# ---------------------------------------------------------------- test mode


def test_simulation_steps_list_each_change_with_its_cause() -> None:
    _, instances = planner.plan_range(date(2026, 10, 10), date(2026, 10, 10), BROOKLYN, MINHAG, CONFIG)
    tl = planner.Timeline(instances)
    night = _slot(FRI_NIGHT, "night")
    sunset, candles = night.anchors["sunset"], night.anchors["candle_lighting"]
    steps = planner.simulation_steps(tl, candles, datetime(2026, 10, 10, 0, 1, tzinfo=TZ))
    flat = [(datetime.fromisoformat(s["at"]), c["entity_id"], c["state"], c["cause"], c["expr"])
            for s in steps for c in s["commands"]]
    assert flat == [
        (candles, "light.bedroom", "off", "start", "block_start"),
        (candles, "light.chandelier", "off", "start", "block_start"),
        (sunset, "light.living_room", "on", "start", "sunset"),
        (sunset, "switch.hotplate", "on", "start", "sunset"),
        (sunset + timedelta(minutes=18), "light.chandelier", "on", "start", "sunset+18m"),
        (sunset + timedelta(hours=2), "switch.hotplate", "off", "end", "sunset+2h"),  # one-shot end state
        # The meal row ends and the baseline underneath takes over again.
        (datetime(2026, 10, 9, 23, 45, tzinfo=TZ), "light.chandelier", "off", "end", "11:45pm"),
        (datetime(2026, 10, 10, 0, 0, tzinfo=TZ), "light.living_room", "off", "end", "midnight"),
    ]
    assert [len(s["commands"]) for s in steps][:2] == [2, 2]  # simultaneous changes are one step
    # The range is inclusive at both ends and nothing outside it is listed.
    assert planner.simulation_steps(tl, sunset, sunset)[0]["at"] == sunset.isoformat()
    assert len(planner.simulation_steps(tl, sunset, sunset)) == 1


def test_simulation_skips_leave_as_is_endings() -> None:
    config = {**CONFIG, "routines": {**CONFIG["routines"], "std_night": {
        **CONFIG["routines"]["std_night"],
        "actions": [{**_action("a2", "switch.hotplate", "sunset", "sunset+2h"), "end_state": "leave"}]}}}
    _, instances = planner.plan_range(date(2026, 10, 10), date(2026, 10, 10), BROOKLYN, MINHAG, config)
    sunset = _slot(FRI_NIGHT, "night").anchors["sunset"]
    steps = planner.simulation_steps(planner.Timeline(instances), sunset, sunset + timedelta(hours=3))
    assert [(c["entity_id"], c["state"]) for s in steps for c in s["commands"]
            if c["entity_id"] == "switch.hotplate"] == [("switch.hotplate", "on")]


# ---------------------------------------------------------------- conflicts


def _stairwell_timeline(meal_entity: str, baseline_entity: str, baseline_state: str = "off") -> planner.Timeline:
    """Friday Nov 6 2026: the meal turns the stairwell on at sunset; the baseline keeps it off."""
    cfg = {**CONFIG, "routines": {
        **CONFIG["routines"],
        "std_night": {"id": "std_night", "name": "Standard Friday night", "part": "night", "actions": [
            _action("s3", meal_entity, "sunset", "midnight-2H")]},
        "baseline": {"id": "baseline", "name": "Baseline", "part": "block", "actions": [
            _action("b9", baseline_entity, "block_start", "block_end", state=baseline_state)]},
    }}
    _, instances = planner.plan_range(date(2026, 11, 7), date(2026, 11, 7), BROOKLYN, MINHAG, cfg)
    return planner.Timeline(instances)


LINK = planner.Link("light.entryway_stairwell", "switch.entryway_stairwell", "wrapper")


def test_linked_entities_with_opposite_rows_conflict() -> None:
    tl = _stairwell_timeline("switch.entryway_stairwell", "light.entryway_stairwell")
    (c,) = planner.find_conflicts(tl, [LINK])
    assert c.kind == "wrapper" and c.count == 1
    assert {c.a.action_id, c.b.action_id} == {"s3", "b9"}
    sunset = _slot(date(2026, 11, 7), "night").anchors["sunset"]
    assert c.start == sunset and c.end == datetime(2026, 11, 6, 22, 0, tzinfo=TZ)
    d = c.to_dict()
    assert {d["a"]["routine_id"], d["b"]["routine_id"]} == {"std_night", "baseline"}


def test_linked_entities_with_matching_rows_are_fine() -> None:
    tl = _stairwell_timeline("switch.entryway_stairwell", "light.entryway_stairwell", baseline_state="on")
    assert planner.find_conflicts(tl, [LINK]) == []


def test_meal_over_baseline_on_one_entity_is_layering() -> None:
    tl = _stairwell_timeline("light.entryway_stairwell", "light.entryway_stairwell")
    assert planner.find_conflicts(tl, [LINK]) == []
    _, instances = planner.plan_range(date(2026, 10, 10), date(2026, 10, 10), BROOKLYN, MINHAG, CONFIG)
    assert planner.find_conflicts(planner.Timeline(instances), []) == []


def test_same_entity_rows_that_tie_conflict() -> None:
    cfg = {**CONFIG, "routines": {**CONFIG["routines"], "std_night": {
        "id": "std_night", "name": "Standard Friday night", "part": "night", "actions": [
            _action("x1", "light.hall", "sunset", "11pm"),
            _action("x2", "light.hall", "sunset", "10pm", state="off"),
            _action("x3", "light.hall", "9pm", "9:30pm", state="off"),  # starts later: an intended exception
        ]}}}
    _, instances = planner.plan_range(date(2026, 10, 10), date(2026, 10, 10), BROOKLYN, MINHAG, cfg)
    (c,) = planner.find_conflicts(planner.Timeline(instances), [])
    assert c.kind == "same" and {c.a.action_id, c.b.action_id} == {"x1", "x2"}


def test_same_entity_in_separate_windows_is_fine() -> None:
    """Two windows for one light (on 7-9am, on again 12-4pm, each turning off afterwards) don't fight."""
    cfg = {**CONFIG, "routines": {**CONFIG["routines"], "lunch": {
        "id": "lunch", "name": "Lunch", "part": "day", "actions": [
            _action("w1", "light.living_room", "7am", "9am"),
            _action("w2", "light.living_room", "12pm", "4pm"),
        ]}}}
    _, instances = planner.plan_range(date(2026, 11, 1), date(2026, 11, 28), BROOKLYN, MINHAG, cfg)
    assert planner.find_conflicts(planner.Timeline(instances), []) == []


def test_conflicts_counted_across_weeks() -> None:
    cfg = {**CONFIG, "routines": {**CONFIG["routines"], "std_night": {
        "id": "std_night", "name": "Standard Friday night", "part": "night", "actions": [
            _action("s3", "switch.entryway_stairwell", "sunset", "midnight-2H")]},
        "baseline": {"id": "baseline", "name": "Baseline", "part": "block", "actions": [
            _action("b9", "light.entryway_stairwell", "block_start", "block_end", state="off")]}}}
    _, instances = planner.plan_range(date(2026, 11, 1), date(2026, 11, 28), BROOKLYN, MINHAG, cfg)
    (c,) = planner.find_conflicts(planner.Timeline(instances), [LINK])
    assert c.count == 4
