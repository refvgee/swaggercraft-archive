#!/usr/bin/env python3
"""Build a self-contained static website for GitHub Pages from the SQLite archives.

Pure Python stdlib, opens databases read-only (never writes to them):
  swaggercraft.db          - raw forum archive
  swaggercraft_profiles.db - generated user profiles + analytics
  media_status.json        - optional media liveness manifest (from check_media.py)
  media/img/               - optional mirrored surviving images (from check_media.py --mirror)

Usage:
  python build_site.py [--out dist]
"""
import argparse
import json
import os
import re
import shutil
import sqlite3
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
ARCHIVE_DB = os.path.join(HERE, "swaggercraft.db")
PROFILES_DB = os.path.join(HERE, "swaggercraft_profiles.db")
MEDIA_MANIFEST = os.path.join(HERE, "media_status.json")
MEDIA_IMG_DIR = os.path.join(HERE, "media", "img")
WEB_DIR = os.path.join(HERE, "web")


def open_ro(path):
    ap = os.path.abspath(path).replace("\\", "/")
    uri = "file:///" + urllib.parse.quote(ap, safe="/:") + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def clean_body_html(h):
    h = re.sub(r"<script[\s\S]*?</script>", "", h or "", flags=re.I)
    h = re.sub(r"\son\w+\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", "", h, flags=re.I)
    h = re.sub(r"href\s*=\s*([\"'])\s*javascript:[^\"']*\1", 'href="#"', h, flags=re.I)
    return h


def is_smiley_or_ui(url):
    low = (url or "").lower()
    if not low.startswith(("http://", "https://")):
        return True
    if "/smiles/" in low or "2img.net/i/fa/" in low or "illiweb.com" in low:
        return True
    return False


def extract_yt_id(url):
    m = re.search(
        r"(?:youtube(?:-nocookie)?\.com/(?:embed/|v/|shorts/|watch\?(?:[^#\"'\s<>]*&)?v=)|youtu\.be/)([A-Za-z0-9_-]{11})",
        url or "",
        re.I,
    )
    return m.group(1) if m else None


def rewrite_mirrored_imgs(html_str, mirror_map):
    """Replace surviving external <img src=...> with local mirrored paths so threads never link-rot."""
    if not html_str or not mirror_map:
        return html_str

    def repl(m):
        prefix, quote, url = m.group(1), m.group(2), m.group(3)
        local = mirror_map.get(url.strip())
        if local:
            return f"{prefix}{quote}{local}{quote}"
        return m.group(0)

    return re.sub(r'(<img\b[^>]*\bsrc\s*=\s*)(["\'])([^"\']+)\2', repl, html_str, flags=re.I)


def write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    with open(path, "wb") as f:
        f.write(data)
    return len(data)


def load_media_manifest():
    if not os.path.exists(MEDIA_MANIFEST):
        return {"checked_at": "", "images": {}, "youtube": {}, "vimeo": {}}
    with open(MEDIA_MANIFEST, "r", encoding="utf-8") as f:
        return json.load(f)


def build(out_dir):
    arch = open_ro(ARCHIVE_DB)
    has_prof = os.path.exists(PROFILES_DB)
    prof = open_ro(PROFILES_DB) if has_prof else None
    media_manifest = load_media_manifest()

    if os.path.exists(out_dir):
        shutil.rmtree(out_dir)
    os.makedirs(out_dir, exist_ok=True)

    # Copy static frontend shell
    for fname in ("index.html", "app.js"):
        src = os.path.join(WEB_DIR, fname)
        if not os.path.exists(src):
            raise FileNotFoundError(f"Missing web asset: {src}")
        shutil.copy2(src, os.path.join(out_dir, fname))

    # Disable Jekyll on GitHub Pages
    with open(os.path.join(out_dir, ".nojekyll"), "wb") as f:
        f.write(b"")

    # Copy mirrored surviving images if present
    mirrored_count = 0
    mirror_map = {}
    if os.path.isdir(MEDIA_IMG_DIR):
        dst_img_dir = os.path.join(out_dir, "media", "img")
        shutil.copytree(MEDIA_IMG_DIR, dst_img_dir)
        for u, info in media_manifest.get("images", {}).items():
            loc = info.get("local")
            if info.get("status") == "alive" and loc and os.path.exists(os.path.join(HERE, loc)):
                mirror_map[u] = loc
        mirrored_count = len(os.listdir(dst_img_dir))

    # Canonical username casing map
    canon = {}
    if has_prof:
        for r in prof.execute("SELECT username FROM user_profiles"):
            canon[r["username"].lower()] = r["username"]
    for r in arch.execute("SELECT name FROM users"):
        canon.setdefault(r["name"].lower(), r["name"])

    def u(name):
        return canon.get(str(name or "").lower(), name)

    # Counts & metadata
    rng = arch.execute("SELECT MIN(posted_at) a, MAX(posted_at) b FROM posts").fetchone()
    counts = {
        "posts": arch.execute("SELECT COUNT(*) FROM posts").fetchone()[0],
        "topics": arch.execute("SELECT COUNT(*) FROM topics").fetchone()[0],
        "users": arch.execute("SELECT COUNT(*) FROM users").fetchone()[0],
        "forums": arch.execute("SELECT COUNT(*) FROM forums WHERE visible_to_guests=1").fetchone()[0],
        "from": rng["a"],
        "to": rng["b"],
        "profiles": prof.execute("SELECT COUNT(*) FROM user_profiles").fetchone()[0] if has_prof else 0,
        "built_at": (
            (prof.execute("SELECT value FROM main_meta WHERE key='built_at'").fetchone() or {"value": "?"})["value"]
            if has_prof else "?"
        ),
    }

    # Forums
    forums = []
    for r in arch.execute(
        "SELECT f.id, f.slug, f.name, f.visible_to_guests,"
        " (SELECT COUNT(*) FROM posts p JOIN topics t ON t.id=p.topic_id WHERE t.forum_id=f.id) post_count,"
        " (SELECT COUNT(*) FROM topics t WHERE t.forum_id=f.id) topic_count"
        " FROM forums f ORDER BY f.id"
    ):
        forums.append({
            "id": r["id"],
            "slug": r["slug"],
            "name": r["name"],
            "visible": bool(r["visible_to_guests"]),
            "posts": r["post_count"],
            "topics": r["topic_count"],
        })

    # Topics (including actual last_post_at & archived post count)
    topics = []
    topic_forum = {}
    topic_title = {}
    for r in arch.execute(
        "SELECT t.id, t.forum_id, t.title, t.starter, t.listed_replies, t.listed_views, t.last_post_at,"
        " (SELECT MAX(posted_at) FROM posts WHERE topic_id=t.id) last_actual,"
        " (SELECT COUNT(*) FROM posts WHERE topic_id=t.id) archived_posts"
        " FROM topics t ORDER BY t.id"
    ):
        topic_forum[r["id"]] = r["forum_id"]
        topic_title[r["id"]] = r["title"] or ""
        topics.append([
            r["id"],
            r["forum_id"],
            r["title"] or "",
            r["starter"] or "",
            r["listed_replies"],
            r["listed_views"],
            r["last_post_at"] or r["last_actual"] or "",
            r["archived_posts"],
        ])

    # Per-user archive stats (post count, distinct threads, forum breakdown, threads started)
    user_arch_stats = {}
    for r in arch.execute(
        "SELECT lower(author) low, COUNT(*) n, MIN(posted_at) a, MAX(posted_at) b, COUNT(DISTINCT topic_id) tn"
        " FROM posts WHERE author IS NOT NULL GROUP BY lower(author)"
    ):
        user_arch_stats[r["low"]] = {
            "n": r["n"], "a": r["a"], "b": r["b"], "tn": r["tn"],
            "forums": [], "started": [],
        }

    for r in arch.execute(
        "SELECT lower(p.author) low, f.name nm, COUNT(*) nn"
        " FROM posts p JOIN topics t ON t.id=p.topic_id JOIN forums f ON f.id=t.forum_id"
        " WHERE p.author IS NOT NULL GROUP BY lower(p.author), f.name ORDER BY nn DESC"
    ):
        if r["low"] in user_arch_stats:
            user_arch_stats[r["low"]]["forums"].append([r["nm"], r["nn"]])

    for r in arch.execute(
        "SELECT lower(starter) low, id FROM topics WHERE starter IS NOT NULL ORDER BY id DESC"
    ):
        if r["low"] in user_arch_stats and len(user_arch_stats[r["low"]]["started"]) < 30:
            user_arch_stats[r["low"]]["started"].append(r["id"])

    # Profiles & relations
    profiles = []
    if has_prof:
        user_months_map = {}
        for r in prof.execute("SELECT username, month, n FROM user_months ORDER BY month"):
            user_months_map.setdefault(r["username"].lower(), []).append([r["month"], r["n"]])

        quoted_by_map = {}
        for r in prof.execute("SELECT quoted, quoter, n FROM quote_edges ORDER BY n DESC"):
            lst = quoted_by_map.setdefault(r["quoted"].lower(), [])
            if len(lst) < 10:
                lst.append([u(r["quoter"]), r["n"]])

        quotes_map = {}
        for r in prof.execute("SELECT quoter, quoted, n FROM quote_edges ORDER BY n DESC"):
            lst = quotes_map.setdefault(r["quoter"].lower(), [])
            if len(lst) < 10:
                lst.append([u(r["quoted"]), r["n"]])

        co_map = {}
        for r in prof.execute("SELECT a, b, n FROM co_posters ORDER BY n DESC"):
            la, lb = r["a"].lower(), r["b"].lower()
            lst_a = co_map.setdefault(la, [])
            if len(lst_a) < 12:
                lst_a.append([u(r["b"]), r["n"]])
            lst_b = co_map.setdefault(lb, [])
            if len(lst_b) < 12:
                lst_b.append([u(r["a"]), r["n"]])

        post_urls = {}
        for r in arch.execute("SELECT id, topic_id, url FROM posts"):
            post_urls[r["id"]] = (r["topic_id"], r["url"])

        for r in prof.execute("SELECT * FROM user_profiles ORDER BY anonymous ASC, post_count DESC"):
            low = r["username"].lower()
            st = user_arch_stats.get(low, {"n": 0, "a": None, "b": None, "tn": 0, "forums": [], "started": []})
            try:
                aliases = json.loads(r["aliases"] or "[]")
            except ValueError:
                aliases = [r["username"]]
            try:
                real_life = json.loads(r["real_life"] or "[]")
            except ValueError:
                real_life = [r["real_life"]] if r["real_life"] else []
            qp = r["notable_quote_post"]
            qp_tid, qp_url = (post_urls.get(int(qp), (None, None)) if qp and str(qp).isdigit() else (None, None))
            profiles.append({
                "u": r["username"],
                "al": aliases,
                "an": int(r["anonymous"] or 0),
                "rl": r["role"] or "",
                "sm": r["summary"] or "",
                "ps": r["personality"] or "",
                "po": r["positions"] or "",
                "fc": r["faction"] or "",
                "re": real_life,
                "rp": r["reputation"] or "",
                "nq": r["notable_quote"] or "",
                "qp": qp,
                "qt": qp_tid,
                "qu": qp_url or "",
                "ac": r["activity"] or "",
                "cf": r["confidence"] or "",
                "pc": int(r["post_count"] or 0),
                "ts": int(r["topics_started"] or 0),
                "fs": r["first_seen"] or "",
                "ls": r["last_seen"] or "",
                "jd": r["join_date"] or "",
                "lo": r["location"] or "",
                "gi": r["group_id"],
                "gn": r["group_name"] or "",
                "cl": r["color"] or "",
                "sn": r["profile_posts_snapshot"],
                "sf": r["source_file"] or "",
                "an_n": st["n"],
                "an_tn": st["tn"],
                "fr": st["forums"],
                "st": st["started"],
                "mo": user_months_map.get(low, []),
                "qb": quoted_by_map.get(low, []),
                "qm": quotes_map.get(low, []),
                "co": co_map.get(low, []),
            })

    # Analytics / Stats
    months = (
        [[r["month"], r["n"]] for r in prof.execute("SELECT month, n FROM months ORDER BY month")]
        if has_prof else
        [[r["m"], r["n"]] for r in arch.execute(
            "SELECT substr(posted_at,1,7) m, COUNT(*) n FROM posts WHERE posted_at IS NOT NULL GROUP BY 1 ORDER BY 1"
        )]
    )

    stats = {
        "months": months,
        "hot_threads": [
            [r["tid"], r["title"], r["n"]]
            for r in arch.execute(
                "SELECT p.topic_id tid, t.title, COUNT(*) n FROM posts p JOIN topics t ON t.id=p.topic_id"
                " GROUP BY 1 ORDER BY n DESC LIMIT 20"
            )
        ],
        "most_edited": [
            [r["id"], r["topic_id"], r["author"], r["edited_at"] or "", r["edit_times"]]
            for r in arch.execute(
                "SELECT id, topic_id, author, edited_at, edit_times FROM posts"
                " WHERE edit_times IS NOT NULL ORDER BY CAST(edit_times AS INTEGER) DESC, id DESC LIMIT 12"
            )
        ],
        "rivals": (
            [
                [u(r["a"]), u(r["b"]), r["an"], r["bn"]]
                for r in prof.execute(
                    "SELECT e1.quoted a, e1.quoter b, e1.n an, e2.n bn FROM quote_edges e1"
                    " JOIN quote_edges e2 ON e2.quoted=e1.quoter AND e2.quoter=e1.quoted"
                    " WHERE e1.quoted < e1.quoter ORDER BY MIN(e1.n, e2.n) DESC, e1.n DESC LIMIT 15"
                )
            ] if has_prof else []
        ),
        "co_posters": (
            [[u(r["a"]), u(r["b"]), r["n"]] for r in prof.execute("SELECT a, b, n FROM co_posters ORDER BY n DESC LIMIT 15")]
            if has_prof else []
        ),
        "most_quoted": (
            [[u(r["quoted"]), r["t"]] for r in prof.execute("SELECT quoted, SUM(n) t FROM quote_edges GROUP BY 1 ORDER BY t DESC LIMIT 15")]
            if has_prof else []
        ),
        "heaviest_quoters": (
            [[u(r["quoter"]), r["t"]] for r in prof.execute("SELECT quoter, SUM(n) t FROM quote_edges GROUP BY 1 ORDER BY t DESC LIMIT 15")]
            if has_prof else []
        ),
        "domains": (
            [[r["domain"], r["n"]] for r in prof.execute("SELECT domain, n FROM domains ORDER BY n DESC LIMIT 20")]
            if has_prof else []
        ),
        "top_words": (
            [[r["word"], r["n"]] for r in prof.execute("SELECT word, n FROM top_words ORDER BY n DESC LIMIT 120")]
            if has_prof else []
        ),
    }

    core = {
        "counts": counts,
        "forums": forums,
        "topics": topics,
        "profiles": profiles,
        "stats": stats,
    }
    core_bytes = write_json(os.path.join(out_dir, "data", "core.json"), core)

    # All posts + thread HTML chunks + media feed index
    img_meta = media_manifest.get("images", {})
    yt_meta = media_manifest.get("youtube", {})

    posts_arr = []
    threads_by_forum = {}
    media_posts = []

    for r in arch.execute(
        "SELECT id, topic_id, ordinal, author, posted_at, edited_by, edited_at, edit_times, url, body_text, body_html"
        " FROM posts ORDER BY posted_at DESC, id DESC"
    ):
        raw_html = r["body_html"] or ""
        cleaned_html = clean_body_html(raw_html)
        rewritten_html = rewrite_mirrored_imgs(cleaned_html, mirror_map)

        posts_arr.append([
            r["id"],
            r["topic_id"],
            r["ordinal"],
            r["author"] or "",
            r["posted_at"] or "",
            r["edited_by"] or "",
            r["edited_at"] or "",
            r["edit_times"] or "",
            r["url"] or "",
            r["body_text"] or "",
        ])
        fid = topic_forum.get(r["topic_id"], "other")
        f_bucket = threads_by_forum.setdefault(fid, {})
        f_bucket.setdefault(str(r["topic_id"]), []).append([
            r["id"],
            r["ordinal"] or 0,
            rewritten_html,
        ])

        # Extract media items for this post
        items = []
        seen_yt = {}
        # 1. YouTube iframes
        for m in re.finditer(r'<iframe\b[^>]*\bsrc\s*=\s*["\']([^"\']+)["\']', raw_html, re.I):
            vid = extract_yt_id(m.group(1))
            if vid and vid not in seen_yt:
                seen_yt[vid] = "embed"
        # 2. Plain YouTube links
        for m in re.finditer(r'https?://[^\s"\'<>]+', raw_html, re.I):
            vid = extract_yt_id(m.group(0).rstrip(".,);]"))
            if vid and vid not in seen_yt:
                seen_yt[vid] = "link"

        for vid, kind in seen_yt.items():
            info = yt_meta.get(vid, {})
            ok = info.get("status") == "alive"
            item = {"t": "yt", "id": vid, "k": kind, "ok": ok}
            if ok:
                item["ti"] = info.get("title") or ""
                item["ch"] = info.get("author") or ""
            else:
                item["re"] = info.get("reason") or "unavailable"
            items.append(item)

        # 3. Non-smiley images (deduplicated per post)
        seen_imgs = set()
        for m in re.finditer(r'<img\b[^>]*\bsrc\s*=\s*["\']([^"\']+)["\']', raw_html, re.I):
            img_u = m.group(1).strip()
            if is_smiley_or_ui(img_u) or img_u in seen_imgs:
                continue
            seen_imgs.add(img_u)
            info = img_meta.get(img_u, {})
            status = info.get("status") or "unknown"
            ok = status == "alive"
            item = {"t": "img", "u": img_u, "ok": ok}
            if ok:
                item["s"] = mirror_map.get(img_u, info.get("fetched_url") or img_u)
                item["m"] = img_u in mirror_map
                if info.get("w") and info.get("h"):
                    item["w"] = info["w"]
                    item["h"] = info["h"]
            else:
                item["st"] = status
                item["re"] = info.get("reason") or status
            items.append(item)

        if items:
            snip_raw = re.sub(r"\s+", " ", (r["body_text"] or "")).strip()
            # Drop boilerplate "[image] https://..." prefix when body_text is only the image URL
            if snip_raw.startswith("[image] "):
                snip_raw = ""
            media_posts.append({
                "pid": r["id"],
                "tid": r["topic_id"],
                "fid": fid if isinstance(fid, int) else 0,
                "ti": topic_title.get(r["topic_id"], ""),
                "au": r["author"] or "",
                "at": r["posted_at"] or "",
                "sn": snip_raw[:220],
                "it": items,
            })

    posts_bytes = write_json(os.path.join(out_dir, "data", "posts.json"), posts_arr)

    media_obj = {
        "checked_at": media_manifest.get("checked_at", ""),
        "mirrored_files": mirrored_count,
        "posts": media_posts,
    }
    media_bytes = write_json(os.path.join(out_dir, "data", "media.json"), media_obj)

    # Sort each thread's HTML posts by (ordinal, id) and write per-forum chunk
    thread_bytes = 0
    for fid, tmap in threads_by_forum.items():
        cleaned_tmap = {}
        for tid_str, items in tmap.items():
            items.sort(key=lambda x: (x[1], x[0]))
            cleaned_tmap[tid_str] = [[pid, html_str] for pid, _, html_str in items]
        thread_bytes += write_json(
            os.path.join(out_dir, "data", "threads", f"f_{fid}.json"),
            cleaned_tmap,
        )

    arch.close()
    if prof:
        prof.close()

    print(f"Built static site in {out_dir}/")
    print(f"  data/core.json:      {core_bytes / 1024:.1f} KB")
    print(f"  data/posts.json:     {posts_bytes / 1024:.1f} KB ({len(posts_arr)} posts)")
    print(f"  data/media.json:     {media_bytes / 1024:.1f} KB ({len(media_posts)} posts with media)")
    print(f"  data/threads/*.json: {thread_bytes / 1024:.1f} KB ({len(threads_by_forum)} forum chunks)")
    print(f"  media/img/:          {mirrored_count} mirrored image files")


def main():
    ap = argparse.ArgumentParser(description="Build static GitHub Pages site for SwaggerCraft archive.")
    ap.add_argument("--out", default=os.path.join(HERE, "dist"), help="Output directory (default: ./dist)")
    args = ap.parse_args()
    build(args.out)


if __name__ == "__main__":
    main()
