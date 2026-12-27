"""Date-aware search: which questions count as time questions, and how old a note is."""
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "engine"))
from time_sense import note_date, path_date, recency_factor, time_intent  # noqa: E402

TODAY = date(2026, 12, 24)


@pytest.mark.parametrize("query, topic, days_back", [
    ("what did we fix in ECE today", "what did we fix in ECE", 0),
    ("qué arreglamos hoy en ECE", "qué arreglamos en ECE", 0),
    ("what did we decide yesterday", "what did we decide", 1),
    ("orchard changes this week", "orchard changes", 7),
    ("latest garden status", "garden status", None),
    ("último programa de entrenamiento", "programa de entrenamiento", None),
])
def test_time_questions(query, topic, days_back):
    intent = time_intent(query, TODAY)
    assert intent.topic == topic
    assert intent.start == (None if days_back is None else TODAY - timedelta(days=days_back))


@pytest.mark.parametrize("query", [
    "XYZ status", "TODAY.md format", "what does LATEST_DIGEST contain", "Projects/xyz/TODAY", "pausar la tienda XYZ",
])
def test_other_questions_are_left_alone(query):
    assert time_intent(query, TODAY) is None


def test_only_time_words_keeps_the_question():
    assert time_intent("today", TODAY).topic == "today"


def test_dates():
    saved = date(2026, 12, 24)
    assert path_date("Projects/garden/STATUS_2026-10-27.md", saved) == date(2026, 10, 27)
    assert path_date("Archive/memory/2026-03.md", saved) == date(2026, 3, 31)
    assert path_date("Archive/memory/2026-12.md", saved) == saved
    assert path_date("Knowledge/BOOKS.md", saved) == saved
    log = "Agents/claude/LAST_SESSION.md"
    assert note_date(log, "## 2026-09-22 — what changed\n\ntext", saved) == date(2026, 9, 22)
    assert note_date(log, "plain text about 2026-01-01", saved) == saved
    assert path_date("x_2026-99-99.md", saved) == saved


def test_newer_is_never_worse():
    for query in ("latest news", "news today", "news this week"):
        intent = time_intent(query, TODAY)
        factors = [recency_factor(TODAY - timedelta(days=d), intent) for d in (0, 10, 40, 400)]
        assert factors == sorted(factors, reverse=True) and factors[0] == 1.0 and factors[-1] >= 0.3
    yesterday = time_intent("news yesterday", TODAY)
    assert recency_factor(TODAY - timedelta(days=1), yesterday) > recency_factor(TODAY, yesterday)


def test_latest_finds_the_newest_note(engine_instance, temp_vault, monkeypatch):
    folder = temp_vault / "Projects"
    folder.mkdir(exist_ok=True)
    old, new = folder / "orchard_2026-01-05.md", folder / "orchard_2026-12-20.md"
    old.write_text("# Orchard status\n\nOrchard status report: orchard status is planting mango trees.\n", encoding="utf-8")
    new.write_text("# Orchard notes\n\nThe orchard now has avocado trees and a new fence.\n", encoding="utf-8")
    monkeypatch.setattr(type(engine_instance), "_today", staticmethod(lambda: TODAY))
    try:
        for note in (old, new):
            engine_instance.index_file(note)
        first = lambda q: engine_instance.search_with_grounding(q, top_k=3)["results"][0]  # noqa: E731
        assert first("orchard status")["path"].endswith("2026-01-05.md")
        top = first("latest orchard status")
        assert top["path"].endswith("2026-12-20.md") and top["note_date"] == "2026-12-20"
    finally:
        for note in (old, new):
            note.unlink()
        engine_instance.prune_missing()
    assert not any("orchard" in p for p in engine_instance._manifest)


def test_after_midnight_today_includes_the_day_that_just_ended():
    late = time_intent("what did we fix today", TODAY, after_midnight=True)
    assert (late.start, late.end) == (TODAY - timedelta(days=1), TODAY)
    assert recency_factor(TODAY - timedelta(days=1), late) == recency_factor(TODAY, late) == 1.0
