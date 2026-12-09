#!/usr/bin/env python3
"""Audit all image and video embeds/links in swaggercraft.db and optionally mirror surviving images.

Pure Python stdlib. Opens swaggercraft.db strictly read-only.
Outputs:
  media_status.json   - liveness & metadata manifest for every unique image URL and video ID
  media/img/<hash>.<ext> (when --mirror is passed) - local copies of surviving non-placeholder images

Usage:
  python check_media.py [--mirror] [--max-total-mb 25]
"""
import argparse
import concurrent.futures
import datetime
import hashlib
import json
import os
import re
import sqlite3
import struct
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
ARCHIVE_DB = os.path.join(HERE, "swaggercraft.db")
MANIFEST_PATH = os.path.join(HERE, "media_status.json")
MIRROR_DIR = os.path.join(HERE, "media", "img")

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"

# Known dead/removed placeholder hashes verified during auditing:
#   d28f3347... = 2img.net 128x128 grey broken-image icon (977B)
#   9b5936f4... = Imgur 161x81 "image no longer available" PNG (503B)
KNOWN_PLACEHOLDER_HASHES = {
    "d28f3347aa8d5ef1cff4e57c589a8ce825b4350e1667d9808a29fa8c89d8e96b",
    "9b5936f4006146e4e1e9025b474c02863c0b5614132ad40db4b925a10e8bfbb9",
}

# Patterns in final redirected URL that indicate a dead-image placeholder
DEAD_REDIRECT_PATTERNS = (
    "removed.png",
    "image-not-found",
    "not_found",
    "notfound",
    "placeholder",
    "noimage",
    "404",
    "deleted",
    "photobucket.com/albums/v",
    "static.photobucket.com",
    "hosting_upgrade",
    "third-party",
    "unavailable",
)


def open_ro(path):
    ap = os.path.abspath(path).replace("\\", "/")
    uri = "file:///" + urllib.parse.quote(ap, safe="/:") + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def is_smiley_or_ui(url):
    low = url.lower()
    if not low.startswith(("http://", "https://")):
        return True
    if "/smiles/" in low or "2img.net/i/fa/" in low or "illiweb.com" in low:
        return True
    return False


def extract_yt_id(url):
    # Matches youtube.com/embed/ID, youtube.com/watch?v=ID, youtu.be/ID, youtube.com/v/ID, youtube.com/shorts/ID
    m = re.search(
        r"(?:youtube(?:-nocookie)?\.com/(?:embed/|v/|shorts/|watch\?(?:[^#\"'\s<>]*&)?v=)|youtu\.be/)([A-Za-z0-9_-]{11})",
        url,
        re.I,
    )
    return m.group(1) if m else None


def extract_vimeo_id(url):
    m = re.search(r"vimeo\.com/(?:video/)?(\d{5,12})", url, re.I)
    return m.group(1) if m else None


def parse_image_info(data):
    """Return (ext, width, height) from raw image bytes using stdlib only, or (None, 0, 0)."""
    n = len(data)
    if n < 12:
        return None, 0, 0

    # PNG
    if data[:8] == b"\x89PNG\r\n\x1a\n" and n >= 24:
        w, h = struct.unpack(">II", data[16:24])
        return "png", w, h

    # GIF
    if data[:6] in (b"GIF87a", b"GIF89a") and n >= 10:
        w, h = struct.unpack("<HH", data[6:10])
        return "gif", w, h

    # BMP
    if data[:2] == b"BM" and n >= 26:
        w, h = struct.unpack("<ii", data[18:26])
        return "bmp", abs(w), abs(h)

    # WEBP
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP" and n >= 30:
        chunk = data[12:16]
        if chunk == b"VP8 " and n >= 30:
            w, h = struct.unpack("<HH", data[26:30])
            return "webp", w & 0x3FFF, h & 0x3FFF
        if chunk == b"VP8L" and n >= 25:
            bits = struct.unpack("<I", data[21:25])[0]
            return "webp", (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
        if chunk == b"VP8X" and n >= 30:
            w = 1 + int.from_bytes(data[24:27], "little")
            h = 1 + int.from_bytes(data[27:30], "little")
            return "webp", w, h
        return "webp", 0, 0

    # JPEG
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < n:
            if data[i] != 0xFF:
                i += 1
                continue
            while i < n and data[i] == 0xFF:
                i += 1
            if i >= n:
                break
            marker = data[i]
            i += 1
            if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                continue
            if i + 2 > n:
                break
            seg_len = struct.unpack(">H", data[i:i + 2])[0]
            if seg_len < 2 or i + seg_len > n:
                break
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                if i + 7 <= n:
                    h, w = struct.unpack(">HH", data[i + 3:i + 7])
                    return "jpg", w, h
            i += seg_len
        return "jpg", 0, 0

    return None, 0, 0


def scan_db():
    conn = open_ro(ARCHIVE_DB)
    img_urls = set()
    yt_ids = set()
    vimeo_ids = set()
    img_post_counts = Counter()
    yt_embed_count = 0
    yt_link_count = 0

    for row in conn.execute("SELECT id, body_html FROM posts WHERE body_html IS NOT NULL"):
        html = row["body_html"]
        seen_img = set()
        for m in re.finditer(r'<img\b[^>]*\bsrc\s*=\s*["\']([^"\']+)["\']', html, re.I):
            u = m.group(1).strip()
            if not is_smiley_or_ui(u):
                img_urls.add(u)
                seen_img.add(u)
        for u in seen_img:
            img_post_counts[u] += 1

        # Iframes
        for m in re.finditer(r'<iframe\b[^>]*\bsrc\s*=\s*["\']([^"\']+)["\']', html, re.I):
            vid = extract_yt_id(m.group(1))
            if vid:
                yt_ids.add(vid)
                yt_embed_count += 1
            vm = extract_vimeo_id(m.group(1))
            if vm:
                vimeo_ids.add(vm)

        # Plain YouTube / Vimeo URLs anywhere in HTML
        for m in re.finditer(r'https?://[^\s"\'<>]+', html, re.I):
            u = m.group(0).rstrip(".,);]")
            vid = extract_yt_id(u)
            if vid:
                yt_ids.add(vid)
                yt_link_count += 1
            vm = extract_vimeo_id(u)
            if vm:
                vimeo_ids.add(vm)

    conn.close()
    return sorted(img_urls), sorted(yt_ids), sorted(vimeo_ids), img_post_counts


def fetch_bytes(url, timeout=10, max_bytes=8 * 1024 * 1024):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "image/*,*/*;q=0.8"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        final_url = resp.geturl()
        ct = (resp.headers.get("Content-Type") or "").lower()
        data = resp.read(max_bytes + 1)
        if len(data) > max_bytes:
            return resp.status, final_url, ct, None, "too_large"
        return resp.status, final_url, ct, data, None


def candidate_urls_for_image(u):
    cands = [u]
    # Unwrap Forumotion's 2img.net proxy if needed: https://2img.net/h/host/path or https://2img.net/i.imgur.com/...
    m = re.match(r"^https?://2img\.net/h/(.+)$", u, re.I)
    if m:
        cands.append("https://" + m.group(1))
    else:
        m2 = re.match(r"^https?://2img\.net/([a-z0-9.-]+\.[a-z]{2,}/.+)$", u, re.I)
        if m2:
            cands.append("https://" + m2.group(1))
    return cands


def probe_image(orig_url):
    last_err = "unknown"
    for idx, cand in enumerate(candidate_urls_for_image(orig_url)):
        try:
            status, final_url, ct, data, err = fetch_bytes(cand)
            if err:
                last_err = err
                continue
            if status != 200 or data is None:
                last_err = f"http_{status}"
                continue
            final_low = final_url.lower()
            if any(p in final_low for p in DEAD_REDIRECT_PATTERNS):
                last_err = "dead_redirect"
                continue
            ext, w, h = parse_image_info(data)
            if not ext:
                last_err = f"not_image({ct.split(';')[0]})"
                continue
            if len(data) < 150 or (w > 0 and h > 0 and (w < 16 or h < 16)):
                return {
                    "url": orig_url,
                    "status": "placeholder",
                    "reason": f"tiny_{w}x{h}_{len(data)}b",
                    "w": w,
                    "h": h,
                    "bytes": len(data),
                }, None
            sha = hashlib.sha256(data).hexdigest()
            return {
                "url": orig_url,
                "fetched_url": cand if idx > 0 else orig_url,
                "status": "alive",
                "ext": ext,
                "w": w,
                "h": h,
                "bytes": len(data),
                "sha256": sha,
            }, data
        except urllib.error.HTTPError as e:
            last_err = f"http_{e.code}"
        except Exception as e:
            last_err = type(e).__name__
    return {"url": orig_url, "status": "dead", "reason": last_err}, None


def probe_youtube(vid):
    oembed = f"https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={vid}&format=json"
    req = urllib.request.Request(oembed, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            d = json.loads(resp.read().decode("utf-8"))
            return {
                "id": vid,
                "status": "alive",
                "title": d.get("title") or "",
                "author": d.get("author_name") or "",
                "thumb": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
            }
    except urllib.error.HTTPError as e:
        return {"id": vid, "status": "dead", "reason": f"http_{e.code}"}
    except Exception as e:
        return {"id": vid, "status": "dead", "reason": type(e).__name__}


def probe_vimeo(vid):
    oembed = f"https://vimeo.com/api/oembed.json?url=https://vimeo.com/{vid}"
    req = urllib.request.Request(oembed, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            d = json.loads(resp.read().decode("utf-8"))
            return {
                "id": vid,
                "status": "alive",
                "title": d.get("title") or "",
                "author": d.get("author_name") or "",
                "thumb": d.get("thumbnail_url") or "",
            }
    except urllib.error.HTTPError as e:
        return {"id": vid, "status": "dead", "reason": f"http_{e.code}"}
    except Exception as e:
        return {"id": vid, "status": "dead", "reason": type(e).__name__}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mirror", action="store_true", help="Save surviving images to media/img/")
    ap.add_argument("--max-total-mb", type=float, default=25.0, help="Skip mirroring if total exceeds this MB")
    ap.add_argument("--workers", type=int, default=16)
    args = ap.parse_args()

    img_urls, yt_ids, vimeo_ids, img_post_counts = scan_db()
    print(f"Found {len(img_urls)} unique non-smiley images, {len(yt_ids)} unique YouTube videos, {len(vimeo_ids)} Vimeo videos.")

    images_res = {}
    image_blobs = {}
    yt_res = {}
    vimeo_res = {}

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        img_futs = {ex.submit(probe_image, u): u for u in img_urls}
        yt_futs = {ex.submit(probe_youtube, vid): vid for vid in yt_ids}
        vm_futs = {ex.submit(probe_vimeo, vid): vid for vid in vimeo_ids}

        for f in concurrent.futures.as_completed(img_futs):
            info, blob = f.result()
            images_res[info["url"]] = info
            if blob is not None:
                image_blobs[info["url"]] = blob

        for f in concurrent.futures.as_completed(yt_futs):
            info = f.result()
            yt_res[info["id"]] = info

        for f in concurrent.futures.as_completed(vm_futs):
            info = f.result()
            vimeo_res[info["id"]] = info

    # Detect duplicate hashes across distinct URLs (classic placeholder banners like Photobucket/Imgur/ImageShack)
    hash_to_urls = defaultdict(list)
    for u, info in images_res.items():
        if info["status"] == "alive":
            hash_to_urls[info["sha256"]].append(u)

    print("\n--- DUPLICATE ALIVE IMAGE HASHES (check for host placeholders!) ---")
    for sha, urls in sorted(hash_to_urls.items(), key=lambda kv: -len(kv[1])):
        if len(urls) >= 2:
            sample = images_res[urls[0]]
            print(f"  {len(urls):3d} URLs | {sample['w']}x{sample['h']} {sample['ext']} {sample['bytes']}B | sha={sha[:12]} | e.g. {urls[0]}")
            if len(urls) >= 2:
                for u2 in urls[1:3]:
                    print(f"        also: {u2}")

    # Flag known Photobucket/host placeholder hashes where 3+ different URLs on the same image host return identical bytes
    placeholder_hosts = ("photobucket.com", "imageshack", "tinypic", "imgur.com", "servimg.com", "twimg.com", "gyazo.com", "puu.sh", "dropbox.com")
    auto_flagged = 0
    for sha, urls in hash_to_urls.items():
        if sha in KNOWN_PLACEHOLDER_HASHES:
            for u in urls:
                images_res[u]["status"] = "placeholder"
                images_res[u]["reason"] = "known_placeholder_hash"
                image_blobs.pop(u, None)
                auto_flagged += 1
        elif len(urls) >= 5 and images_res[urls[0]].get("bytes", 999999) < 5000:
            # Tiny repeated error icons across 5+ distinct URL paths
            paths = {urllib.parse.urlparse(u).path for u in urls}
            if len(paths) >= 5:
                for u in urls:
                    images_res[u]["status"] = "placeholder"
                    images_res[u]["reason"] = f"dup_host_placeholder({len(urls)}x)"
                    image_blobs.pop(u, None)
                    auto_flagged += 1

    alive_imgs = [info for info in images_res.values() if info["status"] == "alive"]
    dead_imgs = [info for info in images_res.values() if info["status"] == "dead"]
    ph_imgs = [info for info in images_res.values() if info["status"] == "placeholder"]
    alive_yt = [info for info in yt_res.values() if info["status"] == "alive"]
    alive_vm = [info for info in vimeo_res.values() if info["status"] == "alive"]

    # Deduplicated total size of surviving images
    unique_blobs = {}
    for info in alive_imgs:
        sha = info["sha256"]
        if sha not in unique_blobs and info["url"] in image_blobs:
            unique_blobs[sha] = (info["ext"], image_blobs[info["url"]])
    total_mb = sum(len(b) for _, b in unique_blobs.values()) / (1024 * 1024)

    print("\n--- SUMMARY ---")
    print(f"Images:  {len(alive_imgs)} alive ({len(unique_blobs)} unique files, {total_mb:.2f} MB), {len(ph_imgs)} placeholders ({auto_flagged} dup-flagged), {len(dead_imgs)} dead")
    print(f"YouTube: {len(alive_yt)} alive / {len(yt_res)} total")
    print(f"Vimeo:   {len(alive_vm)} alive / {len(vimeo_res)} total")

    # Show breakdown of alive image hosts
    alive_hosts = Counter(urllib.parse.urlparse(i["url"]).netloc.lower() for i in alive_imgs)
    print("\nAlive image hosts:", alive_hosts.most_common(15))
    # Show top 10 largest surviving images
    largest = sorted(alive_imgs, key=lambda i: -i["bytes"])[:10]
    print("\nLargest surviving images:")
    for i in largest:
        print(f"  {i['bytes']/1024:7.1f} KB | {i['w']}x{i['h']} {i['ext']} | {i['url']}")

    if args.mirror:
        if total_mb <= args.max_total_mb:
            os.makedirs(MIRROR_DIR, exist_ok=True)
            written = 0
            for sha, (ext, blob) in unique_blobs.items():
                fname = f"{sha[:16]}.{ext}"
                fpath = os.path.join(MIRROR_DIR, fname)
                with open(fpath, "wb") as f:
                    f.write(blob)
                written += 1
            for info in alive_imgs:
                info["local"] = f"media/img/{info['sha256'][:16]}.{info['ext']}"
            print(f"\nMirrored {written} unique images ({total_mb:.2f} MB) to {MIRROR_DIR}")
        else:
            print(f"\nSkipping mirror: {total_mb:.2f} MB exceeds --max-total-mb={args.max_total_mb}")

    manifest = {
        "checked_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "images": images_res,
        "youtube": yt_res,
        "vimeo": vimeo_res,
    }
    with open(MANIFEST_PATH, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    print(f"Wrote {MANIFEST_PATH}")


if __name__ == "__main__":
    main()
