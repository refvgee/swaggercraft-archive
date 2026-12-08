"""Merge subagent-written profile JSONs + archive stats + analytics into
swaggercraft_profiles.db.  The archive DB is only ever read, never modified."""
import collections
import json
import os
import re
import sqlite3
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
ARCHIVE = os.path.join(HERE, "swaggercraft.db")
PROFILES_DB = os.path.join(HERE, "swaggercraft_profiles.db")
OUT_DIR = os.path.join(HERE, "profiles_out")

groups = {}
gpath = os.path.join(HERE, "groups.json")
if os.path.exists(gpath):
    groups = {int(k): v for k, v in json.load(open(gpath, encoding="utf-8")).items()}

# ---------------------------------------------------------------- load agent JSONs
profiles = {}
problems = []
for fname in sorted(os.listdir(OUT_DIR)):
    if not fname.endswith(".json"):
        continue
    path = os.path.join(OUT_DIR, fname)
    try:
        data = json.load(open(path, encoding="utf-8"))
    except Exception as e:
        problems.append("%s: unreadable (%s)" % (fname, e))
        continue
    if isinstance(data, dict):
        data = data.get("profiles") or data.get("users") or [data]
    for obj in data:
        name = str(obj.get("username") or "").strip()
        if not name:
            problems.append("%s: object without username" % fname)
            continue
        profiles[name.lower()] = dict(obj, _src=fname)
print("profile objects loaded:", len(profiles))

# ---------------------------------------------------------------- open profile db as main
for suffix in ("", "-wal", "-shm"):
    fp = PROFILES_DB + suffix
    if os.path.exists(fp):
        os.remove(fp)
p = sqlite3.connect(PROFILES_DB)
p.execute("PRAGMA journal_mode=WAL")
p.execute("ATTACH DATABASE ? AS arch", (ARCHIVE,))

p.executescript("""
CREATE TABLE main_meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE user_profiles(
  username TEXT PRIMARY KEY,
  aliases TEXT, anonymous INTEGER DEFAULT 0, role TEXT,
  summary TEXT, personality TEXT, positions TEXT, faction TEXT,
  real_life TEXT, reputation TEXT,
  notable_quote TEXT, notable_quote_post INTEGER,
  activity TEXT, confidence TEXT,
  post_count INTEGER, topics_started INTEGER,
  first_seen TEXT, last_seen TEXT,
  join_date TEXT, location TEXT, group_id INTEGER, group_name TEXT, color TEXT,
  profile_posts_snapshot INTEGER,
  source_file TEXT, generated_at TEXT
);
CREATE TABLE quote_edges(quoted TEXT, quoter TEXT, n INTEGER, PRIMARY KEY(quoted, quoter));
CREATE TABLE co_posters(a TEXT, b TEXT, n INTEGER, PRIMARY KEY(a, b));
CREATE TABLE user_months(username TEXT, month TEXT, n INTEGER, PRIMARY KEY(username, month));
CREATE TABLE forum_months(forum_id INTEGER, month TEXT, n INTEGER, PRIMARY KEY(forum_id, month));
CREATE TABLE months(month TEXT PRIMARY KEY, n INTEGER);
CREATE TABLE domains(domain TEXT PRIMARY KEY, n INTEGER);
CREATE TABLE top_words(word TEXT PRIMARY KEY, n INTEGER);
""")

QUOTE_RE = re.compile(r"([A-Za-z0-9_.\-]{2,32}) wrote:")
WORD_RE = re.compile(r"[^0-9A-Za-z\u00c0-\uffff]+")
STOP = set("""the a an and or but if then that this these those i me my we our you your
it its of in on to for from with without at by as be been being am is are was were do
does did doing has have had not no yes so too very can could would should will just
about what when where who whom which his her she they them their all any some none
more most much many few like loved love guy guys thing things gonna gotta im dont
dont wont youve you're i've i'm thats isnt dont""".replace("'", "").split())

now_iso = time.strftime("%Y-%m-%dT%H:%M:%S")

# ---------------------------------------------------------------- harvest from archive
known = {}   # lower name -> (display, posts, first, last, topics)
for author, cnt, first, last, tn in p.execute(
        "SELECT author, COUNT(*), MIN(posted_at), MAX(posted_at), "
        "COUNT(DISTINCT topic_id) FROM arch.posts WHERE author IS NOT NULL "
        "GROUP BY lower(author) HAVING author = MAX(author)"):
    known[author.lower()] = (author, cnt, first, last, tn)
# display-name resolution: the variant with most posts
disp = {}
for name, in p.execute("SELECT name FROM arch.users WHERE name IS NOT NULL"):
    disp.setdefault(name.lower(), (name, 0))
for author, cnt in p.execute("SELECT author, COUNT(*) FROM arch.posts "
                             "WHERE author IS NOT NULL GROUP BY author"):
    low = author.lower()
    if low not in disp or cnt > disp[low][1]:
        disp[low] = (author, cnt)
starts = collections.Counter()
for s, in p.execute("SELECT starter FROM arch.topics"):
    if s:
        starts[s.lower()] += 1
snap = {}
for name, color, gid, jd, loc, ps in p.execute(
        "SELECT name, color, group_id, join_date, location, posts_snapshot FROM arch.users"):
    low = name.lower()
    cur = snap.get(low)
    score = (jd is not None, ps or 0)
    if cur is None or score > cur[1]:
        snap[low] = ((name, color, gid, jd, loc, ps), score)

umonths, months, words = collections.Counter(), collections.Counter(), collections.Counter()
q_edges = collections.Counter()
q_words = 0
for author, at, body in p.execute(
        "SELECT author, posted_at, body_text FROM arch.posts WHERE author IS NOT NULL"):
    low = author.lower()
    mo = at[:7] if at else "?"
    umonths[(low, mo)] += 1
    months[mo] += 1
    for m in QUOTE_RE.findall(body or ""):
        tl = m.lower()
        if tl in disp:
            q_edges[(tl, low)] += 1
    for w in WORD_RE.split((body or "").lower()):
        if len(w) > 2 and w not in STOP:
            words[w] += 1

co = collections.Counter()
for x1, x2, n in p.execute(
        "SELECT lower(p1.author), lower(p2.author), COUNT(DISTINCT p1.topic_id) "
        "FROM arch.posts p1 JOIN arch.posts p2 "
        "ON p1.topic_id = p2.topic_id AND lower(p1.author) < lower(p2.author) "
        "WHERE p1.author IS NOT NULL AND p2.author IS NOT NULL "
        "GROUP BY 1,2 HAVING COUNT(DISTINCT p1.topic_id) >= 2"):
    co[(x1, x2)] = n

domains = collections.Counter()
for (html_,) in p.execute("SELECT body_html FROM arch.posts WHERE body_html IS NOT NULL"):
    for m in re.findall(r'(?:href|src)="(https?://[^"]+)"', html_ or ""):
        try:
            netloc = urllib.parse.urlparse(m).netloc.lower().split(":", 1)[0]
        except Exception:
            continue
        if not netloc:
            continue
        if netloc.endswith("servimg.com"):
            netloc = "servimg.com (old forum image host)"
        elif netloc in ("illiweb.com", "2img.net", "www.2img.net") or netloc.endswith("2img.net"):
            netloc = "2img.net (Forumotion hosting)"
        elif netloc in ("imgur.com", "www.imgur.com", "i.imgur.com"):
            netloc = "imgur.com"
        domains[netloc] += 1

# ---------------------------------------------------------------- write profiles table
rows = []
for low, (author, cnt) in disp.items():
    _, first, last, tn = known.get(low, (author, cnt, None, None, 0))[1:]
    prof = profiles.get(low, {})
    meta = snap.get(low, (None,))[0]
    aliases = prof.get("aliases")
    if not isinstance(aliases, list):
        aliases = [author]
    aliases = sorted({str(x) for x in aliases} | {author})
    real = prof.get("real_life") or []
    if not isinstance(real, list):
        real = [str(real)]
    real = [str(x) for x in real]
    nq = prof.get("notable_quote")
    def _t(v):
        if isinstance(v, list):
            return "\n".join(str(x) for x in v)
        return v if v is None or isinstance(v, str) else str(v)
    nq_text = _t(nq.get("text")) if isinstance(nq, dict) else (None if nq is None else str(nq))
    nq_pid = nq.get("post_id") if isinstance(nq, dict) else None
    gid = meta[2] if meta and meta[2] is not None else None
    rows.append((
        prof.get("username") or author,
        json.dumps(aliases, ensure_ascii=False),
        1 if low == "guest" else 0,
        prof.get("role") or "unknown",
        prof.get("summary") or "(no generated profile - stats only)",
        _t(prof.get("personality") or ""),
        _t(prof.get("positions") or ""),
        _t(prof.get("faction") or ""),
        json.dumps(real, ensure_ascii=False),
        _t(prof.get("reputation") or ""),
        nq_text, nq_pid,
        _t(prof.get("activity") or ""),
        prof.get("confidence") or ("medium" if prof else "low"),
        cnt, starts.get(low, 0), first, last,
        meta[3] if meta else None, meta[4] if meta else None, gid,
        groups.get(gid), meta[1] if meta else None, meta[5] if meta else None,
        prof.get("_src"), now_iso))

p.executemany("INSERT INTO user_profiles VALUES(" + ",".join(["?"] * 26) + ")", rows)
p.executemany("INSERT INTO quote_edges VALUES(?,?,?)",
              [(q, o, n) for (q, o), n in q_edges.most_common()])
p.executemany("INSERT INTO co_posters VALUES(?,?,?)",
              [(x, y, n) for (x, y), n in co.most_common()])
p.executemany("INSERT INTO user_months VALUES(?,?,?)",
              [(k[0], k[1], v) for k, v in umonths.items()])
p.execute("INSERT INTO forum_months SELECT t.forum_id, substr(po.posted_at,1,7), COUNT(*) "
          "FROM arch.posts po JOIN arch.topics t ON t.id = po.topic_id GROUP BY 1,2")
p.executemany("INSERT INTO months VALUES(?,?)", list(months.items()))
p.executemany("INSERT INTO domains VALUES(?,?)", list(domains.most_common()))
p.executemany("INSERT INTO top_words VALUES(?,?)", words.most_common(150))
p.execute("INSERT INTO main_meta VALUES('built_at', ?)", (now_iso,))
p.execute("INSERT INTO main_meta VALUES('profile_objects_loaded', ?)", (str(len(profiles)),))

# ---------------------------------------------------------------- FTS tables
p.executescript("""
CREATE VIRTUAL TABLE profile_fts USING fts5(username UNINDEXED, summary,
  personality, positions, real_life, reputation, activity,
  content='user_profiles', content_rowid='rowid');
INSERT INTO profile_fts(rowid, username, summary, personality, positions,
  real_life, reputation, activity)
  SELECT rowid, username, summary, personality, positions, real_life,
         reputation, activity FROM user_profiles;
CREATE VIRTUAL TABLE topics_fts USING fts5(title);
INSERT INTO topics_fts(rowid, title) SELECT id, title FROM arch.topics;
INSERT INTO profile_fts(profile_fts) VALUES('optimize');
INSERT INTO topics_fts(topics_fts) VALUES('optimize');
""")
p.commit()

n_prof = p.execute("SELECT COUNT(*) FROM user_profiles").fetchone()[0]
n_gen = p.execute("SELECT COUNT(*) FROM user_profiles WHERE source_file IS NOT NULL").fetchone()[0]
missing = sorted(set(disp) - set(profiles))
extra = sorted(set(profiles) - set(disp))
print("profiles in db:", n_prof, "(agent-generated:", n_gen, ")")
print("users w/o agent profile:", len(missing), missing[:12])
print("agent profiles with no posts (ignored):", len(extra), extra[:12])
if problems:
    print("PROBLEMS:")
    for x in problems:
        print("  ", x)
p.close()
print("done ->", PROFILES_DB)
