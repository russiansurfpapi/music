"""Habits library: how the people we research actually live.

Collects routines, travel spots, pastimes, hosting style and quirks for the
artists and athletes we research, and keeps them searchable for inspiration.

Storage: one JSON file per person in habits/ (committed, readable on GitHub),
mirrored to MongoDB (collection `habits`, the same cluster and database as
mongo_catalog.py) on every save — one document per habit. The JSON is the
origin; `sync-mongo` rebuilds the collection from it. A Mongo failure never
blocks a save. Local search loads the JSON into an in-memory SQLite
full-text index on each run, so it works offline.

Usage:
    python3 habits.py research "Rosalía" --kind artist        # web + YouTube -> habits
    python3 habits.py from-file kelly_slater_fitness.md --person "Kelly Slater" --kind athlete
    python3 habits.py from-url https://... https://youtu.be/... --person "Kali Uchis" --kind artist
    python3 habits.py add --person "Kelly Slater" --category travel "Goes back to Tavarua every year"
    python3 habits.py fetch https://... page.txt --title "GQ, 2024"   # save a page for import
    python3 habits.py search dinner party                     # full-text, ranked
    python3 habits.py search --category hosting
    python3 habits.py search morning --kind athlete
    python3 habits.py random --category quirks -n 5           # inspiration
    python3 habits.py show "Kelly Slater"
    python3 habits.py people
    python3 habits.py export                                  # rewrite HABITS.md
    python3 habits.py sync-mongo                              # push every habit to MongoDB
    python3 habits.py import raw.json --person "Messi" --kind athlete --source-file messi_fitness.md
        # habits extracted elsewhere (e.g. by Claude in a session): same quote check, same merge

discover_influences.py calls research_person() on every artist it researches,
unless it is run with --no-habits.
"""

import argparse
import json
import os
import random
import re
import sqlite3
import sys
import unicodedata
import urllib.request
from datetime import date
from pathlib import Path

HERE = Path(__file__).parent
HABITS_DIR = HERE / "habits"
EXPORT_PATH = HERE / "HABITS.md"

try:
    from dotenv import load_dotenv
    load_dotenv(HERE / ".env")
except ImportError:
    pass

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
# The only model that answered on this key in July 2026 (see
# .claude/sessions/completed/discover-influences-pipeline-2026-07-05.md).
HABITS_MODEL = os.getenv("HABITS_MODEL", "claude-haiku-4-5-20251001")

CATEGORIES = {
    "routine": "Daily routine: wake time, how the day is structured, rituals, sleep",
    "travel": "Favorite places to travel or go back to, and why",
    "fun": "Favorite things to do outside work: hobbies, pastimes, what they do for joy",
    "hosting": "How they host or gather people: dinners, parties, guests, rituals with friends",
    "quirks": "Quirky or unusual habits, superstitions, odd preferences",
    "food": "What and how they eat and drink",
    "fitness": "Training, movement, recovery",
    "work": "How they work and create: process, tools, environment",
    "mindset": "Rules they live by, how they handle pressure, criticism, setbacks",
}

MIRROR_TO_MONGO = os.getenv("HABITS_MONGO", "1") != "0"

KINDS = ("artist", "athlete", "founder", "writer", "other")


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------

def slugify(name: str) -> str:
    s = unicodedata.normalize("NFKD", name)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")


def person_path(person: str) -> Path:
    return HABITS_DIR / f"{slugify(person)}.json"


def _rel(p: Path) -> str:
    try:
        return str(p.relative_to(HERE))
    except ValueError:
        return str(p)


def load_person(person: str) -> dict:
    p = person_path(person)
    if p.exists():
        return json.loads(p.read_text())
    return {"person": person, "kind": "other", "sources": [], "habits": []}


def load_all() -> list:
    if not HABITS_DIR.exists():
        return []
    return [json.loads(p.read_text()) for p in sorted(HABITS_DIR.glob("*.json"))]


def _habit_key(h: dict) -> str:
    return re.sub(r"[^a-z0-9]", "", h.get("habit", "").lower())[:80]


def save_habits(person: str, kind: str, habits: list, sources: list) -> tuple:
    """Merge new habits into the person's file. Returns (added, skipped_dupes)."""
    HABITS_DIR.mkdir(exist_ok=True)
    record = load_person(person)
    record["person"] = person
    if kind:
        record["kind"] = kind
    seen = {_habit_key(h) for h in record["habits"]}
    added = 0
    for h in habits:
        k = _habit_key(h)
        if not k or k in seen:
            continue
        seen.add(k)
        h.setdefault("added", date.today().isoformat())
        record["habits"].append(h)
        added += 1
    known = {s.get("url") or s.get("title") for s in record["sources"]}
    for s in sources:
        if (s.get("url") or s.get("title")) not in known:
            record["sources"].append(s)
    record["habits"].sort(key=lambda h: (list(CATEGORIES).index(h["category"])
                                         if h["category"] in CATEGORIES else 99))
    person_path(person).write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n")
    if MIRROR_TO_MONGO:
        mirror_person(record)
    return added, len(habits) - added


# ---------------------------------------------------------------------------
# MongoDB mirror
# ---------------------------------------------------------------------------

_mongo_disabled = False


def _mongo_docs(record: dict) -> list:
    import hashlib
    slug = slugify(record["person"])
    return [{
        "_id": f"{slug}:{hashlib.md5(_habit_key(h).encode()).hexdigest()[:12]}",
        "person": record["person"],
        "person_slug": slug,
        "kind": record.get("kind", "other"),
        **{k: h.get(k, "") for k in ("category", "habit", "quote", "try_it",
                                     "source", "url", "added")},
    } for h in record["habits"]]


def habits_collection():
    import mongo_catalog
    col = mongo_catalog.get_db()["habits"]
    col.create_index("person_slug")
    col.create_index([("category", 1), ("kind", 1)])
    col.create_index([("habit", "text"), ("quote", "text"), ("try_it", "text"),
                      ("person", "text")], name="habits_text",
                     default_language="none")
    return col


def mirror_person(record: dict, col=None) -> bool:
    """Replace this person's documents in Mongo. Never raises."""
    global _mongo_disabled
    if _mongo_disabled:
        return False
    try:
        col = col if col is not None else habits_collection()
        col.delete_many({"person_slug": slugify(record["person"])})
        docs = _mongo_docs(record)
        if docs:
            col.insert_many(docs)
        return True
    except Exception as e:  # missing MONGODB_URI, network, auth...
        _mongo_disabled = True
        print(f"  MongoDB mirror skipped ({e}); run `habits.py sync-mongo` later",
              file=sys.stderr)
        return False


def sync_mongo(col=None) -> int:
    """Rebuild the collection from habits/*.json. Returns documents written."""
    col = col if col is not None else habits_collection()
    records = load_all()
    col.delete_many({"person_slug": {"$nin": [slugify(r["person"]) for r in records]}})
    n = 0
    for rec in records:
        col.delete_many({"person_slug": slugify(rec["person"])})
        docs = _mongo_docs(rec)
        if docs:
            col.insert_many(docs)
        n += len(docs)
    return n


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------

def _norm_ws(s: str) -> str:
    s = s.replace("’", "'").replace("‘", "'")
    s = s.replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", s).strip().lower()


def build_prompt(person: str, content: str) -> str:
    cats = "\n".join(f'- "{k}": {v}' for k, v in CATEGORIES.items())
    return f"""You are building a library of real-life habits of {person}, so a reader can borrow ideas for their own life. Below are articles, interviews and transcripts.

Extract every concrete, specific habit or preference of {person} that the content states. Most wanted: daily routine, favorite places to travel, favorite things to do, how they host people, quirky habits. Also capture food, fitness, work and mindset habits.

Categories:
{cats}

For each habit return:
- "category": one of the category keys above
- "habit": one plain sentence about what they do, specific (who, what, when, where). Not "values family" but "Cooks Sunday lunch for 12 relatives every week".
- "quote": a short VERBATIM excerpt from the content that supports it, copied exactly. Empty string if the support is spread out.
- "source": the title of the article or transcript it came from, as given in its "---" header
- "try_it": one short line on how a regular person could borrow this, or "" if it does not transfer

Rules:
- Only what the content says about {person}. No general knowledge, no guessing, no habits of other people.
- Skip vague traits, career facts and achievements. Habits and preferences only.
- One habit per item. Aim for as many as the content supports, up to 60.

Return ONLY a JSON array.

Content:
{content}"""


def _call_claude(prompt: str, max_tokens: int = 8000) -> str:
    if not ANTHROPIC_API_KEY:
        raise RuntimeError("ANTHROPIC_API_KEY not set in .env")
    body = json.dumps({
        "model": HABITS_MODEL,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": prompt}],
    }).encode()
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages", data=body,
        headers={"Content-Type": "application/json",
                 "x-api-key": ANTHROPIC_API_KEY.strip().strip('"'),
                 "anthropic-version": "2023-06-01"})
    with urllib.request.urlopen(req, timeout=180) as resp:
        data = json.loads(resp.read().decode())
    return "".join(b.get("text", "") for b in data.get("content", []))


def parse_json_array(text: str) -> list:
    """First balanced [...] in text (the model sometimes adds prose after it)."""
    start = text.find("[")
    if start == -1:
        return []
    depth, in_str, esc = 0, False, False
    for i in range(start, len(text)):
        c = text[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(text[start:i + 1])
                except json.JSONDecodeError:
                    return []
    return []


def clean_habits(raw: list, content: str, sources: list) -> list:
    """Keep well-formed habits; drop quotes that are not really in the content.

    A quote the model invented is worse than none, so every quote is checked
    against the source text (whitespace and curly quotes normalised).
    """
    haystack = _norm_ws(content)
    by_title = {s["title"]: s for s in sources}
    out = []
    for h in raw:
        if not isinstance(h, dict):
            continue
        cat = str(h.get("category", "")).strip().lower()
        text = str(h.get("habit", "")).strip()
        if cat not in CATEGORIES or not text:
            continue
        quote = str(h.get("quote", "")).strip().strip('"')
        if quote and _norm_ws(quote) not in haystack:
            quote = ""
        src_title = str(h.get("source", "")).strip()
        src = by_title.get(src_title) or next(
            (s for t, s in by_title.items() if src_title and src_title.lower() in t.lower()), None)
        out.append({
            "category": cat,
            "habit": text,
            "quote": quote,
            "try_it": str(h.get("try_it", "")).strip(),
            "source": (src or {}).get("title", src_title),
            "url": (src or {}).get("url", ""),
        })
    return out


def extract_habits(person: str, docs: list, char_budget: int = 60000) -> list:
    """docs: [{"title", "url", "text"}]. Returns cleaned habits."""
    docs = [d for d in docs if d.get("text")]
    if not docs:
        return []
    per_doc = max(3000, char_budget // len(docs))
    parts = [f"--- {d['title']} ({d.get('url') or 'local file'}) ---\n{d['text'][:per_doc]}"
             for d in docs]
    content = "\n\n".join(parts)[:char_budget]
    raw = parse_json_array(_call_claude(build_prompt(person, content)))
    return clean_habits(raw, content, docs)


def read_source_file(path) -> dict:
    """A local source. Saved web pages may start with "URL: ..." and
    "TITLE: ..." lines; those become the habit's link and source name."""
    p = Path(path)
    text = p.read_text()
    doc = {"title": p.name, "url": "", "text": text}
    lines = text.split("\n", 2)
    if lines[0].startswith("URL: "):
        doc["url"] = lines[0][5:].strip()
        if len(lines) > 1 and lines[1].startswith("TITLE: "):
            doc["title"] = lines[1][7:].strip() or p.name
    return doc


# ---------------------------------------------------------------------------
# Research (web + YouTube), reusing discover_influences' fetchers
# ---------------------------------------------------------------------------

HABIT_QUERIES = [
    '"{p}" daily routine OR "typical day" OR "morning routine"',
    '"{p}" favorite places travel OR vacation OR "favorite city"',
    '"{p}" hobbies OR "in my free time" OR "day off" OR "for fun"',
    '"{p}" hosts dinner OR party OR "at home with" OR "dinner guests"',
    '"{p}" quirks OR habits OR superstition OR ritual',
    '"{p}" profile interview "at home" OR "spent a day with"',
]


def search_habit_sources(person: str) -> tuple:
    import discover_influences as di
    articles, videos, seen, seen_vid = [], [], set(), set()
    for q in HABIT_QUERIES:
        for r in di.serp_search(q.format(p=person), max_results=8):
            link = r.get("link", "")
            m = re.search(r"(?:v=|youtu\.be/)([A-Za-z0-9_-]{11})", link)
            if m:
                if m.group(1) not in seen_vid:
                    seen_vid.add(m.group(1))
                    videos.append({"id": m.group(1), "url": link, "title": r.get("title", "")})
            elif link and link not in seen:
                seen.add(link)
                articles.append({"url": link, "title": r.get("title", ""),
                                 "snippet": r.get("snippet", "")})
    return articles[:15], videos[:4]


def research_person(person: str, kind: str = "artist", extra_docs=None,
                    use_bright_data: bool = False, use_deepgram: bool = False,
                    youtube: bool = True) -> int:
    """Search, read and extract habits for one person. Returns habits added.

    extra_docs: content already fetched by the caller (e.g. the influence
    articles and transcripts), so it is read again for habits at no cost.
    """
    import discover_influences as di
    print(f"\nResearching {person}'s habits...")
    articles, videos = search_habit_sources(person)
    print(f"  {len(articles)} articles, {len(videos)} videos found")
    docs = list(extra_docs or [])
    have = {d.get("url") for d in docs}
    for a in articles:
        if a["url"] in have:
            continue
        a["text"] = di.fetch_article_text(a["url"], use_bright_data=use_bright_data)
        print(f"    {a['title'][:55]:<58} {len(a['text']) if a['text'] else 'FAILED'}")
        if a["text"]:
            docs.append(a)
    if youtube:
        for v in videos:
            text = di.extract_youtube_transcript(v["id"], use_deepgram=use_deepgram)
            print(f"    [yt] {v['title'][:50]:<53} {len(text) if text else 'NO CAPTIONS'}")
            if text:
                docs.append({"title": v["title"], "url": v["url"], "text": text})
    if not docs:
        print("  nothing readable found")
        return 0
    habits = extract_habits(person, docs)
    sources = [{"title": d["title"], "url": d.get("url", "")} for d in docs]
    added, dupes = save_habits(person, kind, habits, sources)
    print(f"  {added} habits saved to {_rel(person_path(person))}"
          + (f" ({dupes} already known)" if dupes else ""))
    return added


def fetch_doc(url: str, title: str = "", use_bright_data: bool = False,
              use_deepgram: bool = False) -> dict:
    """One link -> {"title", "url", "text"}. YouTube links give a transcript."""
    import discover_influences as di
    m = re.search(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{11})", url)
    if m:
        text = di.extract_youtube_transcript(m.group(1), use_deepgram=use_deepgram)
    else:
        text = di.fetch_article_text(url, use_bright_data=use_bright_data)
    return {"title": title or _page_title(url), "url": url, "text": text or ""}


def _page_title(url: str) -> str:
    host = re.sub(r"^www\.", "", re.sub(r"^https?://", "", url).split("/")[0])
    return host or url


def from_urls(person: str, kind: str, urls: list, title: str = "",
              use_bright_data: bool = False, use_deepgram: bool = False) -> int:
    docs = []
    for u in urls:
        d = fetch_doc(u, title if len(urls) == 1 else "", use_bright_data, use_deepgram)
        print(f"  {u[:70]:<72} {len(d['text']) if d['text'] else 'FAILED'}")
        if d["text"]:
            docs.append(d)
    if not docs:
        print("Nothing readable. Try --bright-data, or save the page text and use from-file.")
        return 0
    found = extract_habits(person, docs)
    added, dupes = save_habits(person, kind, found,
                               [{"title": d["title"], "url": d["url"]} for d in docs])
    print(f"{added} habits saved to {_rel(person_path(person))}"
          + (f" ({dupes} already known)" if dupes else ""))
    return added


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------

def build_index() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE VIRTUAL TABLE h USING fts5(person, kind, category, habit, quote, "
                 "try_it, source, url UNINDEXED, tokenize='unicode61 remove_diacritics 2')")
    for rec in load_all():
        for x in rec["habits"]:
            conn.execute("INSERT INTO h VALUES (?,?,?,?,?,?,?,?)",
                         (rec["person"], rec.get("kind", ""), x["category"], x["habit"],
                          x.get("quote", ""), x.get("try_it", ""), x.get("source", ""),
                          x.get("url", "")))
    return conn


def _fts_query(words: list) -> str:
    # Prefix-match every word so "host" finds "hosting" and "hosts".
    toks = [re.sub(r'[^\w]', "", w) for w in words]
    return " ".join(f'"{t}"*' for t in toks if t)


def search(words=(), category=None, kind=None, person=None, limit=30) -> list:
    conn = build_index()
    where, args = [], []
    if words:
        where.append("h MATCH ?")
        args.append(_fts_query(list(words)))
    for col, val in (("category", category), ("kind", kind)):
        if val:
            where.append(f"{col} = ?")
            args.append(val)
    if person:
        where.append("person LIKE ?")
        args.append(f"%{person}%")
    sql = "SELECT person, kind, category, habit, quote, try_it, source, url FROM h"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY " + ("rank" if words else "person, category") + " LIMIT ?"
    args.append(limit)
    cols = ("person", "kind", "category", "habit", "quote", "try_it", "source", "url")
    return [dict(zip(cols, r)) for r in conn.execute(sql, args)]


def print_habits(rows: list, show_person: bool = True) -> None:
    if not rows:
        print("No habits match.")
        return
    for r in rows:
        who = f"{r['person']} · " if show_person else ""
        print(f"\n[{r['category']}] {who}{r['habit']}")
        if r.get("quote"):
            print(f'    "{r["quote"]}"')
        if r.get("try_it"):
            print(f"    → try: {r['try_it']}")
        if r.get("source"):
            print(f"    — {r['source']}" + (f" ({r['url']})" if r.get("url") else ""))


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

def export_markdown() -> Path:
    records = load_all()
    total = sum(len(r["habits"]) for r in records)
    lines = [
        "# Habits library",
        "",
        f"{total} habits from {len(records)} people, grouped by category. "
        "Generated by `python3 habits.py export` from `habits/*.json`; edit those, not this file.",
        "Search from the command line: `python3 habits.py search <words>`.",
        "",
    ]
    for cat, desc in CATEGORIES.items():
        rows = [(r["person"], h) for r in records for h in r["habits"] if h["category"] == cat]
        if not rows:
            continue
        lines += [f"## {cat.capitalize()} ({len(rows)})", "", f"*{desc}*", ""]
        for person, h in sorted(rows, key=lambda x: x[0]):
            src = f"[{h['source']}]({h['url']})" if h.get("url") else h.get("source", "")
            lines.append(f"- **{person}:** {h['habit']}" + (f" — {src}" if src else ""))
            if h.get("quote"):
                lines.append(f'  > "{h["quote"]}"')
            if h.get("try_it"):
                lines.append(f"  - *Try:* {h['try_it']}")
        lines.append("")
    EXPORT_PATH.write_text("\n".join(lines))
    return EXPORT_PATH


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description="Habits library: research, search, browse")
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("research", help="Find and extract a person's habits from the web")
    r.add_argument("person")
    r.add_argument("--kind", choices=KINDS, default="artist")
    r.add_argument("--no-youtube", action="store_true")
    r.add_argument("--deepgram", action="store_true")
    r.add_argument("--bright-data", action="store_true")

    f = sub.add_parser("from-file", help="Extract habits from a local text/markdown file")
    f.add_argument("path")
    f.add_argument("--person", required=True)
    f.add_argument("--kind", choices=KINDS, default="other")

    u = sub.add_parser("from-url", help="Extract habits from article or YouTube links")
    u.add_argument("urls", nargs="+")
    u.add_argument("--person", required=True)
    u.add_argument("--kind", choices=KINDS, default="artist")
    u.add_argument("--title", default="", help="Source name, e.g. 'GQ, 2024' (one link only)")
    u.add_argument("--bright-data", action="store_true")
    u.add_argument("--deepgram", action="store_true")

    ad = sub.add_parser("add", help="Save one habit by hand")
    ad.add_argument("habit")
    ad.add_argument("--person", required=True)
    ad.add_argument("--category", choices=list(CATEGORIES), required=True)
    ad.add_argument("--kind", choices=KINDS, default="")
    ad.add_argument("--quote", default="")
    ad.add_argument("--source", default="")
    ad.add_argument("--url", default="")
    ad.add_argument("--try-it", default="")

    fe = sub.add_parser("fetch", help="Save a page or YouTube transcript as text for import")
    fe.add_argument("url")
    fe.add_argument("out")
    fe.add_argument("--title", default="")
    fe.add_argument("--bright-data", action="store_true")

    s = sub.add_parser("search", help="Full-text search (prefix match on every word)")
    s.add_argument("words", nargs="*")
    s.add_argument("--category", choices=list(CATEGORIES))
    s.add_argument("--kind", choices=KINDS)
    s.add_argument("--person")
    s.add_argument("-n", type=int, default=30)

    rn = sub.add_parser("random", help="Random habits for inspiration")
    rn.add_argument("--category", choices=list(CATEGORIES))
    rn.add_argument("--kind", choices=KINDS)
    rn.add_argument("-n", type=int, default=5)

    sh = sub.add_parser("show", help="Every habit of one person")
    sh.add_argument("person")

    im = sub.add_parser("import", help="Add a JSON array of habits extracted elsewhere")
    im.add_argument("json_path")
    im.add_argument("--person", required=True)
    im.add_argument("--kind", choices=KINDS, default="other")
    im.add_argument("--source-file", action="append", required=True,
                    help="File(s) the habits came from; quotes not found in them are dropped")

    sub.add_parser("people", help="Who is in the library")
    sub.add_parser("export", help="Rewrite HABITS.md")
    sub.add_parser("sync-mongo", help="Rebuild the MongoDB habits collection from habits/")
    sub.add_parser("categories", help="List categories")

    a = ap.parse_args()

    if a.cmd == "research":
        research_person(a.person, a.kind, use_bright_data=a.bright_data,
                        use_deepgram=a.deepgram, youtube=not a.no_youtube)
        export_markdown()
    elif a.cmd == "from-file":
        p = Path(a.path)
        habits = extract_habits(a.person, [{"title": p.name, "url": "", "text": p.read_text()}])
        added, dupes = save_habits(a.person, a.kind, habits, [{"title": p.name, "url": ""}])
        print(f"{added} habits saved to {_rel(person_path(a.person))}"
              + (f" ({dupes} already known)" if dupes else ""))
        export_markdown()
    elif a.cmd == "from-url":
        from_urls(a.person, a.kind, a.urls, a.title, a.bright_data, a.deepgram)
        export_markdown()
    elif a.cmd == "add":
        h = {"category": a.category, "habit": a.habit.strip(), "quote": a.quote.strip(),
             "try_it": a.try_it.strip(), "source": a.source.strip(), "url": a.url.strip()}
        src = [{"title": h["source"], "url": h["url"]}] if (h["source"] or h["url"]) else []
        added, _ = save_habits(a.person, a.kind or load_person(a.person).get("kind", "other"),
                               [h], src)
        print("Saved." if added else "Already in the library.")
        export_markdown()
    elif a.cmd == "fetch":
        d = fetch_doc(a.url, a.title, a.bright_data)
        if not d["text"]:
            sys.exit(f"FAILED {a.url} (try --bright-data)")
        Path(a.out).write_text(f"URL: {d['url']}\nTITLE: {d['title']}\n{d['text']}")
        print(f"{len(d['text'])} chars -> {a.out}")
    elif a.cmd == "import":
        docs = [read_source_file(f) for f in a.source_file]
        content = "\n\n".join(d["text"] for d in docs)
        raw = json.loads(Path(a.json_path).read_text())
        habits = clean_habits(raw, content, docs)
        for h in habits:  # sub-source names inside a file are kept; link the file
            h["source"] = h["source"] or docs[0]["title"]
            if not h["url"] and len(docs) == 1:
                h["url"] = docs[0]["url"]
        dropped_quotes = sum(1 for r, h in zip(
            [r for r in raw if isinstance(r, dict) and r.get("category") in CATEGORIES
             and r.get("habit")], habits) if r.get("quote") and not h["quote"])
        added, dupes = save_habits(a.person, a.kind, habits,
                                   [{"title": d["title"], "url": d["url"]} for d in docs])
        print(f"{a.person}: {added} added, {dupes} duplicate, "
              f"{len(raw) - len(habits)} rejected, {dropped_quotes} quotes not in source removed")
        export_markdown()
    elif a.cmd == "search":
        print_habits(search(a.words, a.category, a.kind, a.person, a.n))
    elif a.cmd == "random":
        rows = search(category=a.category, kind=a.kind, limit=100000)
        print_habits(random.sample(rows, min(a.n, len(rows))))
    elif a.cmd == "show":
        rows = search(person=a.person, limit=100000)
        if rows:
            print(f"{rows[0]['person']} ({rows[0]['kind']}) — {len(rows)} habits")
        print_habits(rows, show_person=False)
    elif a.cmd == "people":
        for rec in load_all():
            counts = {}
            for h in rec["habits"]:
                counts[h["category"]] = counts.get(h["category"], 0) + 1
            summary = ", ".join(f"{k} {v}" for k, v in counts.items())
            print(f"{rec['person']:<24} {rec.get('kind', ''):<8} {len(rec['habits']):>3}  {summary}")
    elif a.cmd == "sync-mongo":
        print(f"{sync_mongo()} habits written to MongoDB collection 'habits'")
    elif a.cmd == "export":
        print(f"Wrote {export_markdown().relative_to(HERE)}")
    elif a.cmd == "categories":
        for k, v in CATEGORIES.items():
            print(f"{k:<9} {v}")


if __name__ == "__main__":
    main()
