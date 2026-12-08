"""Build small corpus chunks for the users that still lack profiles."""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(HERE, "profiles_out")
CAP = 380

batches = json.load(open(os.path.join(HERE, "batches.json"), encoding="utf-8"))
all_users = []
for b in batches:
    for u in b["users"]:
        all_users.append(u)

covered = set()
for fname in sorted(os.listdir(OUT_DIR)):
    if not fname.endswith(".json"):
        continue
    fp = os.path.join(OUT_DIR, fname)
    try:
        d = json.load(open(fp, encoding="utf-8"))
        if not isinstance(d, list):
            continue
        for obj in d:
            u = str(obj.get("username", "")).strip().lower()
            if u:
                covered.add(u)
        print("covered by", fname, ":", len(d))
    except Exception as e:
        print("invalid, ignoring", fname, str(e)[:60])

todo = [u for u in all_users if u["key"] not in covered]
todo.sort(key=lambda u: -u["posts"])
print("users to chunk:", len(todo), "posts:", sum(u["posts"] for u in todo))

chunks, cur, cur_n, cur_u = [], [], 0, 0
for u in todo:
    if cur and (cur_n + u["posts"] > CAP or cur_u >= 90):
        chunks.append(cur)
        cur, cur_n, cur_u = [], 0, 0
    cur.append(u)
    cur_n += u["posts"]
    cur_u += 1
if cur:
    chunks.append(cur)

manifest = []
for i, ch in enumerate(chunks):
    fname = "chunk_%02d.txt" % i
    path = os.path.join(HERE, "corpus", fname)
    with open(path, "w", encoding="utf-8") as out:
        for u in ch:
            out.write(open(os.path.join(HERE, u["file"]), encoding="utf-8").read().rstrip() + "\n\n")
    manifest.append(dict(chunk=i, file="corpus/" + fname,
                         users=[u["username"] for u in ch], expect=len(ch),
                         posts=sum(u["posts"] for u in ch)))
    print("chunk %02d: %d users, %d posts, %d KB" % (i, len(ch),
          manifest[-1]["posts"], os.path.getsize(path) // 1024))

json.dump(manifest, open(os.path.join(HERE, "chunks.json"), "w", encoding="utf-8"), indent=2)
