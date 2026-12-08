#!/usr/bin/env python3
"""Archive the SwaggerCraft Forumotion forum into a SQLite database.

Stdlib-only (urllib + sqlite3 + threads).  Run with:

    python scrape_forum.py            # full crawl
    python scrape_forum.py --test     # small smoke test (forum f15 only)

Resumable: already-fetched URLs are recorded in the `pages` table and
skipped on re-run.  Use --cookie "phpbb2mysql_..." to crawl login-only
forums as a registered member (get the cookie from a logged-in browser).
"""
import argparse
import html
import json
import os
import re
import random
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from urllib.error import HTTPError
from urllib.request import Request, urlopen

BASE = "https://swaggercraft.forumotion.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36 SwaggerCraftArchive/1.0")

MIN_INTERVAL = 0.5          # polite global rate limit (s between request starts)
COOKIES = ""

db_lock = threading.RLock()
lock = threading.Lock()
rate = {"next": 0.0}
stats = {"pages": 0, "posts": 0, "t0": time.monotonic()}
done_urls = set()
log_f = None
conn = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS forums(
  id INTEGER PRIMARY KEY, slug TEXT, name TEXT, url TEXT,
  visible_to_guests INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS topics(
  id INTEGER PRIMARY KEY, forum_id INTEGER, slug TEXT, title TEXT, starter TEXT,
  listed_replies INTEGER, listed_views INTEGER,
  last_post_at TEXT, last_post_pid INTEGER, url TEXT
);
CREATE TABLE IF NOT EXISTS posts(
  id INTEGER PRIMARY KEY,          -- global post id (phpBB-style)
  topic_id INTEGER NOT NULL,
  ordinal INTEGER,                 -- 1-based position inside the topic
  author TEXT, group_id INTEGER, color TEXT,
  posted_at TEXT,                  -- ISO from forum's own clock display
  posted_raw TEXT,
  edited_note TEXT,
  edited_by TEXT,
  edited_at TEXT,
  edit_times INTEGER,
  body_html TEXT,
  body_text TEXT,
  url TEXT
);CREATE TABLE IF NOT EXISTS users(
  name TEXT PRIMARY KEY, color TEXT, group_id INTEGER,
  join_date TEXT, location TEXT, posts_snapshot INTEGER
);
CREATE TABLE IF NOT EXISTS pages(
  url TEXT PRIMARY KEY, kind TEXT, status INTEGER, fetched_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_posts_topic ON posts(topic_id, ordinal);
CREATE INDEX IF NOT EXISTS idx_topics_forum ON topics(forum_id);
"""


def log(msg):
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
    print(line, flush=True)
    with lock:
        if log_f:
            log_f.write(line + "\n")
            log_f.flush()


def claim(url):
    with lock:
        if url in done_urls:
            return False
        done_urls.add(url)
        return True


def mark(url, kind, status):
    with db_lock:
        conn.execute("INSERT OR REPLACE INTO pages VALUES(?,?,?,?)",
                     (url, kind, status, datetime.now().isoformat(timespec="seconds")))
        conn.commit()


def fetch(url):
    """Return (status, text, final_url).  status 0 = gave up after retries.
    611 = redirected to a login page (content exists but needs an account)."""
    for attempt in range(4):
        with lock:
            now = time.monotonic()
            start = max(rate["next"], now)
            rate["next"] = start + MIN_INTERVAL + random.uniform(0, 0.15)
        wait = start - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            headers = {"User-Agent": UA, "Accept": "*/*"}
            if COOKIES:
                headers["Cookie"] = COOKIES
            with urlopen(Request(url, headers=headers), timeout=60) as r:
                final = getattr(r, "url", url)
                body = r.read().decode("utf-8", "replace")
                if "/login?" in final:
                    return 611, "", final
                return r.status, body, final
        except HTTPError as e:
            if e.code in (404, 410):
                return e.code, "", url
            time.sleep(1.5 * (attempt + 1))
        except Exception:
            time.sleep(1.5 * (attempt + 1))
    return 0, "", url


TAG_RE = re.compile(r"<[^>]+>")


def strip_tags(s):
    s = re.sub(r"(?is)<br\s*/?>", "\n", s)
    s = TAG_RE.sub("", s)
    s = html.unescape(s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return "\n".join(line.strip() for line in s.split("\n")).strip()


def parse_date(s):
    s = s.strip()
    for fmt in ("%a %b %d, %Y %I:%M %p", "%a %b %d, %Y %H:%M"):
        try:
            return datetime.strptime(s, fmt).isoformat(timespec="seconds")
        except ValueError:
            pass
    return None


# ---------------------------------------------------------------- forum listings

def process_forum(fid, slug, name):
    url = "%s/f%d-%s" % (BASE, fid, slug)
    pending = [url]
    topic_rows = []
    while pending:
        u = pending.pop(0)
        if not claim(u):
            continue
        st, text, final = fetch(u)
        mark(u, "forum", st)
        with lock:
            stats["pages"] += 1
        if st != 200:
            continue
        for row in text.split("<tr>"):
            if 'class="topictitle"' not in row:
                continue
            mt = re.search(r'<a class="topictitle" href="(/t(\d+)(?:p\d+)?-([^"]*))">'
                           r"([\s\S]*?)</a>", row)
            if not mt:
                continue
            tid, thref, title = int(mt.group(2)), mt.group(1), strip_tags(mt.group(4))
            nums = re.findall(r'<span class="postdetails">(\d[\d,]*)</span>', row)
            replies = int(nums[0].replace(",", "")) if nums else None
            views = int(nums[1].replace(",", "")) if len(nums) > 1 else None
            last_at = last_pid = None
            lm = re.search(r"postdetails\">([A-Z][a-z]{2} [A-Z][a-z]{2} \d{1,2}, "
                           r"\d{4}[\d:]+ [ap]m)<br", row)
            if lm:
                last_at = parse_date(lm.group(1)) or lm.group(1)
            pm = re.search(r'href="/t\d+[^"]*#(\d+)"', row)
            if pm:
                last_pid = int(pm.group(1))
            starter = None
            sm = re.search(r'<span class="name">([\s\S]{0,400}?)</td>', row)
            if sm:
                starter = strip_tags(sm.group(1)) or None
            topic_rows.append((tid, fid, mt.group(3), title, starter, replies, views,
                               last_at, last_pid, BASE + thref))
        # pagination: use the full hrefs the page itself advertises
        for href in re.findall(r'href="(/f%dp\d+-[^"]*)"' % fid, text):
            u2 = BASE + href
            if u2 not in done_urls:
                pending.append(u2)
    if topic_rows:
        with db_lock:
            conn.executemany(
                "INSERT OR REPLACE INTO topics VALUES(?,?,?,?,?,?,?,?,?,?)", topic_rows)
            conn.commit()
    log("forum f%d (%s): %d topics" % (fid, name, len(topic_rows)))
    return len(topic_rows)


# ---------------------------------------------------------------- topic pages

def extract_author(prof):
    """Poster name/color/group from the left profile cell of a post row."""
    color = None
    span_gid = None
    span = re.search(r"<span[^>]*usr_grp_clr[^>]*>", prof)
    if span:
        span_tag = span.group(0)
        gm = re.search(r'class="group-(\d+)', span_tag)
        if gm:
            span_gid = int(gm.group(1))
        cm = re.search(r"color:(#[0-9A-Fa-f]{6})", span_tag)
        color = cm.group(1) if cm else None
        nm = re.search(r"<strong>([\s\S]{0,160}?)</strong>",
                       prof[span.end():span.end() + 300])
        if nm:
            name = strip_tags(nm.group(1)).strip()
            if name:
                return name[:80], color, span_gid
    for nm in re.finditer(r"<strong>([\s\S]{0,160}?)</strong>", prof):
        cand = strip_tags(nm.group(1)).strip()
        if cand and "\n" not in cand and len(cand) <= 40:
            return cand[:80], color, span_gid
    av = re.search(r'<img[^>]*alt="([^"]{2,40})"[^>]*style="max-width', prof)
    if av:
        return html.unescape(av.group(1)).strip()[:80], color, span_gid
    txt = strip_tags(prof)
    if txt:
        return txt.split("\n")[0][:80], color, span_gid
    return None, color, span_gid


def process_topic(job):
    tid, seed_url = job
    m = re.search(r'/t%d(?:p\d+)?-([^"?]*)' % tid, seed_url)
    slug = m.group(1) if m else "x"
    pending = [(0, seed_url)]
    n_posts = 0
    while pending:
        offset, u = pending.pop(0)
        if not claim(u):
            continue
        st, text, final = fetch(u)
        mark(u, "topic", st)
        with lock:
            stats["pages"] += 1
        if st != 200:
            continue

        # each post = one content row `<tr class="post post--{pid} ..." id="p{pid}">`
        # (plus a separate footer row that only carries `post--{pid}`);
        # injected ad rows are real HTML posts with pid 0 -> dropped later.
        parts = re.split(
            r'<tr class="post post--\d+([^"]*)"[^>]*\bid="p(\d+)"', text)
        # parts: [pre, cls1, pid1, chunk1, cls2, pid2, chunk2, ...]
        chunk_rows = []
        j = 0
        while j + 3 < len(parts):
            cls = parts[j + 1]
            pid = int(parts[j + 2])
            chunk = parts[j + 3]

            gi = re.search(r"post-group-(\d+)", cls)

            cell_start = chunk.find('<td class="row1" valign="top" width="100%')
            prof = chunk[:cell_start] if cell_start > 0 else chunk[:2500]
            author, color, span_gid = extract_author(prof)
            group_id = int(gi.group(1)) if gi else span_gid

            posted_raw = None
            dm = re.search(r"minitime\.png[^>]*/>\s*([^<]+)</span>", chunk)
            if dm:
                posted_raw = dm.group(1).strip()
            posted_at = parse_date(posted_raw) if posted_raw else None

            edited = None
            em = re.search(r"This post has been edited[^<]*", chunk)
            if em:
                edited = html.unescape(em.group(0)).strip()
            edited_by = edited_at = None
            edit_times = None
            xm = re.search(r"Last edited by ([^<]*?) on ([A-Z][a-z]{2,3} [A-Z][a-z]{2,3}"
                           r"\s*\d{1,2},?\s*\d{4}[\d:]*[^<]*?);?\s*edited (\d+) time",
                           chunk)
            if xm:
                edited_by = html.unescape(xm.group(1)).strip()[:80]
                edited_at = parse_date(xm.group(2)) or xm.group(2).strip()
                edit_times = int(xm.group(3))

            body_html = body_text = None
            bm = re.search(r'<div class="postbody">(?:\s*<div>)?([\s\S]*?)'
                           r'<div class="clear"></div></div>', chunk)
            if bm:
                body_html = bm.group(1)
                if body_html.rstrip().endswith("</div>"):
                    body_html = body_html.rstrip()[:-6]
                body_text = strip_tags(body_html)
                if not body_text:      # image/iframe-only post: index its URLs
                    media = re.findall(r'<(?:img|iframe)[^>]*src="([^"]+)"', body_html)
                    if media:
                        body_text = "[image] " + " ".join(media)

            join_date = location = None
            posts_count = None
            for lab, val in re.findall(
                    r">(Posts|Join date|Location)</span>\s*:\s*</span>\s*([^<]*)", prof):
                val = val.strip()
                if not val:
                    continue
                if lab == "Posts":
                    if val.isdigit():
                        posts_count = int(val)
                elif lab == "Join date":
                    join_date = val
                else:
                    location = strip_tags(val) or None

            chunk_rows.append({"pid": pid, "author": author, "group_id": group_id,
                               "color": color, "posted_at": posted_at,
                               "posted_raw": posted_raw, "edited": edited,
                               "edited_by": edited_by, "edited_at": edited_at,
                               "edit_times": edit_times,
                               "body_html": body_html, "body_text": body_text,
                               "join_date": join_date, "location": location,
                               "posts_count": posts_count})
            j += 3

        # drop injected ad rows (rendered with post id 0) and renumber ordinals
        rows = []
        user_rows = []
        kept = []
        for e in chunk_rows:
            bh = e["body_html"] or ""
            if e["pid"] == 0 or e["author"] in ("Sponsored content", "Advertisement"):
                continue
            if "taboola" in bh or "slmadshb" in bh or "adsbygoogle" in bh:
                continue
            if e["posted_raw"] is None and not (e["body_text"] or "").strip():
                continue
            kept.append(e)
        for i, e in enumerate(kept):
            ordinal = offset + i + 1
            purl = "%s/t%dp%d-%s#%d" % (BASE, tid, (ordinal - 1) // 25 * 25, slug,
                                        e["pid"])
            rows.append((e["pid"], tid, ordinal, e["author"], e["group_id"],
                         e["color"], e["posted_at"], e["posted_raw"], e["edited"],
                         e["body_html"], e["body_text"], purl,
                         e["edited_by"], e["edited_at"], e["edit_times"]))
            user_rows.append((e["author"], e["color"], e["group_id"], e["join_date"],
                              e["location"], e["posts_count"]))

        if rows:
            with db_lock:
                conn.executemany(
                    "INSERT OR REPLACE INTO posts(id,topic_id,ordinal,author,"
                    "group_id,color,posted_at,posted_raw,edited_note,body_html,"
                    "body_text,url,edited_by,edited_at,edit_times)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
                for name_, color_, gid_, jd_, loc_, pc_ in user_rows:
                    if not name_:
                        continue
                    conn.execute(
                        "INSERT INTO users(name,color,group_id,join_date,location,"
                        "posts_snapshot) VALUES(?,?,?,?,?,?)"
                        " ON CONFLICT(name) DO UPDATE SET"
                        "   color=COALESCE(users.color,excluded.color),"
                        "   group_id=COALESCE(users.group_id,excluded.group_id),"
                        "   join_date=COALESCE(users.join_date,excluded.join_date),"
                        "   location=COALESCE(users.location,excluded.location),"
                        "   posts_snapshot=COALESCE(users.posts_snapshot,"
                        "excluded.posts_snapshot)",
                        (name_, color_, gid_, jd_, loc_, pc_))
                conn.commit()
            n_posts += len(rows)
            with lock:
                stats["posts"] += len(rows)

        # discover sibling pages from header+footer regions only
        first_row = text.find('<tr class="post post--')
        head = text[:first_row if first_row > 0 else len(text)]
        last_row = text.rfind('<tr class="post post--')
        regions = head + (text[last_row:] if last_row > 0 else "")
        seen_offsets = {offset}
        hrefs = re.findall(r'href="(/t%dp(\d+)-[^"]*)"' % tid, regions)
        for href, off in hrefs:
            o = int(off)
            if o in seen_offsets:
                continue
            seen_offsets.add(o)
            u2 = BASE + href
            if u2 not in done_urls:
                pending.append((o, u2))
        pending.sort(key=lambda x: x[0])

    with db_lock:
        conn.commit()
    return (tid, n_posts)


# ---------------------------------------------------------------- main

def main():
    global conn, log_f, MIN_INTERVAL, COOKIES
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "swaggercraft.db"))
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--delay", type=float, default=MIN_INTERVAL)
    ap.add_argument("--cookie", default="", help="raw Cookie header for member-only forums")
    ap.add_argument("--test", action="store_true", help="tiny smoke run (forum f15)")
    ap.add_argument("--forums", type=str, default="",
                    help="comma-separated forum ids to restrict crawl to")
    args = ap.parse_args()
    MIN_INTERVAL = args.delay
    COOKIES = args.cookie

    log_f = open(os.path.splitext(args.db)[0] + ".log", "a", encoding="utf-8")
    conn = sqlite3.connect(args.db, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA)
    existing = {r[1] for r in conn.execute("PRAGMA table_info(posts)")}
    for col in ("edited_by", "edited_at", "edit_times"):
        if col not in existing:
            conn.execute("ALTER TABLE posts ADD COLUMN %s TEXT" % col)
    conn.commit()

    for url, status in conn.execute("SELECT url, status FROM pages"):
        if status in (200, 404, 410):
            done_urls.add(url)

    # 1. index -> visible forums
    st, index_html, _ = fetch(BASE + "/")
    if st != 200:
        log("FATAL: could not fetch index (%d)" % st)
        sys.exit(1)
    mark(BASE + "/", "index", st)
    forums = {}
    for m in re.finditer(r'<a[^>]+href="/f(\d+)-([^"?#]+)"[^>]*>([\s\S]{0,120}?)</a>',
                         index_html):
        fid, slug = int(m.group(1)), m.group(2)
        if slug.endswith("-feed") or fid in forums:
            continue
        forums[fid] = (slug, strip_tags(m.group(3)) or slug)
    log("index: %d guest-visible forums: %s"
        % (len(forums), ",".join(str(f) for f in sorted(forums))))

    # 1b. probe for forums not on the index (login-only or deleted); ids not on
    #     the index are checked by requesting /f<id>-x: a REAL forum redirects to
    #     its canonical slug, a non-existent one renders a 200 "Information" page.
    hidden = []
    for fid in range(1, 61):
        if fid in forums:
            continue
        u = "%s/f%d-x" % (BASE, fid)
        if not claim(u):
            continue
        st, text, final = fetch(u)
        real = re.search(r"/f%d-([A-Za-z0-9\-_]+)" % fid, final)
        if st == 200 and real and real.group(1) != "x" and "<title>Information" not in text:
            mark(u, "probe", 200)
            forums[fid] = (real.group(1), "(unlisted, crawled)")
            log("probe f%d-%s: unlisted but guest-visible, will crawl"
                % (fid, real.group(1)))
        elif st == 611 and real:
            mark(u, "probe", 611)
            hidden.append((fid, real.group(1)))
            log("probe f%d-%s: exists but LOGIN-REQUIRED for guests"
                % (fid, real.group(1)))
        else:
            mark(u, "probe", 404)
    if hidden and COOKIES:
        for fid, slug in hidden:
            forums[fid] = (slug, "(member-only, crawled with cookie)")
        log("cookie supplied: also crawling %s"
            % ",".join("f%d" % f for f, _ in hidden))
    if hidden and not COOKIES:
        with db_lock:
            conn.executemany(
                "INSERT OR REPLACE INTO forums VALUES(?,?,?,?,0)",
                [(fid, slug, "login-required", "%s/f%d-%s" % (BASE, fid, slug))
                 for fid, slug in hidden])
            conn.commit()

    wanted = {int(x) for x in args.forums.split(",") if x.strip()}
    if args.test and not wanted:
        wanted = {15}
    if wanted:
        forums = {k: v for k, v in forums.items() if k in wanted}

    with db_lock:
        conn.executemany("INSERT OR REPLACE INTO forums VALUES(?,?,?,?,1)",
                         [(fid, slug, name, "%s/f%d-%s" % (BASE, fid, slug))
                          for fid, (slug, name) in sorted(forums.items())])
        conn.commit()

    # 2. enumerate topics
    with ThreadPoolExecutor(max_workers=min(args.workers, max(1, len(forums)))) as ex:
        list(ex.map(lambda it: process_forum(it[0], it[1][0], it[1][1]),
                    sorted(forums.items())))

    topics = conn.execute("SELECT id, url FROM topics ORDER BY id").fetchall()
    log("topic enumeration done: %d topics" % len(topics))

    if args.test:
        topics = topics[:8]

    # 3. crawl every topic page
    done = 0
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        for tid, n in ex.map(process_topic, topics):
            done += 1
            if done % 50 == 0 or done == len(topics):
                el = time.monotonic() - stats["t0"]
                log("topics %d/%d | pages %d | posts %d | %.1f min"
                    % (done, len(topics), stats["pages"], stats["posts"], el / 60))

    # 4. full-text search
    fts_ok = False
    try:
        with db_lock:
            conn.execute("DROP TABLE IF EXISTS posts_fts")
            conn.execute("CREATE VIRTUAL TABLE posts_fts USING fts5("
                         "body_text, author UNINDEXED, posted_at UNINDEXED,"
                         " topic_id UNINDEXED, content='posts', content_rowid='id')")
            conn.execute("INSERT INTO posts_fts(rowid, body_text, author, posted_at,"
                         " topic_id) SELECT id, body_text, author, posted_at,"
                         " topic_id FROM posts")
            conn.execute("INSERT INTO posts_fts(posts_fts) VALUES('optimize')")
            conn.commit()
        fts_ok = True
    except sqlite3.OperationalError as e:
        log("FTS5 unavailable (%s) - LIKE search still works" % e)

    # 5. summary
    def count(t):
        return conn.execute("SELECT COUNT(*) FROM " + t).fetchone()[0]

    summary = {
        "finished_at": datetime.now().isoformat(timespec="seconds"),
        "forums_crawled": count("forums"),
        "login_required_forums": ["f%d-%s" % (f, s) for f, s in hidden],
        "topics": count("topics"),
        "posts": count("posts"),
        "users": count("users"),
        "pages_fetched": count("pages"),
        "non200_pages": conn.execute(
            "SELECT COUNT(*) FROM pages WHERE status <> 200").fetchone()[0],
        "fts5": fts_ok,
        "minutes": round((time.monotonic() - stats["t0"]) / 60, 1),
        "db": args.db,
    }
    log("SUMMARY " + json.dumps(summary))
    with open(os.path.splitext(args.db)[0] + "_summary.json", "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=2)

    if args.test:
        samples = conn.execute(
            "SELECT id, topic_id, ordinal, author, group_id, posted_at,"
            " substr(body_text,1,120) FROM posts ORDER BY id DESC LIMIT 6").fetchall()
        print(json.dumps(samples, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
