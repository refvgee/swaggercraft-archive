"""Combine per-user corpus files into one file per batch + record in batches.json."""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
batches = json.load(open(os.path.join(HERE, "batches.json"), encoding="utf-8"))

for b in batches:
    out_path = os.path.join(HERE, "corpus", "batch_%02d_combined.txt" % b["batch"])
    with open(out_path, "w", encoding="utf-8") as out:
        for u in b["users"]:
            src = os.path.join(HERE, u["file"])
            out.write(open(src, encoding="utf-8").read().rstrip() + "\n\n")
    b["combined_file"] = "corpus/batch_%02d_combined.txt" % b["batch"]
    sz = os.path.getsize(out_path)
    print("batch %d: %d users, %d posts, %d bytes" % (b["batch"], len(b["users"]),
          b["total_posts"], sz))

with open(os.path.join(HERE, "batches.json"), "w", encoding="utf-8") as fh:
    json.dump(batches, fh, indent=2)
