"""ShabBOT runtime: planning, the executor, device protection and overrides."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Iterable
from datetime import date, datetime, time, timedelta
from functools import partial
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ENTITY_ID, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CALLBACK_TYPE, Context, Event, EventStateChangedData, HomeAssistant, State, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import (
    async_call_later,
    async_track_point_in_time,
    async_track_state_change_event,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.util import dt as dt_util

from . import links
from .const import PLAN_HORIZON_DAYS, POLL_SECONDS, SIGNAL_ACTIVITY, SIGNAL_UPDATE, SIMULATION_IDLE_MINUTES
from .core import astro, gestures, jcal, planner
from .omer import OmerAnnouncer
from .outage import OutageRecovery
from .reminders import ReminderAnnouncer
from .store import ShabbotStore, device_config

_LOGGER = logging.getLogger(__name__)

OFF_STATES = {"off", "closed", "standby", "idle", "paused"}
ECHO_SECONDS = 20  # a state matching our last command within this window is our own echo
SERVICE_TIMEOUT = 30
# Some Z-Wave switches (HomeSeer HS-WS100+) send a Central Scene "pressed" event for a press at the wall but
# never report the new on/off state, so protection can't see the change. After a press on a protected
# device, ShabBOT asks the switch for its state. The wait lets a run of presses or a hold finish first.
PRESS_REFRESH_SECONDS = 1.5
REFRESH_DOMAINS = {"switch", "light"}


def _hhmm(value: str | None) -> time | None:
    """Parse "HH:MM" from settings."""
    if not value:
        return None
    hour, minute = value.split(":")[:2]
    return time(int(hour), int(minute))


def is_on(state: State) -> bool:
    return state.state not in OFF_STATES


def matches(state: State, desired: str) -> bool:
    return is_on(state) == (desired == "on")


def service_calls(entity_id: str, state: str, attrs: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    """Map a desired on/off (+ attributes) to Home Assistant service calls."""
    domain = entity_id.split(".", 1)[0]
    target = {"entity_id": entity_id}
    if domain == "light":
        if state == "on":
            data = {**target}
            if attrs.get("brightness") is not None:
                data["brightness_pct"] = int(attrs["brightness"])
            return [("light", "turn_on", data)]
        return [("light", "turn_off", target)]
    if domain == "climate":
        if state == "off":
            return [("climate", "turn_off", target)]
        calls = [("climate", "turn_on", target)]
        if attrs.get("temperature") is not None:
            calls.append(("climate", "set_temperature", {**target, "temperature": float(attrs["temperature"])}))
        return calls
    if domain == "cover":
        return [("cover", "open_cover" if state == "on" else "close_cover", target)]
    return [("homeassistant", "turn_on" if state == "on" else "turn_off", target)]


@callback
def _is_central_scene(data: Any) -> bool:
    return data.get("command_class") == gestures.CENTRAL_SCENE_CC


class ShabbotManager:
    """One instance per config entry (ShabBOT is single-instance)."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, store: ShabbotStore) -> None:
        self.hass = hass
        self.entry = entry
        self.store = store
        self.timeline = planner.Timeline([])
        self.instances: list[planner.Instance] = []
        self.overrides: dict[str, dict[str, Any]] = {}
        self.paused: dict[str, str] = {}  # entity -> reason; cleared at the entity's next boundary
        self._own_contexts: dict[str, datetime] = {}
        self._expected: dict[str, tuple[str, datetime]] = {}
        self._pending_revert: dict[str, CALLBACK_TYPE] = {}
        self._override_timers: dict[str, CALLBACK_TYPE] = {}
        self._reverts: dict[str, deque[datetime]] = {}
        self._trackers: dict[str, gestures.GestureTracker] = {}
        self.links: dict[str, list[planner.Link]] = {}  # entity -> other entities on the same device
        self._unsubs: list[CALLBACK_TYPE] = []
        self._state_unsub: CALLBACK_TYPE | None = None
        self._event_unsubs: list[CALLBACK_TYPE] = []
        self._press_timers: dict[str, CALLBACK_TYPE] = {}  # Z-Wave device id -> pending state refresh
        self._device_check_unsub: CALLBACK_TYPE | None = None
        self._boundary_unsub: CALLBACK_TYPE | None = None
        self._block_unsub: CALLBACK_TYPE | None = None
        self._next_boundary: datetime | None = None
        self.simulation: dict[str, str] | None = None  # test mode session: live engine paused while set
        self._simulation_timer: CALLBACK_TYPE | None = None
        self._simulation_before: dict[str, str] = {}  # entity -> on/off before test mode first touched it
        self.omer = OmerAnnouncer(self)
        self.reminders = ReminderAnnouncer(self)
        self.outage = OutageRecovery(self)
        self._vacation_id: str | None = ""  # the pause in effect at the last rebuild ("" = not looked yet)

    # ------------------------------------------------------------ config accessors

    @property
    def config(self) -> dict[str, Any]:
        return self.store.config

    @property
    def settings(self) -> dict[str, Any]:
        return self.store.config["settings"]

    @property
    def location(self) -> astro.Location:
        s, c = self.settings, self.hass.config
        return astro.Location(
            latitude=s["latitude"] if s.get("latitude") is not None else c.latitude,
            longitude=s["longitude"] if s.get("longitude") is not None else c.longitude,
            tzinfo=dt_util.get_default_time_zone(),
            elevation_m=float(c.elevation or 0),
        )

    @property
    def minhag(self) -> jcal.Minhag:
        s = self.settings
        return jcal.Minhag(
            candle_lighting_min=int(s["candle_lighting_min"]),
            havdalah_mode=s["havdalah_mode"],
            havdalah_degrees=float(s["havdalah_degrees"]),
            havdalah_minutes=int(s["havdalah_minutes"]),
            israel=bool(s["israel"]),
            use_elevation=bool(s["use_elevation"]),
            early_shabbat_time=_hhmm(s.get("early_shabbat_time")) if s.get("early_shabbat") else None,
            early_shabbat_after=_hhmm(s.get("early_shabbat_after")) if s.get("early_shabbat") else None,
        )

    def now(self) -> datetime:
        return dt_util.now()

    # ------------------------------------------------------------ lifecycle

    async def async_start(self) -> None:
        self.rebuild()
        self._unsubs.append(async_track_time_interval(self.hass, self._poll, timedelta(seconds=POLL_SECONDS)))
        self._unsubs.append(async_track_time_change(self.hass, self._daily, hour=0, minute=5, second=0))
        await self.outage.async_start()

    async def async_stop(self) -> None:
        for unsub in [*self._unsubs, *self._event_unsubs, *self._pending_revert.values(),
                      *self._override_timers.values(), *self._press_timers.values()]:
            unsub()
        for unsub in (self._state_unsub, self._boundary_unsub, self._block_unsub, self._simulation_timer,
                      self._device_check_unsub):
            if unsub:
                unsub()
        self._unsubs.clear()
        self._press_timers.clear()
        self.omer.cancel()
        self.reminders.cancel()
        await self.outage.async_beat()
        await self.store.async_flush()

    @callback
    def _daily(self, _now: datetime) -> None:
        self.store.prune_assignments(self.now() - timedelta(days=365))
        self.rebuild()

    # ------------------------------------------------------------ planning

    def plan(self, start: date, end: date) -> tuple[list[jcal.Block], list[planner.Instance]]:
        return planner.plan_range(start, end, self.location, self.minhag, self.config)

    def vacation(self) -> dict[str, Any] | None:
        """The vacation pause in effect today: while set, ShabBOT changes nothing and says nothing."""
        return planner.active_mode(self.config["modes"], self.now().date())

    def _note_vacation(self) -> None:
        mode = self.vacation()
        now_id = mode["id"] if mode else None
        if now_id == self._vacation_id:
            return
        first, self._vacation_id = self._vacation_id == "", now_id
        if mode:
            self.log("mode", f"Paused for {mode['name']}: no routines, protection or announcements"
                     + (f" through {mode['end']}" if mode.get("end") else ""))
        elif not first:
            self.log("mode", "Vacation pause ended")
            self.hass.async_create_task(self.async_reconcile("Vacation pause ended"))

    def config_changed(self, reconcile: bool = True) -> None:
        self.store.save_config()
        self.rebuild()
        if reconcile:
            self.hass.async_create_task(self.async_reconcile("Configuration changed"))

    @callback
    def rebuild(self) -> None:
        today = self.now().date()
        _, self.instances = self.plan(today - timedelta(days=2), today + timedelta(days=PLAN_HORIZON_DAYS))
        self.timeline = planner.Timeline(self.instances)
        self._trackers = {}
        self.links = {}
        for link in links.linked_pairs(self.hass, self.timeline.entities):
            self.links.setdefault(link.a, []).append(link)
            self.links.setdefault(link.b, []).append(link)
        self._subscribe_states()
        self._subscribe_events()
        self._schedule_device_check()
        self._schedule_next_boundary()
        self._schedule_block_change()
        self.omer.schedule()
        self.reminders.schedule()
        self._note_vacation()
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)

    def managed_entities(self) -> list[str]:
        return sorted(set(self.timeline.entities) | set(self.config["devices"]))

    @callback
    def _subscribe_states(self) -> None:
        if self._state_unsub:
            self._state_unsub()
            self._state_unsub = None
        entities = self.managed_entities()
        if entities:
            self._state_unsub = async_track_state_change_event(self.hass, entities, self._on_state_change)

    @callback
    def _subscribe_events(self) -> None:
        for unsub in self._event_unsubs:
            unsub()
        self._event_unsubs = []
        event_types: set[str] = set()
        for cfg in self.config["devices"].values():
            ov = (cfg or {}).get("override") or {}
            if ov.get("detector") == "event":
                event_types |= {m["event_type"] for m in (ov.get("start"), ov.get("end")) if m}
        for event_type in event_types:
            self._event_unsubs.append(self.hass.bus.async_listen(event_type, self._on_bus_event))
        self._event_unsubs.append(self.hass.bus.async_listen(
            gestures.ZWAVE_EVENT, self._on_zwave_press, event_filter=_is_central_scene))

    @callback
    def _schedule_next_boundary(self) -> None:
        if self._boundary_unsub:
            self._boundary_unsub()
            self._boundary_unsub = None
        self._next_boundary = self.timeline.next_boundary(self.now())
        if self._next_boundary:
            self._boundary_unsub = async_track_point_in_time(self.hass, self._on_boundary, self._next_boundary)

    @callback
    def _schedule_block_change(self) -> None:
        """Wake entities (Issur Melacha sensor etc.) at the next block start/end."""
        if self._block_unsub:
            self._block_unsub()
            self._block_unsub = None
        nxt = self.next_block_change()
        if nxt:
            self._block_unsub = async_track_point_in_time(self.hass, self._on_block_change, nxt)

    @callback
    def _on_block_change(self, _now: datetime) -> None:
        self._schedule_block_change()
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)

    def current_block(self) -> jcal.Block | None:
        return jcal.block_at(self.now(), self.location, self.minhag)

    def upcoming_blocks(self, days: int = 30) -> list[jcal.Block]:
        today = self.now().date()
        return [b for b in jcal.blocks_between(today, today + timedelta(days=days), self.location, self.minhag)
                if b.end > self.now()]

    def next_block_change(self) -> datetime | None:
        now = self.now()
        times = [t for b in self.upcoming_blocks(10) for t in (b.start, b.end) if t > now]
        return min(times) if times else None

    # ------------------------------------------------------------ executor

    @callback
    def _on_boundary(self, _fired: datetime) -> None:
        t = self._next_boundary
        self._boundary_unsub = None
        if t is None:
            return
        on_vacation = self.vacation() is not None
        for entity_id in self.timeline.entities_with_boundary(t):
            self.paused.pop(entity_id, None)
            self._reverts.pop(entity_id, None)
            if entity_id in self._trackers:
                self._trackers[entity_id].reset()
            if entity_id in self.overrides or self.simulating or on_vacation:
                continue  # an override re-asserts when it ends; test mode and a pause reconcile when they end
            command = planner.boundary_command(self.timeline, entity_id, t)
            if command is not None:
                self.outage.note_command(entity_id, command)
                self.hass.async_create_task(self._apply(entity_id, command.state, command.attrs, command.reason))
        self._schedule_next_boundary()
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)

    async def async_reconcile(self, reason: str) -> None:
        """Assert the desired state of every managed entity right now (idempotent)."""
        if self.simulating or self.vacation():
            return  # test mode owns the devices until it ends; a vacation pause leaves them alone
        now = self.now()
        for entity_id in self.timeline.entities:
            if entity_id in self.overrides:
                continue
            desired = self.timeline.desired_at(entity_id, now)
            state = self.hass.states.get(entity_id)
            if desired is None or state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                continue
            if not matches(state, desired.state):
                await self._apply(entity_id, desired.state, desired.attrs, f"{desired.routine_name} ({reason})")

    def in_state(self, entity_id: str, desired: str) -> bool:
        state = self.hass.states.get(entity_id)
        return state is not None and matches(state, desired)

    def _remember(self, ctx: Context, entity_id: str, state: str) -> None:
        now = dt_util.utcnow()
        self._own_contexts = {k: v for k, v in self._own_contexts.items() if v > now}
        self._own_contexts[ctx.id] = now + timedelta(minutes=5)
        self._expected[entity_id] = (state, now + timedelta(seconds=ECHO_SECONDS))

    def _is_ours(self, entity_id: str, state: State) -> bool:
        ctx = state.context
        if ctx.id in self._own_contexts or (ctx.parent_id and ctx.parent_id in self._own_contexts):
            return True
        expected = self._expected.get(entity_id)
        return bool(expected and expected[1] > dt_util.utcnow() and matches(state, expected[0]))

    async def _apply(self, entity_id: str, state: str, attrs: dict[str, Any], reason: str,
                     kind: str = "command", force: bool = False) -> bool:
        """Send the service calls for a desired state. `force` (test mode) acts even in dry run.

        Returns whether they went through (or would have, in dry run).
        """
        current = self.hass.states.get(entity_id)
        name = current.name if current else entity_id
        if current is None:
            self.log("error", f"{entity_id} not found in Home Assistant", entity_id)
            return False
        if self.settings.get("dry_run") and not force:
            self.log("dry_run", f"Would turn {state} {name} — {reason}", entity_id, state=state, would=kind)
            return True
        ctx = Context()
        self._remember(ctx, entity_id, state)
        try:
            async with asyncio.timeout(SERVICE_TIMEOUT):
                for domain, service, data in service_calls(entity_id, state, attrs):
                    own_domain = entity_id.split(".", 1)[0]
                    if domain == "homeassistant" and self.hass.services.has_service(own_domain, service):
                        domain = own_domain
                    await self.hass.services.async_call(domain, service, data, blocking=True, context=ctx)
        except Exception as err:  # noqa: BLE001 - any device failure must not stop the engine
            self.log("error", f"Failed to turn {state} {name}: {err}", entity_id)
            return False
        verb = {"revert": "Reverted", "simulation": "Test: turned"}.get(kind, "Turned")
        self.log(kind, f"{verb} {name} {state} — {reason}", entity_id, state=state)
        return True

    # ------------------------------------------------------------ protection

    def protected_desired(self, entity_id: str, now: datetime) -> planner.Interval | None:
        if not self.settings.get("protection") or entity_id in self.paused or self.simulating:
            return None
        if not device_config(self.config, entity_id)["protect"] or self.vacation():
            return None
        return self.timeline.desired_at(entity_id, now)

    def _tracker(self, entity_id: str) -> gestures.GestureTracker:
        if entity_id not in self._trackers:
            self._trackers[entity_id] = gestures.GestureTracker.from_config(
                device_config(self.config, entity_id)["override"])
        return self._trackers[entity_id]

    @callback
    def _on_state_change(self, event: Event[EventStateChangedData]) -> None:
        entity_id = event.data["entity_id"]
        new, old = event.data["new_state"], event.data["old_state"]
        if new is None or old is None or new.state == old.state:
            return
        if new.state in (STATE_UNAVAILABLE, STATE_UNKNOWN) or old.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return
        if self._is_ours(entity_id, new):
            return
        now = self.now()
        desired = self.protected_desired(entity_id, now)
        if desired is None:
            return
        deviates = not matches(new, desired.state)
        tracker = self._tracker(entity_id)
        if entity_id in self.overrides:
            if tracker.detector == "flip_pattern" and tracker.manual_change(now, deviates):
                self.end_override([entity_id], "flip gesture")
            return
        if tracker.manual_change(now, deviates):
            self._cancel_revert(entity_id)
            self.start_override(self._with_group(entity_id), reason=f"{tracker.detector.replace('_', ' ')} gesture")
            return
        if not deviates:
            self._cancel_revert(entity_id)
            return
        if entity_id not in self._pending_revert:
            grace = float(self.settings.get("grace_seconds", 4))
            if tracker.needs_extended_grace:
                grace = max(grace, tracker.window.total_seconds())
            self._pending_revert[entity_id] = async_track_point_in_time(
                self.hass, partial(self._revert_due, entity_id), dt_util.utcnow() + timedelta(seconds=grace))

    @callback
    def _revert_due(self, entity_id: str, _now: datetime) -> None:
        self._pending_revert.pop(entity_id, None)
        self.hass.async_create_task(self._revert(entity_id))

    def _cancel_revert(self, entity_id: str) -> None:
        unsub = self._pending_revert.pop(entity_id, None)
        if unsub:
            unsub()

    async def _revert(self, entity_id: str) -> None:
        self._cancel_revert(entity_id)
        if entity_id in self.overrides:
            return
        now = self.now()
        desired = self.protected_desired(entity_id, now)
        state = self.hass.states.get(entity_id)
        if desired is None or state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return
        if matches(state, desired.state):
            return
        if other := self._opposing_link(entity_id, desired.state, now):
            self._pause_conflict(entity_id, other)
            return
        window = timedelta(minutes=float(self.settings.get("storm_window_min", 10)))
        q = self._reverts.setdefault(entity_id, deque())
        while q and now - q[0] > window:
            q.popleft()
        if len(q) >= int(self.settings.get("storm_max_reverts", 5)):
            self.paused[entity_id] = "storm"
            msg = f"Stopped protecting {state.name}: reverted {len(q)} times in {window.seconds // 60} min"
            self.log("storm", msg, entity_id)
            self.notify(msg)
            async_dispatcher_send(self.hass, SIGNAL_UPDATE)
            return
        q.append(now)
        await self._apply(entity_id, desired.state, desired.attrs, "protection: undid an unexpected change", "revert")

    def _opposing_link(self, entity_id: str, state: str, now: datetime) -> str | None:
        """Another entity for the same device that ShabBOT is protecting in the opposite state right now."""
        for link in self.links.get(entity_id, ()):
            other = link.b if link.a == entity_id else link.a
            desired = self.protected_desired(other, now)
            if desired is not None and desired.state != state:
                return other
        return None

    @callback
    def _pause_conflict(self, entity_id: str, other: str) -> None:
        """Stop two entities for one device from undoing each other's changes (the light would flicker)."""
        for e in (entity_id, other):
            self.paused[e] = "conflict"
            self._cancel_revert(e)
        names = []
        for e in (entity_id, other):
            st = self.hass.states.get(e)
            names.append(f"{st.name if st else e} ({e})")
        msg = (f"Conflict: {names[0]} and {names[1]} control the same device but are scheduled in opposite "
               "states. Protection is paused for both until their next scheduled change. Fix it in Routines.")
        self.log("storm", msg, entity_id, other=other)
        self.notify(msg)
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)

    @callback
    def _poll(self, _now: datetime) -> None:
        recovering = self.outage.tick()
        now = self.now()
        grace = timedelta(seconds=float(self.settings.get("grace_seconds", 4)))
        for entity_id in self.timeline.entities:
            if entity_id in self.overrides or entity_id in self._pending_revert or entity_id in recovering:
                continue
            desired = self.protected_desired(entity_id, now)
            state = self.hass.states.get(entity_id)
            if desired is None or state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                continue
            if not matches(state, desired.state) and now - state.last_changed > grace:
                self.hass.async_create_task(self._revert(entity_id))

    # ------------------------------------------------------------ Z-Wave presses

    @callback
    def _on_zwave_press(self, event: Event) -> None:
        """A paddle was pressed on a Z-Wave device: read its real state once the presses stop."""
        device_id = event.data.get("device_id")
        if not device_id or not self._press_refresh_targets(device_id):
            return
        if timer := self._press_timers.pop(device_id, None):
            timer()
        self._press_timers[device_id] = async_call_later(
            self.hass, PRESS_REFRESH_SECONDS, partial(self._press_refresh_due, device_id))

    @callback
    def _press_refresh_due(self, device_id: str, _now: datetime) -> None:
        self._press_timers.pop(device_id, None)
        self.hass.async_create_task(self._refresh_after_press(device_id))

    def _press_refresh_targets(self, device_id: str) -> list[str]:
        """The device's Z-Wave switch/light entities, if ShabBOT is protecting the device right now.

        A protected entity counts when it's on the device itself, or linked to an entity there (a switch_as_x
        light wrapping the Z-Wave switch, a group).
        """
        reg = er.async_get(self.hass)
        entries = er.async_entries_for_device(reg, device_id)
        on_device = {e.entity_id for e in entries}
        now = self.now()
        for entity_id in self.managed_entities():
            related = {entity_id}
            for link in self.links.get(entity_id, ()):
                related |= {link.a, link.b}
            if (related & on_device and entity_id not in self.overrides
                    and self.protected_desired(entity_id, now) is not None):
                break
        else:
            return []
        return sorted(e.entity_id for e in entries if e.platform == "zwave_js" and e.domain in REFRESH_DOMAINS)

    async def _refresh_after_press(self, device_id: str) -> None:
        await self._ask_devices(zwave=self._press_refresh_targets(device_id))

    async def _ask_devices(self, zwave: Iterable[str] = (), other: Iterable[str] = ()) -> None:
        """Have the integrations read these entities' state from the devices themselves.

        Z-Wave entities only report what the device last sent, so they're read with zwave_js.refresh_value.
        Other entities get homeassistant.update_entity, which polls integrations that poll and is harmless
        for the rest. A changed state then reaches protection like any manual change.
        """
        calls = []
        if (zwave := sorted(set(zwave))) and self.hass.services.has_service("zwave_js", "refresh_value"):
            calls.append(("zwave_js", "refresh_value", zwave))
        if (other := sorted(set(other))) and self.hass.services.has_service("homeassistant", "update_entity"):
            calls.append(("homeassistant", "update_entity", other))
        for domain, service, targets in calls:
            try:
                async with asyncio.timeout(SERVICE_TIMEOUT):
                    await self.hass.services.async_call(domain, service, {"entity_id": targets}, blocking=True)
            except Exception as err:  # noqa: BLE001 - a slow or dead node must not stop the engine
                _LOGGER.debug("Couldn't read the state of %s: %s", targets, err)

    # ------------------------------------------------------------ device check

    @callback
    def _schedule_device_check(self) -> None:
        if self._device_check_unsub:
            self._device_check_unsub()
            self._device_check_unsub = None
        minutes = float(self.settings.get("device_check_min") or 0)
        if minutes > 0:
            self._device_check_unsub = async_track_time_interval(
                self.hass, self._device_check_due, timedelta(minutes=minutes))

    @callback
    def _device_check_due(self, _now: datetime) -> None:
        self.hass.async_create_task(self.async_check_devices())

    async def async_check_devices(self) -> None:
        """Ask every protected device for its real state, so a change HA never heard about gets undone.

        Skips devices with an override running (someone chose to use them) and anything not protected now.
        """
        now = self.now()
        reg = er.async_get(self.hass)
        sources = {entry.entry_id: entry.options.get(CONF_ENTITY_ID)
                   for entry in self.hass.config_entries.async_entries("switch_as_x")}
        zwave: set[str] = set()
        other: set[str] = set()
        for entity_id in self.timeline.entities:
            if entity_id in self.overrides or self.protected_desired(entity_id, now) is None:
                continue
            entry = reg.async_get(entity_id)
            if entry is None:
                other.add(entity_id)
                continue
            if entry.platform == "switch_as_x":
                src = sources.get(entry.config_entry_id)
                source = er.async_resolve_entity_id(reg, src) if src else None
                entry = reg.async_get(source) if source else None
                if entry is None:
                    continue
            (zwave if entry.platform == "zwave_js" else other).add(entry.entity_id)
        if zwave or other:
            await self._ask_devices(zwave, other)

    # ------------------------------------------------------------ overrides

    def _with_group(self, entity_id: str) -> list[str]:
        group = device_config(self.config, entity_id).get("override_group") or []
        return [entity_id, *[e for e in group if e != entity_id]]

    @callback
    def _on_bus_event(self, event: Event) -> None:
        data = dict(event.data)
        for entity_id, cfg in self.config["devices"].items():
            ov = (cfg or {}).get("override") or {}
            if ov.get("detector") != "event":
                continue
            is_start = gestures.event_matches(ov.get("start"), event.event_type, data)
            is_end = gestures.event_matches(ov.get("end"), event.event_type, data)
            if is_start and is_end:  # single-button remotes toggle
                is_start = entity_id not in self.overrides
                is_end = not is_start
            if is_start:
                self.start_override(self._with_group(entity_id), reason="override gesture")
            elif is_end and entity_id in self.overrides:
                self.end_override(self._with_group(entity_id), "end gesture")

    @callback
    def start_override(self, entity_ids: list[str], minutes: float | None = None, reason: str = "manual") -> None:
        now = self.now()
        names = []
        first_mins = 0.0
        for entity_id in entity_ids:
            cfg = device_config(self.config, entity_id)
            mins = float(minutes if minutes is not None else cfg["override_minutes"])
            first_mins = first_mins or mins
            until = now + timedelta(minutes=mins)
            self._cancel_revert(entity_id)
            if timer := self._override_timers.pop(entity_id, None):
                timer()
            self.overrides[entity_id] = {"until": until.isoformat(), "started": now.isoformat(), "reason": reason}
            self._override_timers[entity_id] = async_track_point_in_time(
                self.hass, partial(self._override_expired, entity_id), until)
            state = self.hass.states.get(entity_id)
            names.append(state.name if state else entity_id)
            self.log("override_start", f"Protection paused for {mins:g} min ({reason})", entity_id,
                     until=until.isoformat())
        if names and self.settings.get("notify_overrides"):
            self.notify(f"Override: {', '.join(names)} unprotected for {first_mins:g} min ({reason})")
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)

    @callback
    def _override_expired(self, entity_id: str, _now: datetime) -> None:
        self._override_timers.pop(entity_id, None)
        self.end_override([entity_id], "timer ended")

    @callback
    def end_override(self, entity_ids: list[str], reason: str = "manual") -> None:
        for entity_id in entity_ids:
            if self.overrides.pop(entity_id, None) is None:
                continue
            if timer := self._override_timers.pop(entity_id, None):
                timer()
            self._tracker(entity_id).reset()
            self._reverts.pop(entity_id, None)
            self.log("override_end", f"Protection resumed ({reason})", entity_id)
            after = device_config(self.config, entity_id)["after_override"]
            if after == "reassert":
                self.hass.async_create_task(self._reassert(entity_id))
            elif after == "next_transition":
                self.paused[entity_id] = "waiting for next scheduled change"
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)

    async def _reassert(self, entity_id: str) -> None:
        desired = self.protected_desired(entity_id, self.now())
        state = self.hass.states.get(entity_id)
        if desired and state and state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN) and not matches(
                state, desired.state):
            await self._apply(entity_id, desired.state, desired.attrs, "override ended")

    # ------------------------------------------------------------ test mode

    @property
    def simulating(self) -> bool:
        return self.simulation is not None

    @callback
    def start_simulation(self) -> None:
        """Pause the live engine for a manual step-through. Not allowed during Shabbat/Yom Tov."""
        if block := self.current_block():
            raise ValueError(f"Test mode can't run during {block.title}")
        if not self.simulating:
            for entity_id in list(self._pending_revert):
                self._cancel_revert(entity_id)
            self.log("simulation", "Test mode started: protection and scheduled changes are paused")
        self.simulation = {"started": self.now().isoformat()}
        self._touch_simulation()
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)

    @callback
    def _touch_simulation(self) -> None:
        """Keep the session alive; it ends by itself after SIMULATION_IDLE of no test activity."""
        if self._simulation_timer:
            self._simulation_timer()
        expires = self.now() + timedelta(minutes=SIMULATION_IDLE_MINUTES)
        self.simulation = {**(self.simulation or {}), "expires": expires.isoformat()}
        self._simulation_timer = async_track_point_in_time(self.hass, self._simulation_expired, expires)

    @callback
    def _simulation_expired(self, _now: datetime) -> None:
        self._simulation_timer = None
        self.stop_simulation("no activity for 30 min")

    async def async_simulate_apply(self, commands: list[dict[str, Any]]) -> None:
        if not self.simulating:
            raise ValueError("Test mode isn't running")
        self._touch_simulation()
        for c in commands:
            if (state := self.hass.states.get(c["entity_id"])) and state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                self._simulation_before.setdefault(c["entity_id"], "on" if is_on(state) else "off")
            await self._apply(c["entity_id"], c["state"], c.get("attrs") or {}, c.get("reason") or "test mode",
                              kind="simulation", force=True)

    @callback
    def stop_simulation(self, reason: str = "finished") -> None:
        """End test mode and put every device back to what the real schedule wants now."""
        if not self.simulating:
            return
        self.simulation = None
        if self._simulation_timer:
            self._simulation_timer()
            self._simulation_timer = None
        before, self._simulation_before = self._simulation_before, {}
        self.log("simulation", f"Test mode ended ({reason}); restoring devices")
        self.hass.async_create_task(self._restore_after_simulation(before))
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)

    async def _restore_after_simulation(self, before: dict[str, str]) -> None:
        """Devices the test touched go to the schedule's state now, or else back to how they were before."""
        now = self.now()
        for entity_id, previous in before.items():
            desired = self.timeline.desired_at(entity_id, now)
            want, attrs = (desired.state, desired.attrs) if desired else (previous, {})
            state = self.hass.states.get(entity_id)
            if state and state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN) and not matches(state, want):
                await self._apply(entity_id, want, attrs, "restored after the test", kind="simulation", force=True)
        await self.async_reconcile("test mode ended")

    # ------------------------------------------------------------ activity / notify / status

    @callback
    def log(self, kind: str, message: str, entity_id: str | None = None, **extra: Any) -> None:
        entry = self.store.add_activity(kind, message, entity_id, **extra)
        level = logging.WARNING if kind in ("error", "storm") else logging.INFO
        _LOGGER.log(level, "%s %s", entity_id or "", message)
        async_dispatcher_send(self.hass, SIGNAL_ACTIVITY, entry)

    @callback
    def notify(self, message: str) -> None:
        target = (self.settings.get("notify_service") or "").strip()
        if not target or "." not in target:
            return
        domain, service = target.split(".", 1)
        self.hass.async_create_task(self.hass.services.async_call(
            domain, service, {"title": "ShabBOT", "message": message}, blocking=False))

    def status(self) -> dict[str, Any]:
        now = self.now()
        block = self.current_block()
        rows = []
        for entity_id in self.managed_entities():
            state = self.hass.states.get(entity_id)
            desired = self.timeline.desired_at(entity_id, now)
            protected = self.protected_desired(entity_id, now) is not None
            rows.append({
                "entity_id": entity_id,
                "name": state.name if state else entity_id,
                "state": state.state if state else None,
                "desired": desired.to_dict() if desired else None,
                "in_sync": bool(desired is None or (state and matches(state, desired.state))),
                "protected": protected,
                "override": self.overrides.get(entity_id),
                "paused": self.paused.get(entity_id),
                "pending_revert": entity_id in self._pending_revert,
            })
        return {
            "now": now.isoformat(),
            "issur_melacha": block is not None,
            "block": {"id": block.id, "title": block.title, "start": block.start.isoformat(),
                      "end": block.end.isoformat()} if block else None,
            "dry_run": bool(self.settings.get("dry_run")),
            "protection": bool(self.settings.get("protection")),
            "simulation": self.simulation,
            "vacation": self.vacation(),
            "next_boundary": self._next_boundary.isoformat() if self._next_boundary else None,
            "omer_next": self.omer.next,
            "location": {"latitude": self.location.latitude, "longitude": self.location.longitude,
                         "time_zone": self.hass.config.time_zone, "elevation": self.location.elevation_m},
            "entities": rows,
        }
