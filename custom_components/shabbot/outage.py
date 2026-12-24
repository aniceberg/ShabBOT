"""Outage recovery: notice that ShabBOT wasn't running, and put devices where they should be afterwards.

A saved heartbeat says when ShabBOT last ran, and the kernel's boot ID says whether the whole machine went
down since. After any gap, devices go to the state scheduled now, and get the last change they missed. After
a reboot (perhaps a power cut, when outlets can come back in any state) the last scheduled "off" of this
Shabbat/Yom Tov is also sent again. Devices still offline are retried for a while.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
import time
from typing import TYPE_CHECKING, Any

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import callback
from homeassistant.util import dt as dt_util

from .core import jcal, planner

if TYPE_CHECKING:
    from .manager import ShabbotManager

BOOT_ID_FILE = Path("/proc/sys/kernel/random/boot_id")  # new on every boot; containers see the host's
RETRY = timedelta(minutes=30)  # how long to wait for devices that are still offline
NOTABLE_GAP = timedelta(minutes=5)  # a shorter gap is an ordinary restart, not worth reporting
MISSED_MAX_AGE = timedelta(hours=12)  # once Shabbat is over, an older missed change is no longer wanted
CLOCK_JUMP = timedelta(minutes=1)
# After a reboot these are sent their state even if Home Assistant already shows it, as that may be a stale
# value from before the outage. Others (climate, fans, ...) could lose their mode or speed by it.
RESEND_DOMAINS = {"switch", "light"}


def read_boot_id() -> str | None:
    """This boot's ID, or None where the system has none (e.g. macOS)."""
    try:
        return BOOT_ID_FILE.read_text().strip() or None
    except OSError:
        return None


@dataclass(slots=True)
class Want:
    state: str
    attrs: dict[str, Any]
    reason: str


class OutageRecovery:
    """Keeps the heartbeat, and recovers after a gap in it."""

    def __init__(self, m: ShabbotManager) -> None:
        self.m = m
        self.pending: dict[str, Want | None] = {}  # offline device -> missed change (None = just the schedule)
        self._retry_until: datetime | None = None
        self._resend = False  # the current recovery follows a reboot
        self._boot_id: str | None = None
        self._ready = False  # no heartbeat until the last gap has been dealt with
        self._last: tuple[datetime, float] | None = None  # wall clock and monotonic clock at the last tick
        self._rebooted_at: float | None = None  # monotonic

    # ------------------------------------------------------------ heartbeat

    async def async_start(self) -> None:
        self._mark()
        self._boot_id = await self.m.hass.async_add_executor_job(read_boot_id)
        beat = await self.m.store.async_load_heartbeat()
        alive = dt_util.parse_datetime(beat.get("alive") or "")
        rebooted = bool(self._boot_id and beat.get("boot_id") and beat["boot_id"] != self._boot_id)
        if rebooted:
            self._rebooted_at = time.monotonic()
        await self._recover(alive, rebooted)

    async def async_beat(self) -> None:
        if self._ready:
            await self.m.store.async_save_heartbeat(
                {"alive": dt_util.utcnow().isoformat(), "boot_id": self._boot_id})

    def _mark(self) -> None:
        self._last = (dt_util.utcnow(), time.monotonic())

    @callback
    def tick(self) -> set[str]:
        """Every minute: heartbeat, clock check, retries. Returns the devices protection should leave to us."""
        if not self._ready:
            return set(self.m.timeline.entities)  # still recovering
        last_wall, last_mono = self._last or (dt_util.utcnow(), time.monotonic())
        self._mark()
        jumped = (dt_util.utcnow() - last_wall) - timedelta(seconds=time.monotonic() - last_mono)
        if jumped > CLOCK_JUMP:
            # The machine slept, or started with an old time (no clock battery) and has only now been corrected.
            # Timers are late by as much, so plan again.
            recent = self._rebooted_at is not None and time.monotonic() - self._rebooted_at < RETRY.total_seconds()
            self._ready = False
            self.m.rebuild()
            self.m.hass.async_create_task(self._recover(last_wall, recent))
            return set(self.m.timeline.entities)
        self.m.hass.async_create_task(self.async_beat())
        return self._retry()

    # ------------------------------------------------------------ recovery

    async def _recover(self, alive: datetime | None, rebooted: bool) -> None:
        try:
            await self._recover_gap(alive, rebooted)
        finally:
            self._ready = True
            await self.async_beat()

    async def _recover_gap(self, alive: datetime | None, rebooted: bool) -> None:
        m = self.m
        now = m.now()
        self.pending = {}
        self._resend = rebooted
        self._retry_until = now + RETRY
        if m.simulating or m.vacation():
            return
        missed = self._missed(alive.astimezone(now.tzinfo), now, rebooted) if alive else {}
        jobs = []
        for entity_id in m.timeline.entities:
            if entity_id in m.overrides or not (want := self._want(entity_id, now, missed.get(entity_id))):
                continue
            if self._offline(entity_id):
                self.pending[entity_id] = missed.get(entity_id)
            elif self._needs(entity_id, want):
                jobs.append(m._apply(entity_id, want.state, want.attrs, want.reason))
        count = sum(await asyncio.gather(*jobs))
        self._report(alive, now, rebooted, count)

    def _want(self, entity_id: str, now: datetime, missed: Want | None) -> Want | None:
        """What the schedule wants now, or else the change the device missed."""
        if desired := self.m.timeline.desired_at(entity_id, now):
            why = "after a reboot or power cut" if self._resend else "Home Assistant started"
            return Want(desired.state, desired.attrs, f"{desired.routine_name} ({why})")
        return missed

    def _missed(self, alive: datetime, now: datetime, rebooted: bool) -> dict[str, Want]:
        """The last scheduled change of each device that has nothing scheduled now, if it should be sent."""
        m = self.m
        block = m.current_block()
        since = alive
        if rebooted:
            down_in = jcal.block_at(alive, m.location, m.minhag)
            # Just before, so a change at the very start of the block counts.
            since = min([alive, *(b.start - timedelta(seconds=1) for b in (block, down_in) if b)])
        last: dict[str, tuple[datetime, planner.BoundaryCommand]] = {}
        for entity_id in m.timeline.entities:
            if m.timeline.desired_at(entity_id, now) is None and (
                    found := planner.last_command(m.timeline, entity_id, since, now)):
                last[entity_id] = found
        out = {}
        for entity_id, (at, cmd) in last.items():
            if rebooted and cmd.state == "off":
                wanted = True
            else:
                wanted = at > alive and (now - at <= MISSED_MAX_AGE or (block is not None and at >= block.start))
            if wanted and not self._superseded(entity_id, at, cmd.state, now, last):
                verb = "missed during the outage" if at > alive else "sent again after a reboot or power cut"
                out[entity_id] = Want(cmd.state, cmd.attrs, f"{cmd.reason} ({verb})")
        return out

    def _superseded(self, entity_id: str, at: datetime, state: str, now: datetime,
                    last: dict[str, tuple[datetime, planner.BoundaryCommand]]) -> bool:
        """Another entity for the same device (a group, a wrapped switch) has a newer say in its state."""
        for link in self.m.links.get(entity_id, ()):
            other = link.b if link.a == entity_id else link.a
            desired = self.m.timeline.desired_at(other, now)
            if desired is not None:
                if desired.state != state:
                    return True
            elif other in last and last[other][0] > at and last[other][1].state != state:
                return True
        return False

    def _offline(self, entity_id: str) -> bool:
        state = self.m.hass.states.get(entity_id)
        return state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN)

    def _needs(self, entity_id: str, want: Want) -> bool:
        if self._resend and entity_id.split(".", 1)[0] in RESEND_DOMAINS:
            return True
        return not self.m.in_state(entity_id, want.state)

    # ------------------------------------------------------------ devices that were offline

    @callback
    def note_command(self, entity_id: str, command: planner.BoundaryCommand) -> None:
        """A scheduled change came up while we wait for the device: it replaces the one missed."""
        if entity_id in self.pending:
            self.pending[entity_id] = Want(command.state, command.attrs, command.reason)

    @callback
    def _retry(self) -> set[str]:
        m = self.m
        if not self.pending:
            return set()
        if m.vacation():
            self.pending = {}
            return set()
        if m.simulating:
            return set()
        now = m.now()
        handled = set(self.pending)
        for entity_id, missed in list(self.pending.items()):
            if entity_id not in m.timeline.entities or entity_id in m.overrides:
                del self.pending[entity_id]
                continue
            want = self._want(entity_id, now, missed)
            if want is None:
                continue  # its row just ended; note_command may be about to say what comes next
            if not self._offline(entity_id):
                del self.pending[entity_id]
                if self._needs(entity_id, want):
                    m.hass.async_create_task(m._apply(entity_id, want.state, want.attrs, want.reason))
        if self.pending and self._retry_until and now >= self._retry_until:
            if names := ", ".join(sorted(e for e, missed in self.pending.items() if self._want(e, now, missed))):
                m.log("error", f"Still offline {RETRY.seconds // 60} minutes after starting, so not set: {names}")
            self.pending = {}
        return handled

    # ------------------------------------------------------------ report

    def _report(self, alive: datetime | None, now: datetime, rebooted: bool, count: int) -> None:
        m = self.m
        if alive is None or not (rebooted or now - alive >= NOTABLE_GAP):
            return
        start = alive.astimezone(now.tzinfo)
        fmt = "%-I:%M %p" if start.date() == now.date() else "%a %-I:%M %p"
        parts = [f"ShabBOT wasn't running from {start.strftime(fmt)} to {now.strftime(fmt)}"]
        if rebooted:
            parts.append("the machine rebooted (perhaps a power cut)")
        verb = "would set" if m.settings.get("dry_run") else "set"
        parts.append(f"{verb} {count} device{'' if count == 1 else 's'}")
        if self.pending:
            parts.append(f"{len(self.pending)} still offline, retrying for {RETRY.seconds // 60} min")
        message = "; ".join(parts)
        m.log("outage", message)
        if count or self.pending or m.current_block() or jcal.block_at(alive, m.location, m.minhag):
            m.notify(message)
