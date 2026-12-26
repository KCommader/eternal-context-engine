"""Date awareness for search.

"What did we fix today" or "latest garden status" asks for the newest note, not for
the note that repeats the word "today". `time_intent` recognises such questions
(English and Spanish), and `note_date` tells how old a piece of a note is.
"""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, timedelta


@dataclass(frozen=True)
class TimeIntent:
    topic: str          # the question without its time words
    start: date | None  # the period asked about; None = "the newest there is"
    end: date
    half_life: float    # days after which a note counts half as recent


# (pattern, first day back, last day back); None = no fixed period
_PERIODS: list[tuple[str, int | None, int]] = [
    (r"yesterday|last night|ayer|anoche", 1, 1),
    (r"today|tonight|this morning|this afternoon|hoy|esta ma[nñ]ana|esta tarde|esta noche", 0, 0),
    (r"(?:this|past|last) week|(?:last|past) few days|these days|esta semana|(?:la )?semana pasada|estos d[ií]as", 7, 0),
    (r"(?:this|past|last) month|este mes|(?:el )?mes pasado", 31, 0),
    (r"(?:the )?(?:latest|newest|most recent|recent|recently|lately)"
     r"|(?:lo |la |el |los |las )?(?:m[aá]s recientes?|m[aá]s nuev[oa]s?|recientes?|recientemente|[uú]ltim[oa]s?)", None, 0),
]
# A word that is part of a file name (TODAY.md, LATEST_DIGEST) is not a time word.
_COMPILED = [(re.compile(rf"(?<![\w./-])(?:{p})(?![\w/-]|\.\w)", re.I), a, b) for p, a, b in _PERIODS]


def time_intent(query: str, today: date, after_midnight: bool = False) -> TimeIntent | None:
    """`after_midnight`: at 1 AM "today" still means the day that just ended, so the
    period reaches one day further back."""
    for pattern, first, last in _COMPILED:
        if not pattern.search(query):
            continue
        topic = query
        for other, _, _ in _COMPILED:
            topic = other.sub(" ", topic)
        topic = " ".join(topic.split()).strip(" ?¿!¡.,") or query
        if first is None:
            return TimeIntent(topic, None, today, 21.0)
        if after_midnight and first <= 1:
            first += 1
        return TimeIntent(topic, today - timedelta(days=first), today - timedelta(days=last), 2.0 if first <= 2 else 7.0)
    return None


_DAY = re.compile(r"(?<!\d)(20\d\d)-(\d\d)-(\d\d)(?!\d)")
_MONTH = re.compile(r"(?<!\d)(20\d\d)-(\d\d)(?![\d-])")


def _day_in(text: str) -> date | None:
    m = _DAY.search(text)
    try:
        return date(*map(int, m.groups())) if m else None
    except ValueError:
        return None


def path_date(path: str, modified: date) -> date:
    """The date in the file name (a month counts as its last day), else the day it was last saved."""
    name = path.rsplit("/", 1)[-1]
    named = _day_in(name)
    if named is None and (m := _MONTH.search(name)):
        year, month = int(m[1]), int(m[2])
        if 1 <= month <= 12:
            named = date(year, month, calendar.monthrange(year, month)[1])
    return min(named, modified) if named else modified


def note_date(path: str, text: str, modified: date) -> date:
    """The date of one piece of a note: the one in its heading ("## 2026-12-24 — ..."),
    else the one of its file. Long logs mix months, so the heading wins."""
    for line in text.splitlines()[:4]:
        if line.lstrip("- ").startswith("#") or line.startswith("- 20"):
            if found := _day_in(line):
                return min(found, modified)
    return path_date(path, modified)


def recency_factor(day: date, intent: TimeIntent) -> float:
    """1.0 for notes from the period asked about, fading to 0.3 for older ones."""
    if intent.start is not None and intent.start <= day <= intent.end:
        return 1.0
    edge = intent.end if intent.start is None else intent.start
    away = abs((edge - day).days)
    return 0.3 + (0.7 if intent.start is None else 0.5) * 0.5 ** (away / intent.half_life)
