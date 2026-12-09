---
name: save-habits
description: Save the habits of an artist, athlete or anyone Sasha is reading about (daily routine, favorite travel spots, what they do for fun, how they host, quirks, food, fitness, work, mindset) into the habits library, from an interview, article, YouTube video or profile. Use when Sasha shares a link or text about a person and says "save this", "save their habits", "add to habits", "where do they like to travel", or when an artist/interview research session turns up a habit worth keeping. Also use to search the library ("what do people do for hosting", "show me Rosalía's habits").
---

# Save habits

The library is `habits.py` in this repo: one JSON per person in `habits/`, mirrored to
MongoDB (`habits` collection), `HABITS.md` regenerated on every save. Rules and design:
`.claude/rules/habits.md`.

## Saving from something Sasha is reading

Pick the first path that works:

1. **API key present** (`ANTHROPIC_API_KEY` in `.env`, i.e. on his Mac):
   `python3 habits.py from-url <link> [<link>...] --person "<Name>" --kind artist|athlete|founder|writer|other --title "<Publication, year>"`
   YouTube links are transcribed. Add `--bright-data` if a page is blocked.

2. **No API key (cloud session):** do the extraction yourself, with the same check.
   - Save each source: `python3 habits.py fetch <link> <scratch>/<slug>_<n>.txt --title "<Publication, year>"`.
     If Sasha pasted the text instead, write it to a file whose first two lines are
     `URL: <link or blank>` and `TITLE: <source name>`.
   - Read the file. Write a JSON array, each item
     `{"category", "habit", "quote", "source", "try_it"}`:
     - `category`: one of `python3 habits.py categories`
     - `habit`: one specific sentence (who/what/when/where)
     - `quote`: copied character-for-character from the file, or ""
     - `source`: exactly the TITLE line
     - `try_it`: how Sasha could borrow it, or ""
     Only what the source says about that person. Skip achievements and career facts.
   - `python3 habits.py import <json> --person "<Name>" --kind <kind> --source-file <file> [--source-file ...]`
     It drops quotes that are not in the files and prints what it kept.

3. **One habit, no source to save:**
   `python3 habits.py add "<habit>" --person "<Name>" --category <cat> [--source "..." --url ... --quote "..."]`

Use the person's name exactly as it already appears in `python3 habits.py people`, so
habits merge into the existing file instead of starting a second one.

Then tell Sasha what was saved: the habits, grouped by category, one line each.

## Searching

- `python3 habits.py search <words>`: ranked, prefix match, accent-insensitive
- `--category travel|hosting|...`, `--kind artist|athlete`, `--person "<Name>"`
- `python3 habits.py show "<Name>"` · `python3 habits.py random --category quirks -n 5`

## After saving

Commit `habits/` and `HABITS.md`. If MongoDB was not reachable (the save prints
"MongoDB mirror skipped"), tell Sasha to run `python3 habits.py sync-mongo` on his Mac.
