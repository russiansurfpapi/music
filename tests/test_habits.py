"""habits.py: parsing, quote verification, merge/dedupe, search. No network."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import habits  # noqa: E402


def _use_tmp(monkeypatch, tmp_path):
    monkeypatch.setattr(habits, "HABITS_DIR", tmp_path / "habits")
    monkeypatch.setattr(habits, "EXPORT_PATH", tmp_path / "HABITS.md")


def test_parse_json_array_ignores_trailing_prose_and_brackets_in_strings():
    text = 'Here: [{"habit": "Eats [rarely] meat", "category": "food"}] Hope [this] helps'
    assert habits.parse_json_array(text) == [{"habit": "Eats [rarely] meat", "category": "food"}]
    assert habits.parse_json_array("no json") == []


def test_clean_habits_drops_invented_quotes_and_bad_categories():
    content = "--- Interview (http://x) ---\nI surf at dawn — “the ocean is my church”, he said."
    sources = [{"title": "Interview", "url": "http://x"}]
    raw = [
        {"category": "routine", "habit": "Surfs at dawn", "quote": 'the ocean is my church',
         "source": "Interview", "try_it": "Get outside first"},
        {"category": "routine", "habit": "Meditates", "quote": "I meditate daily", "source": "Interview"},
        {"category": "astrology", "habit": "Reads horoscopes", "quote": ""},
        {"category": "fun", "habit": ""},
    ]
    out = habits.clean_habits(raw, content, sources)
    assert [h["habit"] for h in out] == ["Surfs at dawn", "Meditates"]
    assert out[0]["quote"] == "the ocean is my church"   # curly quotes normalised, kept
    assert out[0]["url"] == "http://x"
    assert out[1]["quote"] == ""                          # not in the content -> dropped


def test_save_merges_and_dedupes(monkeypatch, tmp_path):
    _use_tmp(monkeypatch, tmp_path)
    h1 = {"category": "travel", "habit": "Goes back to Tavarua every year", "quote": "", "try_it": ""}
    h2 = {"category": "hosting", "habit": "Cooks for friends on Sundays", "quote": "", "try_it": ""}
    assert habits.save_habits("Kelly Slater", "athlete", [h1], [{"title": "A", "url": "u1"}]) == (1, 0)
    assert habits.save_habits("Kelly Slater", "", [dict(h1), h2], [{"title": "A", "url": "u1"}]) == (1, 1)
    rec = json.loads((tmp_path / "habits" / "kelly_slater.json").read_text())
    assert rec["kind"] == "athlete" and len(rec["habits"]) == 2 and len(rec["sources"]) == 1
    assert [h["category"] for h in rec["habits"]] == ["travel", "hosting"]  # category order


def test_search_prefix_accents_and_filters(monkeypatch, tmp_path):
    _use_tmp(monkeypatch, tmp_path)
    habits.save_habits("Rosalía", "artist", [
        {"category": "hosting", "habit": "Hosts long flamenco dinners at home", "quote": "", "try_it": ""},
        {"category": "quirks", "habit": "Paints her nails before every show", "quote": "", "try_it": ""},
    ], [])
    habits.save_habits("Messi", "athlete", [
        {"category": "routine", "habit": "Naps after training", "quote": "", "try_it": ""},
    ], [])
    assert [r["person"] for r in habits.search(["host"])] == ["Rosalía"]      # prefix match
    assert len(habits.search(person="Rosalía")) == 2
    assert [r["habit"] for r in habits.search(kind="athlete")] == ["Naps after training"]
    assert habits.search(["dinner"], category="quirks") == []
    assert habits.search(["rosalia"])  # accent-insensitive
    md = habits.export_markdown().read_text()
    assert "## Hosting (1)" in md and "**Messi:** Naps after training" in md
