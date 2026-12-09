# SwaggerCraft Forum Archive

Personal archive of `https://swaggercraft.forumotion.com/` (old SwaggerCraft
Minecraft server forum, last activity Oct 2012) into a SQLite database, plus a
read-only web UI (both local Python server and static GitHub Pages site) with
deep full-text search, generated user profiles and lightweight analytics.

**Live site:** https://refvgee.github.io/swaggercraft-archive/

## Files

- `swaggercraft.db` – the raw archive, **never modified after scraping** (tables below)
- `swaggercraft_profiles.db` – derived data: AI-written user profiles for **all 292 members**
  + analytics tables + title/profile search indexes (regenerable any time via `merge_profiles.py`;
  stop the server first — it holds the file open)
- `app.py` – the local web UI (Python stdlib only). Start with
  `python -u app.py --port 8765`, open **http://127.0.0.1:8765**
- `build_site.py` + `web/` – builds the self-contained static website (`dist/`) deployed
  automatically to GitHub Pages via `.github/workflows/pages.yml`
- `check_media.py` + `media_status.json` + `media/img/` – audits external image/video liveness
  (filtering out 1×1 pixels and host error banners) and mirrors the 201 surviving 2012 images
  locally so the Media gallery (`#/media`) and thread views don't suffer further link rot
- `profiles_out/*.json` – the AI-written profile texts (input to the merge)
- `merge_profiles.py` – rebuilds `swaggercraft_profiles.db` from the archive + those JSONs
- `scrape_forum.py` – the crawler (Python stdlib only, no installs needed)
- `swaggercraft.log` / `swaggercraft_summary.json` – crawl log & result stats
- `groups.json`, `corpus/`, `digest/`, `batches.json` – supporting data for profiles

## The web UI

Strictly read-only: both databases are opened `mode=ro`, every route is a GET,
there is no write path at all. Pages:

- `/` – overview + search box
- `/search` – deep search, 7 modes:
  **Everything** (titles + bodies + usernames + profiles), **all post bodies**,
  **titles only** (the original site could only do this), **titles + first posts**,
  **usernames**, **generated profiles**, **regex** over everything.
  Filters combine with any mode: forum, username, month, from/to date range,
  restrict to one thread (`tid`), sort by relevance/newest/oldest.
  FTS syntax works: `"exact phrase"`, `AND`/`NOT`, `prefix*`. Hits are snippet-highlighted.
- `/t/<id>` – whole thread on one page; `?hl=<post_id>` lands on one post,
  `?hlq=word` highlights a word inside the thread (the site-wide `?q=` filter does too)
- `/u/<name>` – user profile page: harvested forum data, AI-written profile (all 292 users,
  incl. the composite portrait of the anonymous `Guest` bucket; deep multi-paragraph bios for
  the ~110 users with substantive posting histories, compact ones for the 1–3-post tail),
  activity sparkline,
  quote rivals, co-posters, all their posts (newest first, inline filter box)
- `/users` – sortable/filterable member index (by posts, A-Z, join date, last active,
  threads started; group filter; text filter)
- `/forums`, `/f/<id>` – forum indexes
- `/browse` – calendar browse: click any month bar or day to list that period's activity
- `/stats` – monthly/forum bar charts (clickable → filtered browse), top posters, hottest
  threads, most-edited posts, rivalry graph (mutual quotes), co-posters, most-quoted/
  heaviest-quoters, link domains, word tag cloud (click a word → full-text search it)
- `/random` – random thread; `/about` – method notes (what is raw vs. AI-generated)

## How to re-run / extend

```powershell
cd "C:\Users\Bac\Documents\Default Project\swaggercraft-archive"

# full crawl (resumable — already-fetched pages are skipped automatically)
python -u scrape_forum.py
```

Four forums (`f7-forum`, `f12-forum`, `f13-forum`, `f14-forum`) are **login-only**:
they exist on the server but hide their contents from guests, and registration on
the live site no longer works — so their threads are permanently unrecoverable.
They are recorded in the `forums` table with `visible_to_guests = 0`; everything
guest-visible is archived. (The archive holds 6,491 posts vs. the footer's claimed
8,791 — the difference is those hidden boards plus deleted content.)

## Schema

| table | notes |
|---|---|
| `forums` | id, slug, name, url, visible_to_guests |
| `topics` | id, forum_id, title, starter, listed_replies/views, last_post_at/pid, url |
| `posts` | **id = the forum's own global post id**, topic_id, ordinal (position in topic), author, group_id, color, posted_at (ISO), posted_raw, edited_note, edited_by / edited_at / edit_times (edit history line), body_html (original BBCode-rendered HTML), body_text (plain text; image-only posts store `[image] <urls>`), url (deep link `#pid`) |
| `users` | username (key), color, group_id, join_date, location, posts_snapshot — harvested from the poster sidebar on each post page (the memberlist itself is login-only) |
| `pages` | crawl bookkeeping: every URL fetched + HTTP status (makes reruns resumable) |
| `posts_fts` | FTS5 full-text index over `posts.body_text` |

Notes:

* Post ids are the forum's real ids, so a URL like `https://swaggercraft.forumotion.com/t1776-...#9130`
  maps directly to `posts.id = 9130`.
* Forumotion injects "Sponsored content" `<tr>` ad rows into topic pages; those are
  discarded (they were rendered with post id 0).
* Dates are stored as the forum displayed them (the forum's own timezone), as ISO text.
* Images inside posts are kept as URLs in `body_html`; many imgur/servimg links from 2012
  are probably dead by now.

## Derived database (`swaggercraft_profiles.db`, rebuilt by `merge_profiles.py`)

| table | notes |
|---|---|
| `user_profiles` | one row per member (292): harvested stats (post count, first/last seen, join date, group, color, location, posts-snapshot) merged with the AI-written profile (role, summary, personality, positions, faction, real-life facts, reputation, notable quote + its post id) — every user is now profiled; `source_file` records which batch file each profile came from |
| `profile_fts` / `topics_fts` | FTS5 indexes over the generated profiles and thread titles (the archive DB's `posts_fts` covers post bodies) |
| `quote_edges(quoted, quoter, n)` | every "X wrote:" in every post — who quotes whom, how often (feuds, cliques, echo chambers) |
| `co_posters(a, b, n)` | users who keep posting in the same threads (n = shared threads) |
| `user_months` / `forum_months` / `months` | activity per user-month / forum-month / month |
| `domains` | every external link/img host that appeared in posts |
| `top_words` | most frequent words corpus-wide (stopwords removed) |
| `main_meta` | build timestamp etc. |

All of these power `/stats`, `/browse`, the rivalry lists on user pages, and the word tag cloud.

## Handy queries

```sql
-- full-text search
SELECT p.topic_id, t.title, p.author, p.posted_at,
       snippet(posts_fts, 0, '[', ']', '...', 40)
FROM posts_fts
JOIN posts p ON p.id = posts_fts.rowid
JOIN topics t ON t.id = p.topic_id
WHERE posts_fts MATCH 'candib raided'
ORDER BY p.posted_at;

-- one thread as readable text
SELECT ordinal, author, posted_at, body_text FROM posts
WHERE topic_id = 1776 ORDER BY ordinal;

-- everything a person wrote
SELECT t.title, p.posted_at, substr(p.body_text,1,200)
FROM posts p JOIN topics t ON t.id = p.topic_id
WHERE lower(p.author) = 'virtualpixels'
ORDER BY p.posted_at;

-- activity by month
SELECT strftime('%Y-%m', posted_at) AS month, COUNT(*)
FROM posts GROUP BY month ORDER BY month;
```

Open with: `python -c "import sqlite3; sqlite3.connect('swaggercraft.db').close()"`
or any SQLite GUI (e.g. DB Browser for SQLite).
