# Habits library (`habits.py`, Dec 2026)

How the people we research live: daily routine, favorite travel spots, what they do
for fun, how they host, quirks, plus food / fitness / work / mindset. Built so Sasha
can search it for ideas for his own life.

```bash
python3 habits.py research "Rosalía" --kind artist     # SerpAPI + articles + YouTube -> Claude
python3 habits.py search dinner party                  # ranked full-text, prefix match
python3 habits.py search --category hosting --kind athlete
python3 habits.py random --category quirks -n 5
python3 habits.py from-url <link> --person "Kali Uchis"     # an interview you liked
python3 habits.py add "..." --person X --category travel   # one habit by hand
python3 habits.py show "Kelly Slater" · people · export · sync-mongo
```

- **`discover_influences.py` runs it on every artist** (step 4b) and reuses the
  influence articles and transcripts it already fetched; `--no-habits` skips it.
  A habits failure never stops the playlist.
- **Storage is `habits/<slug>.json`, committed.** No database file: `search`
  loads every JSON into an in-memory SQLite FTS5 index each run (diacritics
  removed, so "rosalia" finds Rosalía). `HABITS.md` is regenerated after every
  write — edit the JSON, not the markdown.
- **Every quote is checked against the text it came from** (`clean_habits`).
  A quote the model can't point to is blanked, the habit kept. `import`
  applies the same check to habits extracted outside the API (`--source-file`).
- Merging dedupes on the habit sentence, so re-researching a person only adds new habits.
- Model: `HABITS_MODEL` env, default Haiku 4.5 (the only model that answered on
  this key in July 2026). Content budget 60k chars per person.
- Tests: `tests/test_habits.py` (no network).
- **Saving while reading:** skill `.claude/skills/save-habits`. Without an API key
  (cloud sessions) Claude extracts itself: `fetch` the page → JSON → `import`, which
  runs the same quote check against the saved page.
