"""Spoken reminders before and after Shabbat and Yom Tov: which sentences are said, and when.

Ported from Yehuda Haber's announcements fork (yehudahaber/ShabBOT, voice/announcements.py and
voice/wording.py). Times come from the blocks the calendar already builds, so candle lighting, early
Shabbat and havdalah always match the device schedules.

Each night of a block is one of two kinds:

- **Candles before shkia**: the first night (erev Shabbat or erev Yom Tov, including an early
  Shabbat), and a later night that enters Shabbat (Yom Tov into Shabbat). Speak the candle-lighting
  countdown, "it's candle lighting time", the shkia countdown marks that fall after candle lighting,
  and the final "stop all melacha" warning.
- **Next-meal preparation**: a later Yom Tov night that is not Shabbat. Its night starts after the
  previous day ends, so there is no shkia countdown. A countdown runs to the moment preparing for the
  next meal may begin, and one sentence is said then.

"Melacha is permitted" (motzei) is said once, when the whole block ends, never on a night that is
still inside it. Nothing is said late: a reminder whose moment passed while Home Assistant was down
is dropped.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import re
from typing import Any

from . import jcal

CANDLE = "candle"
CANDLE_NOW = "candle_now"
SHKIA = "shkia"
SHKIA_FINAL = "shkia_final"
MOTZEI = "motzei"
NEXT_MEAL = "next_meal"
NEXT_MEAL_NOW = "next_meal_now"

# On/off switches in the panel. next_meal also covers the sentence said when preparation may begin.
GROUPS = (CANDLE, CANDLE_NOW, SHKIA, SHKIA_FINAL, MOTZEI, NEXT_MEAL)
MARK_GROUPS = (CANDLE, SHKIA, NEXT_MEAL)
TEMPLATE_KINDS = (CANDLE, CANDLE_NOW, SHKIA, SHKIA_FINAL, MOTZEI, NEXT_MEAL, NEXT_MEAL_NOW)
MARK_MAX = 12 * 60

DEFAULT_TEMPLATES: dict[str, str] = {
    CANDLE: "{About} until candle lighting, {time}.",
    CANDLE_NOW: "It's candle lighting time.",
    SHKIA: "{About} until shkia.",
    SHKIA_FINAL: "Shkia is in {about}. Time to stop all melacha.",
    MOTZEI: "It's motzei {occasion}. Melacha is permitted.",
    NEXT_MEAL: "{About} until you can start getting the next meal ready.",
    NEXT_MEAL_NOW: "You can start getting the next meal ready now.",
}
DEFAULT_MARKS = [60, 30, 15, 5]

_HOURS = ("twelve", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven")
_FIVES = {5: "five", 10: "ten", 15: "fifteen", 20: "twenty", 25: "twenty-five", 30: "thirty", 35: "thirty-five",
          40: "forty", 45: "forty-five", 50: "fifty", 55: "fifty-five"}
_WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight", 9: "nine",
          10: "ten"}
_DAY_NUMBER = re.compile(r"\s+(I|II|VII|VIII)$")


# ---------------------------------------------------------------- wording


def about_minutes(minutes: int) -> str:
    """A length the way a person says it: 'about twenty minutes', 'about half an hour', 'about an hour'."""
    n = abs(int(minutes))
    if n <= 0:
        return "less than a minute"
    if n == 1:
        return "about a minute"
    if n == 2:
        return "about a couple of minutes"
    if n <= 4:
        return "about a few minutes"
    rounded = max(5, round(n / 5) * 5)
    if rounded == 30:
        return "about half an hour"
    if rounded < 60:
        return f"about {_FIVES[rounded]} minutes"
    hours, rem = divmod(rounded, 60)
    hour = "an hour" if hours == 1 else f"{hours} hours"
    if rem == 0:
        return f"about {hour}"
    if rem == 30:
        return f"about {hour} and a half"
    return f"about {hour} and {_FIVES[rem]} minutes"


def natural_time(moment: datetime) -> str:
    """'at 6:08', 'at six', 'a little after six' or 'just before seven'."""
    rounded = (moment + timedelta(seconds=30)).replace(second=0, microsecond=0)
    minute, hour12 = rounded.minute, rounded.hour % 12
    if minute == 0:
        return f"at {_HOURS[hour12]}"
    if minute <= 3:
        return f"a little after {_HOURS[hour12]}"
    if minute >= 57:
        return f"just before {_HOURS[(hour12 + 1) % 12]}"
    return f"at {hour12 or 12}:{minute:02d}"


def minutes_words(minutes: int) -> str:
    """'one minute', 'five minutes', '42 minutes'."""
    n = abs(int(minutes))
    if n == 0:
        return "less than a minute"
    return f"{_WORDS.get(n, str(n))} {'minute' if n == 1 else 'minutes'}"


class _Keep(dict):
    """An unknown placeholder stays visible in the sentence instead of failing."""

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def render(template: str, fields: dict[str, Any]) -> str | None:
    """Fill a template. None for a broken one (unbalanced braces)."""
    try:
        return template.format_map(_Keep(fields))
    except (ValueError, IndexError):
        return None


def shift(moment: datetime, seconds: float) -> datetime:
    """Move an instant by real seconds (through UTC, so a daylight-saving change can't stretch it)."""
    return (moment.astimezone(UTC) + timedelta(seconds=seconds)).astimezone(moment.tzinfo)


# ---------------------------------------------------------------- config


def coerce_marks(value: Any) -> list[int]:
    """Unique minute marks, longest first."""
    marks = {int(v) for v in (value or [])}
    if any(not 1 <= m <= MARK_MAX for m in marks):
        raise ValueError(f"Minute marks must be between 1 and {MARK_MAX}")
    return sorted(marks, reverse=True)


def options(cfg: dict[str, Any]) -> tuple[dict[str, bool], dict[str, list[int]], dict[str, str], int]:
    """Groups, marks and templates with defaults filled in, and the final-warning minutes."""
    groups = {g: bool((cfg.get("groups") or {}).get(g, True)) for g in GROUPS}
    marks = {}
    for g in MARK_GROUPS:
        try:
            marks[g] = coerce_marks((cfg.get("marks") or {}).get(g, DEFAULT_MARKS))
        except (TypeError, ValueError):
            marks[g] = list(DEFAULT_MARKS)
    templates = {k: str((cfg.get("templates") or {}).get(k, DEFAULT_TEMPLATES[k])) for k in TEMPLATE_KINDS}
    final_min = int(cfg.get("final_min", 1) or 0)
    return groups, marks, templates, final_min if 0 < final_min <= 180 else 1


# ---------------------------------------------------------------- planning


@dataclass(frozen=True, slots=True)
class Reminder:
    """One sentence, at the moment it should be heard."""

    kind: str
    block_id: str
    at: datetime
    minutes: int
    text: str

    def as_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "block_id": self.block_id, "at": self.at.isoformat(), "minutes": self.minutes,
                "text": self.text}


def holiday_name(name: str) -> str:
    """'Pesach II' -> 'Pesach': motzei is the end of the holiday, not of one numbered day."""
    return _DAY_NUMBER.sub("", name)


def _occasion(slot: jcal.Slot) -> str:
    if slot.holiday and slot.is_shabbat:
        return f"{holiday_name(slot.holiday.name)} on Shabbat"
    return holiday_name(slot.holiday.name) if slot.holiday else "Shabbat"


def _closing_name(block: jcal.Block) -> str:
    """What motzei leaves: Shabbat, or the Yom Tov that is ending."""
    last = block.days[-1]
    if last.weekday() == 5:
        return "Shabbat"
    for slot in reversed(block.slots):
        if slot.day == last and slot.holiday:
            return holiday_name(slot.holiday.name)
    return "Yom Tov"


def havdalah_minutes(block: jcal.Block, minhag: jcal.Minhag) -> int:
    """How many minutes after shkia the block ends, for the {minutes} and {about} of motzei."""
    if minhag.havdalah_mode == "minutes":
        return int(minhag.havdalah_minutes)
    sunset = block.slots[-1].anchors.get("sunset")  # the last slot is the last day's daytime
    return round((block.end - sunset).total_seconds() / 60) if sunset else 0


def plan(blocks: list[jcal.Block], minhag: jcal.Minhag, cfg: dict[str, Any]) -> list[Reminder]:
    """Every reminder for these blocks, in speaking order."""
    groups, marks, templates, final_min = options(cfg)
    out: list[Reminder] = []

    def add(kind: str, block: jcal.Block, at: datetime, minutes: int, event_at: datetime, occasion: str) -> None:
        template = templates[kind]
        if not template.strip():
            return  # a blank wording turns that sentence off
        about = about_minutes(minutes)
        fields = {"minutes": minutes, "unit": "minute" if minutes == 1 else "minutes",
                  "minutes_words": minutes_words(minutes), "about": about, "About": about[:1].upper() + about[1:],
                  "time": natural_time(event_at), "occasion": occasion, "title": block.title}
        text = render(template, fields) or render(DEFAULT_TEMPLATES[kind], fields)
        if text:
            out.append(Reminder(kind, block.id, at, minutes, text))

    for block in blocks:
        for slot in block.slots:
            if slot.part is not jcal.Part.NIGHT or "sunset" not in slot.anchors:
                continue
            sunset, start, occasion = slot.anchors["sunset"], slot.start, _occasion(slot)
            if start > sunset:  # a later Yom Tov night: the previous day has ended
                if groups[NEXT_MEAL]:
                    for m in marks[NEXT_MEAL]:
                        add(NEXT_MEAL, block, shift(start, -m * 60), m, start, occasion)
                    add(NEXT_MEAL_NOW, block, start, 0, start, occasion)
                continue
            if groups[CANDLE]:
                for m in marks[CANDLE]:
                    add(CANDLE, block, shift(start, -m * 60), m, start, occasion)
            if groups[CANDLE_NOW]:
                add(CANDLE_NOW, block, start, 0, start, occasion)
            final_at = shift(sunset, -final_min * 60)
            final_on = groups[SHKIA_FINAL] and final_at > start
            if groups[SHKIA]:
                for m in marks[SHKIA]:
                    at = shift(sunset, -m * 60)
                    # Only once candles are lit (before that it's the candle countdown), and not over the final warning.
                    if at > start and not (final_on and at == final_at):
                        add(SHKIA, block, at, m, sunset, occasion)
            if final_on:
                add(SHKIA_FINAL, block, final_at, final_min, sunset, occasion)
        if groups[MOTZEI] and block.slots:
            add(MOTZEI, block, block.end, havdalah_minutes(block, minhag), block.end, _closing_name(block))

    out.sort(key=lambda r: (r.at, TEMPLATE_KINDS.index(r.kind)))
    return out
