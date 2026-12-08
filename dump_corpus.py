"""Dump per-user post corpora + batch assignments for profile generation."""
import collections
import json
import os
import re
import sqlite3

HERE = os.path.dirname(os.path.abspath(__file__))
ARCHIVE = os.path.join(HERE, "swaggercraft.db")
CORPUS = os.path.join(HERE, "corpus")
os.makedirs(CORPUS, exist_ok=True)
os.makedirs(os.path.join(HERE, "profiles_out"), exist_ok=True)

c = sqlite3.connect(ARCHIVE)

topics = {tid: (title, fid) for tid, title, fid in c.execute(
    "SELECT id, title, forum_id FROM topics")}
forum_names = {fid: name for fid, name in c.execute("SELECT id, name FROM forums")}
user_meta = {}
for name, color, gid, jd, loc, snap in c.execute(
        "SELECT name,color,group_id,join_date,location,posts_snapshot FROM users"):
    user_meta[name.lower()] = dict(name=name, color=color, group_id=gid,
                                   join_date=jd, location=loc, snapshot=snap)

# canonical username = variant with most posts (case-folded identity)
by_author = collections.defaultdict(lambda: collections.Counter())
for a, n in c.execute("SELECT author, COUNT(*) FROM posts WHERE author IS NOT NULL "
                      "GROUP BY author"):
    by_author[a.lower()][a] = n
canonical = {}
for low, variants in by_author.items():
    canonical[low] = max(variants.items(), key=lambda kv: (kv[1], kv[0]))[0]

starter_counts = collections.Counter()
for s, in c.execute("SELECT starter FROM topics"):
    if s:
        starter_counts[s.lower()] += 1

posts_by_user = collections.defaultdict(list)
rows = c.execute(
    "SELECT author, id, topic_id, ordinal, posted_at, edited_by, edit_times, body_text "
    "FROM posts WHERE author IS NOT NULL ORDER BY author, posted_at, id")
for a, pid, tid, ordinal, at, eby, et, body in rows:
    posts_by_user[a.lower()].append((a, pid, tid, ordinal, at, eby, et, body or ""))

BATCH_CAP = 750
user_index = {}
files = []
for i, (low, posts) in enumerate(sorted(posts_by_user.items(),
                                        key=lambda kv: -len(kv[1]))):
    name = canonical[low]
    meta = user_meta.get(low, {})
    forums = collections.Counter()
    tset = set()
    for a, pid, tid, ordinal, at, eby, et, body in posts:
        fid = topics.get(tid, ("", None))[1]
        if fid is not None:
            forums[fid] += 1
        tset.add(tid)
    safe = re.sub(r"[^A-Za-z0-9_.\-]", "_", name)[:40]
    fname = "%03d_%s.txt" % (i, safe)
    path = os.path.join(CORPUS, fname)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("USERNAME: %s\n" % name)
        if low == "guest":
            fh.write("NOTE: 'Guest' is the anonymous bucket - many different real people.\n")
        fh.write("aliases: %s\n" % json.dumps(sorted({p[0] for p in posts})))
        fh.write("join_date: %s | location: %s | member_count_at_last_scrape: %s\n"
                 % (meta.get("join_date"), meta.get("location"), meta.get("snapshot")))
        fh.write("posts: %d in %d topics | started %d topics | first: %s | last: %s\n"
                 % (len(posts), len(tset), starter_counts.get(low, 0),
                    posts[0][4], posts[-1][4]))
        fh.write("forums: %s\n" % ", ".join(
            "%s(%d)" % (forum_names.get(f, "f%s" % f), n)
            for f, n in forums.most_common(8)))
        fh.write("=" * 60 + "\n")
        last_tid = None
        for a, pid, tid, ordinal, at, eby, et, body in posts:
            if tid != last_tid:
                title, fid = topics.get(tid, ("?", "?"))
                fh.write("\n== topic %s %r in %s ==\n"
                         % (tid, title, forum_names.get(fid, fid)))
                last_tid = tid
            flags = ""
            if eby:
                flags += "|edited:%s x%s" % (eby, et or "?")
            fh.write("[p%s|t%s|%s%s] %s\n" % (
                pid, tid, at, flags,
                body.replace("\n", "\\n")))
    files.append((name, low, len(posts), fname))
    user_index[low] = i

# greedy batch packing (largest first, already sorted)
batches, cur, cur_n = [], [], 0
for name, low, n, fname in files:
    if cur and cur_n + n > BATCH_CAP:
        batches.append(cur)
        cur, cur_n = [], 0
    cur.append(dict(username=name, key=low, posts=n, file="corpus/" + fname))
    cur_n += n
if cur:
    batches.append(cur)

with open(os.path.join(HERE, "batches.json"), "w", encoding="utf-8") as fh:
    json.dump([dict(batch=i, users=u, total_posts=sum(x["posts"] for x in u))
               for i, u in enumerate(batches)], fh, indent=2)

# topic map for agent context
with open(os.path.join(CORPUS, "topics.tsv"), "w", encoding="utf-8") as fh:
    for tid, (title, fid) in sorted(topics.items()):
        fh.write("%d\t%s\t%s\n" % (tid, forum_names.get(fid, fid), title))

print("canonical users:", len(files), "| batches:", len(batches),
      "| posts covered:", sum(n for _, _, n, _ in files))
for i, b in enumerate(batches):
    print(" batch %d: %d users, %d posts" % (i, len(b), sum(u["posts"] for u in b)))
