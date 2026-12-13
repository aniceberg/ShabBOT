"""Respell Hebrew and Yiddish words so an English text-to-speech voice says them the way people do.

Adapted from Yehuda Haber's announcements fork (yehudahaber/ShabBOT, voice/pronounce.py). Matching is
whole-word and case-insensitive, and longer phrases go first, so "motzei Shabbat" is respelled as one
phrase rather than word by word. A user row overrides the built-in spelling of that word; a row that
spells a word as itself has it said as written.
"""

from __future__ import annotations

import re
from typing import Any

DEFAULT_PRONUNCIATIONS: dict[str, str] = {
    "eruv tavshilin": "eh-roov tahv-shee-lin",
    "rosh hashana": "rohsh hah-shah-nah",
    "rosh hashanah": "rohsh hah-shah-nah",
    "yom kippur": "yohm kih-poor",
    "shmini atzeret": "shmee-nee aht-zeh-ret",
    "shemini atzeret": "shmee-nee aht-zeh-ret",
    "simchat torah": "sim-khaht toh-rah",
    "sukkot": "soo-koht",
    "pesach": "peh-sahkh",
    "shavuot": "shah-voo-oht",
    "motzei shabbat": "moht-zay shah-baht",
    "motzaei shabbat": "moht-zay shah-baht",
    "sefirat haomer": "seh-fee-raht hah-oh-mer",
    "yom tov": "yohm tohv",
    "yomtov": "yohm tohv",
    "motzei": "moht-zay",
    "motzaei": "moht-zay",
    "shabbat": "shah-baht",
    "shabbos": "shah-bus",
    "havdalah": "hahv-dah-lah",
    "melacha": "meh-lah-khah",
    "muttar": "moo-tahr",
    "shkia": "shkee-ah",
    "chag": "khahg",
    "erev": "eh-rev",
    "eruv": "eh-roov",
    "tzeit": "tzayt",
    "issur": "ee-soor",
    "kiddush": "kih-dush",
    "omer": "oh-mer",
}

MAX_ROWS = 100
MAX_WORD = 80
MAX_SAYS = 160
_WORD = re.compile(r"^\w[\w\s'’./-]*$")
_HEBREW_LANGUAGE = re.compile(r"^(he|iw)([-_]|$)", re.IGNORECASE)


def is_hebrew_voice(language: str | None) -> bool:
    """A Hebrew voice reads Hebrew itself, so nothing is respelled for it."""
    return bool(language and _HEBREW_LANGUAGE.match(language))


def merged(rows: dict[str, str] | None) -> dict[str, str]:
    """The built-in list with the user's rows laid over it."""
    return {**DEFAULT_PRONUNCIATIONS, **{k.lower(): v for k, v in (rows or {}).items()}}


def respell(text: str, mapping: dict[str, str]) -> str:
    """Replace whole words and phrases, longest first. Anything else stays as written."""
    if not text or not mapping:
        return text
    items = sorted(((k.strip(), v.strip()) for k, v in mapping.items() if k.strip() and v.strip()),
                   key=lambda kv: len(kv[0]), reverse=True)
    if not items:
        return text
    # One pass over the text, so a respelling is never respelled again by a shorter word.
    lookup = {re.sub(r"\s+", " ", k.lower()): v for k, v in items}
    pattern = re.compile(r"(?<!\w)(" + "|".join(r"\s+".join(map(re.escape, k.split())) for k, _ in items) + r")(?!\w)",
                         re.IGNORECASE)
    return pattern.sub(lambda m: lookup[re.sub(r"\s+", " ", m.group(1).lower())], text)


def coerce_rows(value: Any) -> dict[str, str]:
    """Validate the user's rows: lower-cased words, non-blank respellings."""
    if value in (None, {}):
        return {}
    if not isinstance(value, dict):
        raise ValueError("Pronunciations must be a list of words and how to say them")
    rows: dict[str, str] = {}
    for raw_word, raw_says in value.items():
        word = re.sub(r"\s+", " ", str(raw_word).strip().lower())
        says = str(raw_says or "").strip()
        if not word or not says:
            continue
        if len(word) > MAX_WORD or not _WORD.match(word):
            raise ValueError(f"“{raw_word}” isn't a simple word or phrase")
        if len(says) > MAX_SAYS:
            raise ValueError(f"How to say “{word}” is too long")
        rows[word] = says
    if len(rows) > MAX_ROWS:
        raise ValueError(f"At most {MAX_ROWS} pronunciations")
    return rows
