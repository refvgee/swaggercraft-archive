"""Second-level chunking: remaining uncovered users into small chunks.

Covers: users with valid JSON already in profiles_out, plus users assigned to
chunks whose agents are still in flight (00, 11, 13) - we assume they will finish.
"""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(HERE, "profiles_out")
CAP, UCAP = 170, 40

batches = json.load(open(os.path.join(HERE, "batches.json"), encoding="utf-8"))
all_users = {u["key"]: u for b in batches for u in b["users"]}

covered = set()
for fname in sorted(os.listdir(OUT_DIR)):
    if not fname.endswith(".json"):
        continue
    try:
        d = json.load(open(os.path.join(OUT_DIR, fname), encoding="utf-8"))
        for obj in d:
            u = str(obj.get("username", "")).strip().lower()
            if u:
                covered.add(u)
    except Exception:
        pass

# in-flight chunk agents (00, 11, 13) - don't duplicate their users yet
manifest = json.load(open(os.path.join(HERE, "chunks.json"), encoding="utf-8"))
inflight = []
for m in manifest:
    if m["chunk"] in (0, 11, 13):
        inflight.append(m)
        for un in m["users"]:
            covered.add(un.lower())

todo = [u for k, u in all_users.items() if k not in covered]
todo.sort(key=lambda u: -u["posts"])
print("remaining:", len(todo), "users,", sum(u["posts"] for u in todo), "posts",
      "(in-flight chunks cover:",
      ", ".join("chunk%02d:%d users" % (m["chunk"], len(m["users"])) for m in inflight), ")")

chunks, cur, cn, cu = [], [], 0, 0
for u in todo:
    if cur and (cn + u["posts"] > CAP or cu >= UCAP):
        chunks.append(cur); cur, cn, cu = [], 0, 0
    cur.append(u); cn += u["posts"]; cu += 1
if cur:
    chunks.append(cur)

manifest2 = []
for i, ch in enumerate(chunks):
    fname = "sc_%02d.txt" % i
    path = os.path.join(HERE, "corpus", fname)
    with open(path, "w", encoding="utf-8") as out:
        for u in ch:
            out.write(open(os.path.join(HERE, u["file"]), encoding="utf-8").read().rstrip() + "\n\n")
    manifest2.append(dict(chunk=i, file="corpus/" + fname,
                          users=[u["username"] for u in ch], expect=len(ch),
                          posts=sum(u["posts"] for u in ch)))
json.dump(manifest2, open(os.path.join(HERE, "chunks2.json"), "w", encoding="utf-8"), indent=2)
for m in manifest2:
    print("sc_%02d: %d users %d posts %d KB" % (m["chunk"], m["expect"], m["posts"],
          os.path.getsize(os.path.join(HERE, m["file"])) // 1024))
