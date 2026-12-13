"""Spoken reminders before and after Shabbat and Yom Tov: keeps one timer for the next one and speaks it."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.core import CALLBACK_TYPE, callback
from homeassistant.helpers.event import async_track_point_in_time

from .core import reminders
from .speech import async_speak

if TYPE_CHECKING:
    from .manager import ShabbotManager

LOOKAHEAD_DAYS = 10
LABELS = {
    reminders.CANDLE: "candle-lighting countdown",
    reminders.CANDLE_NOW: "candle lighting",
    reminders.SHKIA: "shkia countdown",
    reminders.SHKIA_FINAL: "stop-melacha warning",
    reminders.MOTZEI: "motzei",
    reminders.NEXT_MEAL: "next-meal countdown",
    reminders.NEXT_MEAL_NOW: "next-meal preparation",
}


class ReminderAnnouncer:
    """Schedules the next spoken reminder from the upcoming blocks."""

    def __init__(self, m: ShabbotManager) -> None:
        self.m = m
        self._unsub: CALLBACK_TYPE | None = None
        self.next: list[reminders.Reminder] = []  # what the timer will say (same moment)

    @property
    def cfg(self) -> dict[str, Any]:
        return self.m.config["reminders"]

    def fire_at(self, r: reminders.Reminder, cfg: dict[str, Any] | None = None) -> datetime:
        """When to start speaking: early by the lead, so speaker buffering lands on the moment."""
        return reminders.shift(r.at, -float((cfg or self.cfg).get("lead_s") or 0))

    def upcoming(self, cfg: dict[str, Any] | None = None, days: int = LOOKAHEAD_DAYS) -> list[reminders.Reminder]:
        """Reminders still ahead in the next `days` days (with draft settings if given)."""
        cfg = cfg or self.cfg
        now = self.m.now()
        return [r for r in reminders.plan(self.m.upcoming_blocks(days), self.m.minhag, cfg)
                if self.fire_at(r, cfg) > now]

    @callback
    def schedule(self) -> None:
        self.cancel()
        self.next = []
        if not self.cfg.get("enabled"):
            return
        ahead = self.upcoming()
        if not ahead:
            return
        first = self.fire_at(ahead[0])
        self.next = [r for r in ahead if self.fire_at(r) == first]
        self._unsub = async_track_point_in_time(self.m.hass, self._fire, first)

    @callback
    def cancel(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None

    @callback
    def _fire(self, _now: datetime) -> None:
        self._unsub = None
        due, self.next = self.next, []
        if due:
            self.m.hass.async_create_task(self._speak_all(due))
        # Look again just after this moment, so the same reminders aren't picked twice.
        self._unsub = async_track_point_in_time(self.m.hass, self._reschedule, _now + timedelta(seconds=1))

    @callback
    def _reschedule(self, _now: datetime) -> None:
        self._unsub = None
        self.schedule()

    async def _speak_all(self, due: list[reminders.Reminder]) -> None:
        for r in due:
            label = f"reminder ({LABELS[r.kind]})"
            if self.m.simulating:
                self.m.log("reminder", f"Skipped {label} during test mode: {r.text}")
                continue
            await async_speak(self.m, self.cfg, r.text, label, "reminder")

    async def async_test(self, text: str, cfg: dict[str, Any] | None = None) -> None:
        """Say one sentence now, even in dry run (the panel's test button)."""
        await async_speak(self.m, cfg or self.cfg, text, "reminder", "reminder", force=True)
