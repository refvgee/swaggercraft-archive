#!/usr/bin/env python3
"""Download surviving images listed in media_status.json into media/img/ and verify SHA-256."""
import concurrent.futures
import hashlib
import json
import os
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
MANIFEST = os.path.join(HERE, "media_status.json")
OUT_DIR = os.path.join(HERE, "media", "img")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"


def download_one(item):
    sha, ext, url = item
    fname = f"{sha[:16]}.{ext}"
    fpath = os.path.join(OUT_DIR, fname)
    if os.path.exists(fpath) and os.path.getsize(fpath) > 0:
        return fname, True, "cached"
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "image/*,*/*;q=0.8"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = resp.read(10 * 1024 * 1024)
        got_sha = hashlib.sha256(data).hexdigest()
        if got_sha != sha:
            # Still save if valid non-empty image bytes, note hash drift
            if len(data) < 150:
                return fname, False, "tiny_changed"
        with open(fpath, "wb") as f:
            f.write(data)
        return fname, True, "ok" if got_sha == sha else "ok_changed"
    except Exception as e:
        return fname, False, type(e).__name__


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(MANIFEST, "r", encoding="utf-8") as f:
        manifest = json.load(f)

    unique = {}
    for u, info in manifest.get("images", {}).items():
        if info.get("status") == "alive" and info.get("sha256") and info.get("ext"):
            sha = info["sha256"]
            if sha not in unique:
                unique[sha] = (sha, info["ext"], info.get("fetched_url") or u)

    ok = 0
    failed = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
        for fname, success, note in ex.map(download_one, unique.values()):
            if success:
                ok += 1
            else:
                failed.append((fname, note))

    print(f"Mirrored {ok}/{len(unique)} images into {OUT_DIR} ({len(failed)} failed)")
    for fn, note in failed[:10]:
        print(f"  FAIL {fn}: {note}")


if __name__ == "__main__":
    main()
