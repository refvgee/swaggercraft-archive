"""Report coverage from existing profile JSONs and build compressed digests for
the remaining users, sized so the main agent can read+profile them inline."""
import json
import os
import re

HERE = r"C:\Users\Bac\Documents\Default Project\swaggercraft-archive"
OUT = os.path.join(HERE, "profiles_out")

# 1. coverage of already-written JSONs
covered = {}
for fname in sorted(os.listdir(OUT)):
    if not fname.endswith(".json"):
        continue
    try:
        d = json.load(open(os.path.join(OUT, fname), encoding="utf-8"))
        for obj in d:
            u = str(obj.get("username", "")).strip()
            if u:
                covered[u.lower()] = fname
    except Exception:
        print("INVALID, will ignore:", fname)
print("covered users:", len(covered))

batches = json.load(open(os.path.join(HERE, "batches.json"), encoding="utf-8"))
users = {u["key"]: u for b in batches for u in b["users"]}
todo = [u for k, u in users.items() if k not in covered]
todo.sort(key=lambda u: -u["posts"])
print("remaining:", len(todo), "users,", sum(u["posts"] for u in todo), "posts")

# 2. digests
os.makedirs(os.path.join(HERE, "digest"), exist_ok=True)


def digest_text(user):
    src = os.path.join(HERE, user["file"])
    lines = open(src, encoding="utf-8").read().splitlines()
    out = []
    n = user["posts"]
    if n >= 100:
        cap = 350
    elif n >= 20:
        cap = 300
    elif n >= 7:
        cap = 250
    else:
        cap = 180

    if n < 7:  # compact one-line format for minor users
        meta = [l for l in lines if l.startswith(("join_date:", "posts:"))]
        body = []
        for ln in lines:
            if ln.startswith("[p"):
                m = re.match(r"^\[p(\d+)\|t(\d+)\|\S+[^]]*\]\s?(.*)$", ln)
                if m:
                    b = m.group(3).replace("\\n", " / ")
                    if len(b) > cap:
                        b = b[:cap] + "…"
                    body.append("p%s/t%s: %s" % (m.group(1), m.group(2), b))
        hdr = "USER %s | %s | %s" % (user["username"],
                                     meta[0].split("join_date:")[1].split("|")[0].strip() if len(meta) and "None" not in meta[0] else "join?",
                                     meta[1] if len(meta) > 1 else "")
        out.append(hdr)
        for b in body:
            out.append("  " + b)
        return "\n".join(out)

    for ln in lines:
        if ln.startswith("== topic "):
            out.append(ln[:110])
        elif ln.startswith("[p"):
            m = re.match(r"^(\[p\d+\|t\d+\|\S+[^]]*\])\s?(.*)$", ln)
            if m:
                body = m.group(2).replace("\\n", " / ")
                if len(body) > cap:
                    body = body[:cap] + "…"
                out.append("%s %s" % (m.group(1), body))
            else:
                out.append(ln[:cap])
        elif ln.startswith(("USERNAME:", "join_date:", "posts:", "forums:", "NOTE:", "aliases:")):
            out.append(ln)
    return "\n".join(out)


digests, cur, cur_posts, cur_bytes = [], [], 0, 0
for u in todo:
    t = digest_text(u)
    big = u["posts"] >= 20
    if cur and (cur_bytes + len(t) > 60000 or (big and cur_posts >= 150)):
        digests.append(cur)
        cur, cur_posts, cur_bytes = [], 0, 0
    cur.append((u["username"], t))
    cur_posts += u["posts"]
    cur_bytes += len(t)
    if big and cur_bytes >= 45000:
        digests.append(cur)
        cur, cur_posts, cur_bytes = [], 0, 0
if cur:
    digests.append(cur)

manifest = []
for i, dg in enumerate(digests):
    path = os.path.join(HERE, "digest", "d%02d.txt" % i)
    with open(path, "w", encoding="utf-8") as fh:
        for name, t in dg:
            fh.write(t + "\n\n")
    manifest.append(dict(digest="digest/d%02d.txt" % i,
                         users=[n for n, _ in dg],
                         bytes=os.path.getsize(path)))
json.dump(manifest, open(os.path.join(HERE, "digest_plan.json"), "w", encoding="utf-8"), indent=2)
for m in manifest:
    print(m["digest"], len(m["users"]), "users", m["bytes"], "bytes")
print("total digest bytes:", sum(m["bytes"] for m in manifest))
