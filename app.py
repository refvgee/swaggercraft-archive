#!/usr/bin/env python3
"""Read-only web browser for the SwaggerCraft forum archive.

Pure Python stdlib (http.server + sqlite3), no dependencies.
Databases opened read-only, never written:
  swaggercraft.db          - raw forum archive
  swaggercraft_profiles.db - generated user profiles + analytics (optional;
                             the app degrades gracefully without it)

Run:  python app.py [--port 8765]
"""
import argparse
import datetime
import html
import json
import os
import re
import sqlite3
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ARCHIVE_DB = os.path.join(HERE, "swaggercraft.db")
PROFILES_DB = os.path.join(HERE, "swaggercraft_profiles.db")
PAGE_SIZE = 50

# snippet sentinels (never appear in real text; become <mark></mark> after escaping)
O, C = "\u0001", "\u0002"

CSS = """
body{font-family:'Segoe UI',Arial,sans-serif;background:#f5f4ef;color:#222;margin:0}
.wrap{max-width:1100px;margin:0 auto;padding:10px 16px 40px}
nav{background:#262b33;color:#eee;padding:8px 0}
nav a{color:#cfe3d7;text-decoration:none;margin-right:16px;font-size:14px}
nav a:hover{color:#fff;text-decoration:underline}
nav .brand{color:#fff;font-weight:700;font-family:Georgia,serif}
h1{font-family:Georgia,serif;font-size:26px;margin:18px 0 6px}
h2{font-family:Georgia,serif;font-size:20px;margin:18px 0 6px}
h3{font-size:15px;margin:14px 0 4px;color:#333}
.card{background:#fff;border:1px solid #d8d6cc;border-radius:6px;padding:12px 16px;
margin:12px 0;box-shadow:0 1px 2px rgba(0,0,0,.05)}
table{border-collapse:collapse;width:100%}
th,td{padding:5px 8px;border-bottom:1px solid #e8e6de;font-size:14px;vertical-align:top;text-align:left}
th{background:#f0efe7}
tr:hover td{background:#fbfaf3}
input,select{font:inherit;padding:4px 6px;border:1px solid #b5b2a8;border-radius:3px;background:#fff}
.btn{background:#3c5a4c;border:1px solid #2c4a3c;color:#fff;cursor:pointer;padding:5px 14px;
display:inline-block;text-decoration:none;font-size:14px;border-radius:3px}
.btn:hover{background:#2c4a3c}
.modes{margin:6px 0;font-size:13px;color:#555}
.small{font-size:12px;color:#666}
.mono{font-family:Consolas,monospace;font-size:12px}
mark{background:#ffe9a0;padding:0 1px}
.post{border-bottom:1px solid #ddd8c8;padding:12px 4px}
.post.hl{background:#fff6d9;border-left:4px solid #b8860b;padding-left:10px}
.postmeta{font-size:12px;color:#555;margin-bottom:6px}
.postmeta a{color:#1a5276}
.body{line-height:1.5;overflow-wrap:break-word}
.body img{max-width:100%;height:auto}
.body [class*=quote],.body [class*=code]{border-left:3px solid #99a;background:#f4f5f7;
padding:6px 10px;margin:6px 0;font-size:13px;max-width:100%;overflow:auto}
.pill{display:inline-block;background:#e8e6da;border-radius:10px;padding:1px 9px;
font-size:12px;color:#444;margin:0 4px 4px 0}
a.user{text-decoration:none;border-bottom:1px dotted #777;color:#155a86;font-weight:600}
a.user:hover{color:#0a3a5c;border-bottom-style:solid}
.snip{font-size:13px;color:#333}
.pager{margin:12px 0;font-size:13px}
.pager a{margin-right:10px}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:0 26px}
@media(max-width:800px){.grid2{grid-template-columns:1fr}}
.kv td:first-child{color:#666;width:200px;font-size:13px}
.tag{display:inline-block;margin:2px 5px 2px 0;background:#eef1e8;border-radius:3px;
padding:1px 7px;font-size:12px;color:#345}
.tag:hover{background:#dde5d4}
blockquote.q{border-left:3px solid #b8860b;background:#fbf7e8;margin:8px 0;padding:8px 12px;
font-style:italic}
.bigsearch input[type=text]{width:68%;padding:8px 10px}
.barlbl{font-size:10px;fill:#555}
form.filters{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:10px 0 0}
.note{background:#fdf6d8;border:1px solid #e4d894;border-radius:4px;padding:8px 12px;font-size:13px}
footer{margin-top:30px;font-size:12px;color:#777;border-top:1px solid #ddd7c8;padding-top:10px}
"""


def esc(s):
    return html.escape(str("" if s is None else s), quote=True)


def fmt_dt(s):
    return (s or "").replace("T", " ")


def like_escape(s):
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def mark_snip(s):
    if s is None:
        return ""
    return esc(s).replace(O, "<mark>").replace(C, "</mark>")


def tokenize_fts(q):
    toks = [t for t in re.findall(r"\w+", q, re.UNICODE)
            if t.upper() not in ("AND", "OR", "NOT", "NEAR")]
    return " AND ".join('"%s"' % t for t in toks)


def highlight_text_nodes(text_html, term):
    """Wrap matches of `term` in <mark>, skipping HTML tags."""
    if not term:
        return text_html
    try:
        pat = re.compile(re.escape(term), re.I)
    except re.error:
        return text_html
    out = []
    for i, part in enumerate(re.split(r"(<[^>]*>)", text_html)):
        out.append(part if i % 2 else
                   pat.sub(lambda m: "<mark>" + m.group(0) + "</mark>", part))
    return "".join(out)


class Store:
    def __init__(self):
        self.arch = self._open(ARCHIVE_DB)
        self.has_prof = os.path.exists(PROFILES_DB)
        self.prof = self._open(PROFILES_DB) if self.has_prof else None
        self.canon = {}
        if self.has_prof:
            for r in self.prof.execute("SELECT username FROM user_profiles"):
                self.canon[r["username"].lower()] = r["username"]
        for r in self.arch.execute("SELECT name FROM users"):
            self.canon.setdefault(r["name"].lower(), r["name"])

    @staticmethod
    def _open(path):
        ap = os.path.abspath(path).replace("\\", "/")
        uri = "file:///" + urllib.parse.quote(ap, safe="/:") + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.create_function(
            "regexp", 2,
            lambda p, v: 0 if v is None else int(bool(re.search(p, v, re.I))),
            deterministic=True)
        return conn

    def u(self, name):
        return self.canon.get(str(name or "").lower(), name)

    def counts(self):
        c = lambda conn, s: conn.execute(s).fetchone()[0]
        out = {
            "posts": c(self.arch, "SELECT COUNT(*) FROM posts"),
            "topics": c(self.arch, "SELECT COUNT(*) FROM topics"),
            "users": c(self.arch, "SELECT COUNT(*) FROM users"),
            "forums": c(self.arch, "SELECT COUNT(*) FROM forums WHERE visible_to_guests=1"),
            "range": self.arch.execute(
                "SELECT MIN(posted_at) a, MAX(posted_at) b FROM posts").fetchone(),
        }
        if self.has_prof:
            out["profiles"] = c(self.prof, "SELECT COUNT(*) FROM user_profiles")
            out["built_at"] = (self.prof.execute(
                "SELECT value FROM main_meta WHERE key='built_at'").fetchone() or {"value": "?"})["value"]
        return out


S = None


def page(title, active, body):
    nav_items = [("/", "Home"), ("/search", "Search"), ("/forums", "Forums"),
                 ("/users", "Users"), ("/browse", "Timeline"), ("/stats", "Stats"),
                 ("/random", "Random"), ("/about", "About")]
    nav = "".join('<a href="%s"%s>%s</a>'
                  % (u, ' style="color:#fff"' if u == active else "", t)
                  for u, t in nav_items)
    built = ""
    try:
        built = esc((S.counts().get("built_at") or "?").split("T")[0])
    except Exception:
        pass
    return ("<!DOCTYPE html><html><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width, initial-scale=1'>"
            "<title>%s \u2013 SwaggerCraft archive</title><style>%s</style></head><body>"
            "<nav><div class='wrap'><span class='brand'>SwaggerCraft archive</span> %s"
            "</div></nav><div class='wrap'>%s<footer>Static, read-only mirror of "
            "swaggercraft.forumotion.com (the SwaggerCraft Minecraft server forum; "
            "last post 2012-10-19). Built %s.</footer></div></body></html>"
            % (esc(title), CSS, nav, body, built))


def user_link(name):
    if not name:
        return "(unknown)"
    return "<a class='user' href='/u/%s'>%s</a>" % (
        urllib.parse.quote(str(name)), esc(name))


def topic_link(tid, title):
    return "<a href='/t/%d'>%s</a>" % (tid, esc(title))


def pager(base_qs, page_no, total, per=PAGE_SIZE):
    pages = max(1, (total + per - 1) // per)
    parts = []
    if page_no > 1:
        parts.append("<a href='%s%d'>&laquo; prev</a>" % (base_qs, page_no - 1))
    parts.append("<span class='small'>page %d / %d &middot; %s matches</span>"
                 % (page_no, pages, "{:,}".format(total)))
    if page_no < pages:
        parts.append("<a href='%s%d'>next &raquo;</a>" % (base_qs, page_no + 1))
    return "<div class='pager'>%s</div>" % " ".join(parts)


def qs_build(params, **over):
    merged = {k: v[0] for k, v in params.items() if v and v[0] != ""}
    merged.update({k: str(v) for k, v in over.items() if v != ""})
    merged.pop("page", None)
    return "?" + urllib.parse.urlencode(merged) + "&page="


def fts_run(conn, sql, params, q):
    """execute; on fts5 syntax error retry with words-only query."""
    try:
        return conn.execute(sql, params).fetchall(), None
    except sqlite3.OperationalError as e:
        if "fts5" not in str(e):
            raise
    try:
        retry = [tokenize_fts(q) if p is q else p for p in params]
        return conn.execute(sql, retry).fetchall(), \
            "query used FTS syntax characters - searched as plain words instead"
    except sqlite3.OperationalError:
        return [], "invalid search query"


# ------------------------------------------------------------------ search core

def body_filters(params, alias_p="p", alias_t="t"):
    conds, args = [], []
    P, T = alias_p, alias_t
    if not params.get("forum", [""])[0] and params.get("f", [""])[0].isdigit():
        params["forum"] = params["f"]  # accept /f/<id> pages' short param name
    if params.get("tid", [""])[0].isdigit():
        conds.append("%s.topic_id=?" % P); args.append(int(params["tid"][0]))
    if params.get("user", [""])[0]:
        conds.append("lower(%s.author)=lower(?)" % P); args.append(params["user"][0])
    if re.match(r"^\d{4}-\d{2}$", params.get("month", [""])[0]):
        conds.append("substr(%s.posted_at,1,7)=?" % P)
        args.append(params["month"][0])
    if re.match(r"^\d{4}-\d{2}-\d{2}$", params.get("from", [""])[0]):
        conds.append("%s.posted_at>=?" % P); args.append(params["from"][0])
    if re.match(r"^\d{4}-\d{2}-\d{2}$", params.get("to", [""])[0]):
        conds.append("%s.posted_at<=?" % P); args.append(params["to"][0] + "T23:59")
    if params.get("forum", [""])[0].isdigit():
        conds.append("%s.forum_id=?" % T); args.append(int(params["forum"][0]))
    return conds, args


def search_body(q, params, limit, offset, count=False, only_op=False):
    conds, args = ["posts_fts MATCH ?"], [q]
    extra, eargs = body_filters(params)
    conds += extra; args += eargs
    if only_op:
        conds.append("p.ordinal=1")
    where = " AND ".join(conds)
    froms = ("FROM posts_fts JOIN posts p ON p.id=posts_fts.rowid "
             "JOIN topics t ON t.id=p.topic_id ")
    sort = params.get("sort", ["relevance"])[0]
    order = {"newest": "p.posted_at DESC", "oldest": "p.posted_at ASC"}.get(sort, "rank")
    sql = ("SELECT p.id pid,p.topic_id tid,p.author au,p.posted_at at,p.ordinal ord,"
           "t.title title,snippet(posts_fts,0,'" + O + "','" + C + "',' \u22ef ',26) snip "
           + froms + "WHERE " + where + " ORDER BY " + order + " LIMIT ? OFFSET ?")
    rows, warn = fts_run(S.arch, sql, args + [limit, offset], q)
    total = 0
    if count and rows:
        total = S.arch.execute("SELECT COUNT(*) " + froms + "WHERE " + where,
                               args).fetchone()[0]
    return rows, total, warn


def search_titles(q, params, limit):
    if not S.has_prof:
        return [], None
    if not params.get("forum", [""])[0] and params.get("f", [""])[0].isdigit():
        params["forum"] = params["f"]
    rows, warn = fts_run(S.prof,
                         "SELECT rowid tid, snippet(topics_fts,0,'" + O + "','" + C +
                         "',' \u22ef ',20) snip FROM topics_fts "
                         "WHERE topics_fts MATCH ? ORDER BY rank LIMIT ?",
                         [q, limit], q)
    if not rows:
        return [], warn
    ids = [r["tid"] for r in rows]
    meta = {r["id"]: r for r in S.arch.execute(
        "SELECT id,forum_id,title,starter,listed_replies,listed_views,last_post_at "
        "FROM topics WHERE id IN (%s)" % ",".join("?" * len(ids)), ids)}
    out = []
    for r in rows:
        m = meta.get(r["tid"])
        if not m:
            continue
        if params.get("forum", [""])[0].isdigit() and m["forum_id"] != int(params["forum"][0]):
            continue
        if params.get("user", [""])[0] and (m["starter"] or "").lower() != params["user"][0].lower():
            continue
        out.append((m, r["snip"]))
        if len(out) >= limit:
            break
    return out, warn


def search_authors(q, params, limit):
    if not S.has_prof:
        return []
    like = "%" + like_escape(q) + "%"
    return list(S.prof.execute(
        "SELECT username,role,post_count,topics_started,group_name,join_date,"
        "location,substr(summary,1,140) summary FROM user_profiles WHERE username LIKE ? "
        "ESCAPE '\\' ORDER BY CASE WHEN lower(username)=lower(?) THEN 0 ELSE 1 END, "
        "post_count DESC LIMIT ?", (like, q, limit)))


def search_profiles(q, params, limit):
    if not S.has_prof:
        return [], None
    rows, warn = fts_run(S.prof,
                         "SELECT p.username username,p.role role,p.post_count n,"
                         "snippet(profile_fts,1,'" + O + "','" + C + "',' \u22ef ',22) snip "
                         "FROM profile_fts JOIN user_profiles p ON p.rowid=profile_fts.rowid "
                         "WHERE profile_fts MATCH ? ORDER BY rank LIMIT ?", [q, limit], q)
    return rows, warn


def search_regex(q, params, limit):
    conds, args = body_filters(params)
    where = "".join(" AND " + x for x in conds)
    err = None
    try:
        body = S.arch.execute(
            "SELECT p.id pid,p.topic_id tid,p.author au,p.posted_at at,t.title title,"
            "substr(p.body_text,1,220) body FROM posts p JOIN topics t ON t.id=p.topic_id "
            "WHERE p.body_text regexp ?" + where + " ORDER BY p.posted_at DESC LIMIT ?",
            [q] + args + [limit]).fetchall()
    except sqlite3.OperationalError:
        body, err = [], "invalid regular expression"
    try:
        titles = S.arch.execute(
            "SELECT id tid,title FROM topics WHERE title regexp ? ORDER BY id DESC LIMIT ?",
            (q, limit)).fetchall()
    except sqlite3.OperationalError:
        titles = []
    users = []
    try:
        if S.has_prof:
            users = S.prof.execute(
                "SELECT username FROM user_profiles WHERE username regexp ? "
                "ORDER BY username LIMIT 30", (q,)).fetchall()
    except sqlite3.OperationalError:
        pass
    return body, titles, users, err


MODES = [
    ("all", "Everything (titles + bodies + users + profiles)"),
    ("body", "All post bodies (full text)"),
    ("title", "Thread titles only"),
    ("titleop", "Titles + first posts of threads"),
    ("author", "Usernames"),
    ("profile", "Generated user profiles"),
    ("regex", "Regex over body, title, username"),
]


def render_search(q, mode, params):
    if mode not in dict(MODES):
        mode = "all"
    page_no = max(1, int(params.get("page", ["1"])[0] or 1))
    off = (page_no - 1) * PAGE_SIZE
    chips = "".join("<span class='pill'>%s: %s</span>" % (k, esc(params[k][0]))
                    for k in ("forum", "user", "month", "from", "to", "tid")
                    if params.get(k, [""])[0])
    forum_opts = "".join("<option value=%d%s>%s</option>"
                         % (fid, " selected" if str(fid) == params.get("forum", [""])[0] else "",
                            esc(nm))
                         for fid, nm in S.arch.execute(
                             "SELECT id,name FROM forums WHERE visible_to_guests=1 ORDER BY name"))
    form = ("<div class='card bigsearch'><form method=get action=/search>"
            "<input type=text name=q value='%s' placeholder='search everything...' autofocus>"
            " <select name=mode>%s</select> <button class=btn>Search</button>"
            "<div class='filters'><select name=forum><option value=''>all forums</option>%s</select>"
            "<input type=text name=user placeholder='username' value='%s'>"
            "<input type=text name=month placeholder='YYYY-MM' size=8 value='%s'>"
            "<input type=text name=from placeholder='from YYYY-MM-DD' size=13>"
            "<input type=text name=to placeholder='to YYYY-MM-DD' size=13>"
            "<input type=text name=tid placeholder='topic id' size=7 value='%s'>"
            "<select name=sort><option value=relevance>sort: relevance</option>"
            "<option value=newest>sort: newest</option><option value=oldest>sort: oldest</option>"
            "</select> <button class=btn>Refine</button></div>"
            "<div class='modes'>%s</div></form></div>") % (
        esc(q),
        "".join("<option value='%s'%s>%s</option>"
                % (m, " selected" if m == mode else "", t) for m, t in MODES),
        forum_opts, esc(params.get("user", [""])[0]), esc(params.get("month", [""])[0]),
        esc(params.get("tid", [""])[0]),
        chips or ("every word of every post is searchable; FTS syntax supported: "
                  "<span class='mono'>exact</span> · <span class='mono'>\"exact phrase\"</span> · "
                  "<span class='mono'>word AND word</span> · <span class='mono'>word NOT word</span> · "
                  "<span class='mono'>prefi*</span> · filters: forum / user / month / date range / "
                  "restrict to one thread (topic id)"))

    if not q:
        return page("Search", "/search", "<h1>Search</h1>" + form)

    base_p = qs_build(params, q=q, mode=(mode if mode != "all" else ""), page="")
    base_m = qs_build(params, q=q, mode="", page="")
    sections, warn = [], ""

    if mode == "all":
        body, tb, w = search_body(q, params, 7, 0, count=True)
        warn = warn or w
        titles, w = search_titles(q, params, 7); warn = warn or w
        ops, _, w = search_body(q, params, 7, 0, only_op=True); warn = warn or w
        profs, w = search_profiles(q, params, 7); warn = warn or w
        auth = search_authors(q, params, 7)
        if titles:
            sections.append("<h3>Threads by title (%d)</h3><ul>%s</ul><p><a href='%s'>more &rarr;</a></p>"
                            % (len(titles),
                               "".join("<li>%s <span class='small'>by %s &middot; last post %s</span></li>"
                                       % (topic_link(m["id"], m["title"]), user_link(m["starter"]),
                                          fmt_dt(m["last_post_at"])) for m, sn in titles),
                               base_m + "title"))
        if body:
            sections.append("<h3>Post bodies (%s)</h3>%s<p><a href='%s'>more &rarr;</a></p>"
                            % ("{:,}".format(tb),
                               "".join("<div style='margin:6px 0'>%s <span class='small'>by %s in %s"
                                       " &middot; %s &middot; <a class='small' href='/t/%d#pid%d'>open"
                                       " &amp; highlight</a></span><br><span class='snip'>%s</span></div>"
                                       % (topic_link(r["tid"], r["title"]), user_link(r["au"]),
                                          fmt_dt(r["at"]), esc(post_ext_label(r["pid"])),
                                          r["tid"], r["pid"], mark_snip(r["snip"]))
                                    for r in body),
                               base_m + "body"))
        if ops:
            sections.append("<h3>Threads whose first post matches (%d)</h3><ul>%s</ul>"
                            "<p><a href='%s'>more &rarr;</a></p>"
                            % (len(ops),
                               "".join("<li>%s <span class='small'>OP by %s &middot; %s</span> "
                                       "<span class='snip'>%s</span></li>"
                                       % (topic_link(r["tid"], r["title"]), user_link(r["au"]),
                                          fmt_dt(r["at"]), mark_snip(r["snip"])) for r in ops),
                               base_m + "titleop"))
        if profs:
            sections.append("<h3>Generated profiles (%d)</h3><ul>%s</ul><p><a href='%s'>more &rarr;</a></p>"
                            % (len(profs),
                               "".join("<li>%s <span class='snip'>%s</span></li>"
                                       % (user_link(r["username"]), mark_snip(r["snip"]))
                                       for r in profs), base_m + "profile"))
        if auth:
            sections.append("<h3>Usernames (%d)</h3><p>%s</p>"
                            % (len(auth), " &middot; ".join(
                                "%s <span class='pill'>%s</span>"
                                % (user_link(r["username"]), r["post_count"]) for r in auth)))
    elif mode == "body":
        rows, total, warn = search_body(q, params, PAGE_SIZE, off, count=True)
        if rows:
            inner = "".join(
                "<div class='post' style='padding:10px 2px'>"
                "<div class='postmeta'>%s &middot; by %s &middot; %s &middot; reply #%s "
                "&middot; <a href='/t/%d#pid%d'>open &amp; highlight</a> "
                "&middot; <a href='%s'>live-site permalink</a></div>"
                "<div class='snip'>%s</div></div>"
                % (topic_link(r["tid"], r["title"]), user_link(r["au"]), fmt_dt(r["at"]),
                   esc(r["ord"]), r["tid"], r["pid"], esc(post_ext(r["pid"])),
                   mark_snip(r["snip"])) for r in rows)
            sections.append(inner + pager(base_p, page_no, total))
    elif mode == "title":
        hits, warn = search_titles(q, params, 300)
        if hits:
            sections.append("<table><tr><th>thread</th><th>started by</th><th>replies</th>"
                            "<th>last post</th></tr>%s</table>"
                            % "".join("<tr><td>%s<br><span class='small'>%s</span></td>"
                                      "<td>%s</td><td>%s</td><td>%s</td></tr>"
                                      % (topic_link(m["id"], m["title"]), mark_snip(sn),
                                         user_link(m["starter"]), esc(m["listed_replies"]),
                                         fmt_dt(m["last_post_at"])) for m, sn in hits))
    elif mode == "titleop":
        hits, warn = search_titles(q, params, 150)
        ops, _, w2 = search_body(q, params, 150, 0, only_op=True)
        warn = warn or w2
        if hits:
            sections.append("<h3>Threads by title (%d)</h3><ul>%s</ul>"
                            % (len(hits), "".join(
                                "<li>%s <span class='small'>by %s &middot; %s</span></li>"
                                % (topic_link(m["id"], m["title"]), user_link(m["starter"]),
                                   esc(sn)) for m, sn in hits)))
        if ops:
            sections.append("<h3>Threads whose first post matches (%d)</h3><ul>%s</ul>"
                            % (len(ops), "".join(
                                "<li>%s <span class='small'>OP by %s &middot; %s</span><br>"
                                "<span class='snip'>%s</span></li>"
                                % (topic_link(r["tid"], r["title"]), user_link(r["au"]),
                                   fmt_dt(r["at"]), mark_snip(r["snip"])) for r in ops)))
    elif mode == "author":
        rows = search_authors(q, params, 200)
        if rows:
            sections.append("<table><tr><th>user</th><th>role</th><th>posts</th><th>threads</th>"
                            "<th>group</th><th></th></tr>%s</table>"
                            % "".join("<tr><td>%s</td><td>%s</td><td>%d</td><td>%d</td>"
                                      "<td>%s</td><td class='small'>%s</td></tr>"
                                      % (user_link(r["username"]), esc(r["role"]),
                                         r["post_count"], r["topics_started"],
                                         esc(r["group_name"] or "-"), esc(r["summary"]))
                                      for r in rows))
    elif mode == "profile":
        rows, warn = search_profiles(q, params, 200)
        sections.append("".join(
            "<div style='margin:10px 0'><b>%s</b> <span class='pill'>%s</span> "
            "<span class='small'>%d posts</span><br><span class='snip'>%s</span> "
            "<a class='small' href='/u/%s'>full profile &rarr;</a></div>"
            % (user_link(r["username"]), esc(r["role"]), r["n"], mark_snip(r["snip"]),
               urllib.parse.quote(r["username"])) for r in rows))
    elif mode == "regex":
        body, titles, users, err = search_regex(q, params, PAGE_SIZE)
        warn = err or ""
        if users:
            sections.append("<h3>Usernames (%d)</h3><p>%s</p>"
                            % (len(users), " ".join(user_link(r["username"]) for r in users)))
        if titles:
            sections.append("<h3>Thread titles (%d)</h3><ul>%s</ul>"
                            % (len(titles), "".join(
                                "<li>%s</li>" % topic_link(r["tid"], r["title"]) for r in titles)))
        if body:
            sections.append("<h3>Post bodies (%d, newest first)</h3>%s" % (len(body), "".join(
                "<div class='post' style='padding:10px 2px'><div class='postmeta'>%s &middot; "
                "%s &middot; %s &middot; <a href='/t/%d#pid%d'>open &amp; highlight</a></div>"
                "<div class='snip'>%s</div></div>"
                % (topic_link(r["tid"], r["title"]), fmt_dt(r["at"]), user_link(r["au"]),
                   r["tid"], r["pid"], highlight_text_nodes(esc(r["body"]), q))
                for r in body)))
    box = ("<div class='note'>%s</div>" % esc(warn)) if warn else ""
    inner = (box + "<div class='card'>%s</div>" % "".join(sections)) if sections \
        else box + "<div class='card'>nothing found.</div>"
    return page("Search: " + q, "/search", "<h1>Search</h1>" + form + inner)


def post_ext(pid):
    r = S.arch.execute("SELECT url FROM posts WHERE id=?", (pid,)).fetchone()
    return r["url"] if r else "#"


def post_ext_label(pid):
    return "p%d" % pid


# ------------------------------------------------------------------ pages

def render_home():
    c = S.counts()
    frows = []
    for fid, name, np, nt in S.arch.execute(
            "SELECT f.id, f.name,"
            " (SELECT COUNT(*) FROM posts p JOIN topics t ON t.id=p.topic_id WHERE t.forum_id=f.id),"
            " (SELECT COUNT(*) FROM topics t WHERE t.forum_id=f.id)"
            " FROM forums f WHERE f.visible_to_guests=1 ORDER BY 3 DESC"):
        frows.append("<tr><td><a href='/f/%d'>%s</a></td><td>%s</td><td>%s</td></tr>"
                     % (fid, esc(name), np, nt))
    for fid, name in S.arch.execute(
            "SELECT id,name FROM forums WHERE visible_to_guests=0 ORDER BY id"):
        frows.append("<tr><td><span class='small'>%s (f%d) &mdash; login-only, not archived</span>"
                     "</td><td colspan=2 class='small'>&mdash;</td></tr>" % (esc(name), fid))
    if S.has_prof:
        top_src = S.prof.execute(
            "SELECT username,role,post_count FROM user_profiles WHERE anonymous=0 "
            "ORDER BY post_count DESC LIMIT 10")
    else:
        top_src = S.arch.execute(
            "SELECT author username,'(profiles not built)' role,COUNT(*) post_count FROM posts "
            "WHERE author IS NOT NULL AND author<>'Guest' GROUP BY author "
            "ORDER BY post_count DESC LIMIT 10")
    top10 = "".join("<tr><td>%s</td><td>%s</td><td>%d</td></tr>"
                    % (user_link(r["username"]), esc(r["role"]), r["post_count"])
                    for r in top_src)
    return page("Home", "/", """<h1>SwaggerCraft forum archive</h1>
<p class=small>Complete read-only mirror of swaggercraft.forumotion.com &mdash; the forum of the
SwaggerCraft Minecraft faction server. <b>%(posts)s</b> posts in <b>%(topics)s</b> threads across
<b>%(forums)s</b> forums, %(from)s &rarr; %(to)s. <b>%(users)s</b> members.
Every word of every post is searchable &mdash; unlike the original site, which only searched titles.</p>
<div class='card bigsearch'><form method=get action=/search>
<input type=text name=q placeholder='search everything... (e.g. "candib raided")' autofocus>
<button class=btn>Search</button> <a class=btn href='/search'>advanced search</a>
<span class=small> &middot; <a href='/random'>random thread</a></span></form></div>
<div class='grid2'><div><h2>Forums</h2>
<table><tr><th></th><th>posts</th><th>threads</th></tr>%(frows)s</table></div>
<div><h2>Most active members</h2>
<table><tr><th>user</th><th>role (AI-assigned)</th><th>posts</th></tr>%(top10)s</table>
<p><a class=btn href='/users'>all members &rarr;</a> <a class=btn href='/stats'>stats &amp; graphs &rarr;</a>
<a class=btn href='/browse'>timeline &rarr;</a></p></div></div>""" % {
        "posts": "{:,}".format(c["posts"]), "topics": c["topics"], "forums": c["forums"],
        "users": c["users"], "frows": "".join(frows), "top10": top10,
        "from": fmt_dt(c["range"]["a"]).split(" ")[0],
        "to": fmt_dt(c["range"]["b"]).split(" ")[0]})


def render_forums_list():
    rows = []
    for fid, name, np, nt in S.arch.execute(
            "SELECT f.id,f.name,"
            " (SELECT COUNT(*) FROM posts p JOIN topics t ON t.id=p.topic_id WHERE t.forum_id=f.id),"
            " (SELECT COUNT(*) FROM topics t WHERE t.forum_id=f.id) FROM forums f "
            "WHERE f.visible_to_guests=1 ORDER BY f.name"):
        rows.append("<tr><td><a href='/f/%d'>%s</a></td><td>%s</td><td>%s</td></tr>"
                    % (fid, esc(name), np, nt))
    for fid, name in S.arch.execute(
            "SELECT id,name FROM forums WHERE visible_to_guests=0 ORDER BY id"):
        rows.append("<tr><td><span class='small'>%s (f%d)</span></td>"
                    "<td colspan=2 class='small'>login-only &mdash; archive with --cookie to include</td></tr>"
                    % (esc(name), fid))
    return page("Forums", "/forums", "<h1>Forums</h1><div class='card'><table>"
                "<tr><th>forum</th><th>posts archived</th><th>threads</th></tr>%s</table></div>"
                % "".join(rows))


def render_forum(fid, params):
    f = S.arch.execute("SELECT * FROM forums WHERE id=?", (fid,)).fetchone()
    if not f:
        return None
    page_no = max(1, int(params.get("page", ["1"])[0] or 1))
    total = S.arch.execute("SELECT COUNT(*) FROM topics WHERE forum_id=?", (fid,)).fetchone()[0]
    rows = S.arch.execute(
        "SELECT t.*, (SELECT MAX(posted_at) FROM posts WHERE topic_id=t.id) last_actual "
        "FROM topics t WHERE t.forum_id=? ORDER BY COALESCE(last_post_at,last_actual) DESC, "
        "t.id DESC LIMIT ? OFFSET ?",
        (fid, PAGE_SIZE, (page_no - 1) * PAGE_SIZE)).fetchall()
    trs = "".join("<tr><td>%s<br><span class='small'>started by %s &middot; last post %s</span></td>"
                  "<td style='width:70px'>%s</td><td style='width:70px'>%s</td></tr>"
                  % (topic_link(r["id"], r["title"]), user_link(r["starter"]),
                     fmt_dt(r["last_post_at"] or r["last_actual"]),
                     esc(r["listed_replies"]), esc(r["listed_views"])) for r in rows)
    return page(f["name"], "/forums",
                "<div class='small'><a href='/forums'>all forums</a></div>"
                "<h1><a href='/f/%d'>%s</a></h1><p class=small>"
                "<a href='/search?mode=body&forum=%d'>search all posts in this forum</a></p>"
                "<div class='card'><table><tr><th>thread</th><th>replies</th><th>views</th></tr>"
                "%s</table>%s</div>"
                % (fid, esc(f["name"]), fid, trs, pager("?page=", page_no, total)))


def clean_body_html(h):
    h = re.sub(r"<script[\s\S]*?</script>", "", h or "", flags=re.I)
    h = re.sub(r"\son\w+\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", "", h, flags=re.I)
    return h


def render_thread(tid, params):
    t = S.arch.execute("SELECT * FROM topics WHERE id=?", (tid,)).fetchone()
    if not t:
        return None
    posts = S.arch.execute(
        "SELECT * FROM posts WHERE topic_id=? ORDER BY ordinal, id", (tid,)).fetchall()
    hl = params.get("hl", [""])[0]
    term = params.get("q", [""])[0]
    fname = S.arch.execute("SELECT name FROM forums WHERE id=?",
                           (t["forum_id"],)).fetchone()
    fname = fname["name"] if fname else "?"
    blocks = []
    for r in posts:
        meta = [user_link(r["author"]), "posted %s" % fmt_dt(r["posted_at"]),
                "#%s" % (r["ordinal"] or "?"),
                "<a href='%s'>p%d on live site</a>" % (esc(r["url"]), r["id"])]
        if r["edited_by"]:
            meta.append("<span style='color:#a60'>edited by %s &middot; %s%s</span>"
                        % (esc(r["edited_by"]), fmt_dt(r["edited_at"]),
                           " &middot; %s times" % esc(r["edit_times"]) if r["edit_times"] else ""))
        body = clean_body_html(r["body_html"]) or "<span class='small'>(empty post)</span>"
        if term:
            body = highlight_text_nodes(body, term)
        blocks.append("<div class='post%s' id='pid%d'><div class='postmeta'>%s</div>"
                      "<div class='body'>%s</div></div>"
                      % (" hl" if hl and str(r["id"]) == hl else "", r["id"],
                         " &middot; ".join(meta), body))
    prv = S.arch.execute("SELECT MAX(id) m FROM topics WHERE forum_id=? AND id<?",
                         (t["forum_id"], tid)).fetchone()["m"]
    nxt = S.arch.execute("SELECT MIN(id) m FROM topics WHERE forum_id=? AND id>?",
                         (t["forum_id"], tid)).fetchone()["m"]
    nav = "<a href='/f/%d'>&uarr; %s</a>" % (t["forum_id"], esc(fname))
    if prv:
        nav += " &middot; <a href='/t/%d'>&laquo; previous thread</a>" % prv
    if nxt:
        nav += " &middot; <a href='/t/%d'>next thread &raquo;</a>" % nxt
    inthread = ("<form method=get style='margin:8px 0'><input type=hidden name=q value='%s'>"
                "<input type=text name=hlq placeholder='highlight a word inside this thread...'>"
                " <button class=btn>highlight</button>"
                " <a class=btn href='/search?mode=body&tid=%d'>search all posts in this thread</a>"
                "</form>" % (esc(term), tid))
    if params.get("hlq", [""])[0]:
        term = params["hlq"][0]
    note = ("<div class='note'>highlighting &ldquo;%s&rdquo; in this thread "
            "(&times; <a href='?'>clear</a>)</div>" % esc(term)) if term else ""
    return page(t["title"], "",
                "<div class='small'>%s</div><h1>%s <span class='small'>thread #%d</span></h1>"
                "<div class='card'>started by %s &middot; %s &middot; %d posts archived%s%s</div>%s"
                % (nav, esc(t["title"]), tid, user_link(t["starter"]),
                   fmt_dt(t["last_post_at"]), len(posts), inthread, note,
                   "".join(blocks)))


def sparkline(low, width=520):
    if not S.has_prof:
        return ""
    rows = S.prof.execute("SELECT month,n FROM user_months WHERE username=? ORDER BY month",
                          (low,)).fetchall()
    if not rows:
        return ""
    d = datetime.date.fromisoformat
    cur = d(rows[0]["month"] + "-01")
    end = d(rows[-1]["month"] + "-01")
    months = []
    while cur <= end:
        months.append(cur.strftime("%Y-%m"))
        cur = (cur + datetime.timedelta(days=32)).replace(day=1)
        if len(months) > 400:
            break
    vals = {r["month"]: r["n"] for r in rows}
    mx = max(max(vals.values()), 1)
    hgt = 46
    bw = max(2, min(14, (width - 20) // max(len(months), 1)))
    bars = []
    for i, m in enumerate(months):
        v = vals.get(m, 0)
        bh = int(hgt * v / mx) if v else 1
        bars.append("<rect x='%d' y='%d' width='%d' height='%d' fill='%s'>"
                    "<title>%s: %d posts</title></rect>"
                    % (10 + i * bw, hgt - bh + 4, bw - 1, bh,
                       "#3c7a5a" if v else "#ddd8c8", m, v))
    labels = ("<text x='8' y='%d' class='barlbl'>%s</text>"
              "<text x='%d' y='%d' class='barlbl' text-anchor='end'>%s</text>"
              % (hgt + 14, esc(months[0]), 8 + len(months) * bw, hgt + 14, esc(months[-1])))
    return ("<svg width='%d' height='%d' style='background:#fff;border:1px solid #ddd'>"
            "%s%s</svg>" % (width + 30, hgt + 20, "".join(bars), labels))


def render_user(name, params):
    low = name.lower()
    page_no = max(1, int(params.get("page", ["1"])[0] or 1))
    prof = None
    if S.has_prof:
        prof = S.prof.execute(
            "SELECT * FROM user_profiles WHERE username = ? COLLATE NOCASE",
            (name,)).fetchone()
    stat = S.arch.execute(
        "SELECT COUNT(*) n, MIN(posted_at) a, MAX(posted_at) b, "
        "COUNT(DISTINCT topic_id) tn FROM posts WHERE lower(author)=?", (low,)).fetchone()
    if not prof and stat["n"] == 0:
        return None
    anon = prof["anonymous"] if prof else 0

    kv = []
    if prof:
        try:
            aliases = ", ".join(json.loads(prof["aliases"] or "[]"))
        except ValueError:
            aliases = prof["username"]
        try:
            real = json.loads(prof["real_life"] or "[]")
        except ValueError:
            real = [prof["real_life"] or ""]
        kv = [
            ("role", esc(prof["role"])),
            ("member group", "%s %s" % (esc(prof["group_name"] or "-"),
                                        ("<span style='color:%s'>&#9632;</span>"
                                         % esc(prof["color"])) if prof["color"] else "")),
            ("joined the forum", esc(prof["join_date"] or "?")),
            ("location (self-reported)", esc(prof["location"] or "-")),
            ("post counter shown on forum", esc(prof["profile_posts_snapshot"] or "?")),
            ("posts in this archive", "%d in %d threads" % (stat["n"], stat["tn"])),
            ("first / last post", "%s &rarr; %s" % (fmt_dt(prof["first_seen"]),
                                                    fmt_dt(prof["last_seen"]))),
            ("name variants on posts", esc(aliases)),
            ("profile confidence", "<span class='pill'>%s</span>" % esc(prof["confidence"])),
            ("generated from", esc(prof["source_file"] or "")),
        ]
        prose = []
        for label, key in (("who they were", "summary"), ("personality", "personality"),
                          ("positions &amp; opinions", "positions"), ("factions", "faction"),
                          ("reputation &amp; feuds", "reputation"), ("activity", "activity")):
            v = (prof[key] or "").strip()
            if v:
                prose.append("<h3>%s</h3><p>%s</p>" % (label, esc(v)))
        if real:
            prose.append("<h3>real-life details revealed in posts</h3><ul>%s</ul>"
                         % "".join("<li>%s</li>" % esc(x) for x in real))
        if prof["notable_quote"]:
            qp = prof["notable_quote_post"]
            cite = ("<a href='%s'>post p%s</a>" % (esc(post_ext(qp)), esc(qp))) if qp else "post ?"
            prose.append("<blockquote class='q'>%s<br><span class='small'>&mdash; %s</span>"
                         "</blockquote>" % (esc(prof["notable_quote"]), cite))
        prose.append("<p class=small>Generated by AI analysis of every archived post by this "
                     "user. Citations like (p1234) link to the live site. Numbers above are "
                     "raw forum data.</p>")
        prose_html = "".join(prose)
    else:
        real = []
        prose_html = "<p class=small>No generated profile for this user yet.</p>"
        kv = [("posts in this archive", stat["n"]),
              ("first / last", "%s &rarr; %s" % (fmt_dt(stat["a"]), fmt_dt(stat["b"])))]

    relations = ""
    if S.has_prof:
        def q_link(col_self, col_other, label):
            rs = S.prof.execute("SELECT %s o, n FROM quote_edges WHERE %s=? ORDER BY n DESC LIMIT 10"
                                 % (col_other, col_self), (low,)).fetchall()
            if not rs:
                return ""
            return "<h3>%s</h3><p>%s</p>" % (
                label, " ".join("%s <span class='pill'>%d</span>"
                                % (user_link(S.u(r["o"])), r["n"]) for r in rs))
        relations = (q_link("quoted", "quoter", "who quotes this user most") +
                     q_link("quoter", "quoted", "users this user quoted most"))
        co = S.prof.execute("SELECT CASE WHEN a=? THEN b ELSE a END o, n FROM co_posters "
                            "WHERE a=? OR b=? ORDER BY n DESC LIMIT 12", (low, low, low)).fetchall()
        if co:
            relations += ("<h3>always in the same threads (co-posters)</h3><p>%s</p>"
                          % " ".join("%s <span class='pill'>%d shared threads</span>"
                                     % (user_link(S.u(r["o"])), r["n"]) for r in co))

    forums = " ".join("<span class='pill'>%s: %d</span>" % (esc(nm), nn)
                      for nm, nn in S.arch.execute(
                          "SELECT f.name, COUNT(*) nn FROM posts p JOIN topics t ON t.id=p.topic_id "
                          "JOIN forums f ON f.id=t.forum_id WHERE lower(p.author)=? "
                          "GROUP BY f.name ORDER BY nn DESC", (low,)))
    started = S.arch.execute("SELECT id,title FROM topics WHERE lower(starter)=? "
                             "ORDER BY id DESC LIMIT 30", (low,)).fetchall()
    started_html = ("<h3>threads started</h3><ul>%s</ul>"
                    % "".join("<li>%s</li>" % topic_link(r["id"], r["title"]) for r in started)
                    ) if started else ""
    total = stat["n"]
    rows = S.arch.execute(
        "SELECT p.id,p.topic_id tid,p.posted_at,p.body_text,t.title FROM posts p "
        "JOIN topics t ON t.id=p.topic_id WHERE lower(p.author)=? "
        "ORDER BY p.posted_at DESC,p.id DESC LIMIT ? OFFSET ?",
        (low, PAGE_SIZE, (page_no - 1) * PAGE_SIZE)).fetchall()
    term = params.get("q", [""])[0]
    plist = []
    for r in rows:
        txt = esc((r["body_text"] or "")[:300])
        if term:
            txt = highlight_text_nodes(txt, term)
        plist.append("<div style='border-bottom:1px solid #eee;padding:6px 0'>"
                     "<div class='small'>%s &middot; in %s &middot; "
                     "<a href='/t/%d#pid%d'>open in thread</a></div>"
                     "<div class='snip'>%s%s</div></div>"
                     % (fmt_dt(r["posted_at"]), topic_link(r["tid"], r["title"]),
                        r["tid"], r["id"], txt,
                        " &hellip;" if len(r["body_text"] or "") > 300 else ""))
    uform = ("<form method=get style='margin:8px 0'><input type=text name=q "
             "placeholder='filter this user's posts...'> <button class=btn>filter</button>"
             " <a class=btn href='/search?mode=body&user=%s'>full-text search their posts</a></form>"
             % urllib.parse.quote(name))
    base = ("?q=%s&page=" % urllib.parse.quote(term)) if term else "?page="
    kv_html = "".join("<tr><td>%s</td><td>%s</td></tr>" % (esc(k), v) for k, v in kv)
    spark = sparkline(low)
    posts_html = "".join(plist)
    count_lbl = "%d post(s)%s" % (total, " matching the filter" if term else "")
    note = ("<div class='note'>filtering for &ldquo;%s&rdquo; "
            "(&times; <a href='/u/%s'>clear</a>)</div>"
            % (esc(term), urllib.parse.quote(name))) if term else ""
    pg = pager(base, page_no, total)
    title_txt = prof["username"] if prof else name
    anon_pill = (" <span class='pill'>anonymous bucket &mdash; many different people</span>"
                 if anon else "")
    body = ("<h1>" + user_link(title_txt) + anon_pill + "</h1>"
            "<div class='grid2'><div class='card'>"
            "<h3>harvested forum data</h3><table class='kv'>" + kv_html + "</table>" + spark + "</div>"
            "<div class='card'><h3>generated profile</h3>" + prose_html + "</div></div>"
            "<div class='card'><h3>footprint</h3><p>" + forums + "</p>"
            + relations + started_html + "</div>"
            "<div class='card'><h3>posts (newest first)</h3>" + uform + note +
            "<div class='small'>" + count_lbl + "</div><table>" + posts_html + "</table>" + pg +
            "</div></div>")
    return page(title_txt, "/users", body)


def render_users(params):
    page_no = max(1, int(params.get("page", ["1"])[0] or 1))
    sort = params.get("sort", ["posts"])[0]
    q = params.get("q", [""])[0]
    if not S.has_prof:
        return page("Users", "/users", "<h1>Users</h1><div class='card'>"
                    "<p>profiles database not built yet &mdash; run merge_profiles.py.</p></div>")
    order = {"name": "username COLLATE NOCASE ASC",
             "join": "COALESCE(join_date,'9999') ASC",
             "new": "COALESCE(join_date,'0000') DESC",
             "last": "COALESCE(last_seen,'0000') DESC",
             "started": "topics_started DESC"}.get(sort, "post_count DESC")
    where, args = [], []
    grp = params.get("group", [""])[0]
    if grp.isdigit():
        where.append("group_id=?"); args.append(int(grp))
    if q:
        lk = "%" + like_escape(q) + "%"
        where.append("(username LIKE ? ESCAPE '\\' OR summary LIKE ? ESCAPE '\\')")
        args += [lk, lk]
    where = ("WHERE " + " AND ".join(where)) if where else ""
    groups_opts = "".join("<option value=%d%s>%s (%d)</option>"
                          % (g, " selected" if grp == str(g) else "", esc(nm or "id %d" % g), c)
                          for g, nm, c in S.prof.execute(
                              "SELECT group_id, group_name, COUNT(*) c FROM user_profiles "
                              "WHERE group_id IS NOT NULL GROUP BY group_id ORDER BY c DESC"))
    total = S.prof.execute("SELECT COUNT(*) FROM user_profiles " + where, args).fetchone()[0]
    rows = S.prof.execute(
        "SELECT username,role,post_count,topics_started,group_name,join_date,"
        "first_seen,last_seen,substr(summary,1,80) s FROM user_profiles %s "
        "ORDER BY anonymous ASC, %s LIMIT ? OFFSET ?" % (where, order),
        args + [100, (page_no - 1) * 100]).fetchall()
    trs = "".join("<tr><td>%s</td><td>%s</td><td>%d</td><td>%d</td><td>%s</td><td>%s</td>"
                  "<td class='small'>%s</td><td class='small'>%s</td><td class='small'>%s</td></tr>"
                  % (user_link(r["username"]), esc(r["role"]), r["post_count"],
                     r["topics_started"], esc(r["group_name"] or "-"),
                     esc(r["join_date"] or "?"), esc(fmt_dt(r["first_seen"])),
                     esc(fmt_dt(r["last_seen"])), esc(r["s"])) for r in rows)
    return page("Users", "/users",
                "<h1>All users (%d)</h1><form method=get>"
                "<input type=text name=q value='%s' placeholder='filter name or profile text...'>"
                " <select name=sort><option value=posts%s>by post count</option>"
                "<option value=name%s>A-Z</option><option value=join%s>oldest members</option>"
                "<option value=new%s>newest members</option><option value=last%s>last active</option>"
                "<option value=started%s>threads started</option></select>"
                " <select name=group><option value=''>any group</option>%s</select>"
                " <button class=btn>apply</button></form>"
                "<div class='card'><table><tr><th>user</th><th>role</th><th>posts</th>"
                "<th>threads</th><th>group</th><th>joined</th><th>first post</th><th>last post</th>"
                "<th>who</th></tr>%s</table>%s</div>"
                % (total, esc(q),
                   " selected" if sort == "posts" else "",
                   " selected" if sort == "name" else "",
                   " selected" if sort == "join" else "",
                   " selected" if sort == "new" else "",
                   " selected" if sort == "last" else "",
                   " selected" if sort == "started" else "",
                   groups_opts,
                   trs, pager("?sort=%s&group=%s&q=%s&page=" % (sort, grp, urllib.parse.quote(q)),
                              page_no, total, 100)))


def svg_bar_chart(pairs, href_fmt, width=980, height=150):
    if not pairs:
        return "<p class=small>(no data)</p>"
    mx = max(v for _, v in pairs) or 1
    n = len(pairs)
    bw = max(3, min(30, (width - 40) // max(n, 1)))
    bars, labels = [], []
    for i, (label, v) in enumerate(pairs):
        bh = max(2, int((height - 26) * v / mx))
        x = 20 + i * bw
        bars.append("<a href='%s'><rect x='%d' y='%d' width='%d' height='%d' fill='#3c7a5a'>"
                    "<title>%s: %s</title></rect></a>"
                    % (href_fmt(label), x, height - 18 - bh, bw - 1, bh, esc(label), "{:,}".format(v)))
        if i % max(1, n // 11) == 0:
            labels.append("<text x='%d' y='%d' class='barlbl'>%s</text>"
                          % (x, height - 4, esc(label)))
    return ("<svg width='%d' height='%d' style='background:#fff;border:1px solid #ddd'>%s%s</svg>"
            % (width, height + 4, "".join(bars), "".join(labels)))


def render_browse(params):
    months = ([r["month"] for r in S.prof.execute("SELECT month FROM months ORDER BY month")]
              if S.has_prof else
              [r["m"] for r in S.arch.execute(
                  "SELECT DISTINCT substr(posted_at,1,7) m FROM posts ORDER BY 1")])
    month = params.get("month", [""])[0] if params.get("month", [""])[0] in months else (months[-1] if months else "")
    fid = params.get("forum", [""])[0]
    page_no = max(1, int(params.get("page", ["1"])[0] or 1))
    conds, args = ["p.posted_at IS NOT NULL"], []
    if month:
        conds.append("substr(p.posted_at,1,7)=?"); args.append(month)
    if fid.isdigit():
        conds.append("t.forum_id=?"); args.append(int(fid))
    where = " AND ".join(conds)
    total = S.arch.execute("SELECT COUNT(*) FROM posts p JOIN topics t ON t.id=p.topic_id "
                           "WHERE " + where, args).fetchone()[0]
    rows = S.arch.execute(
        "SELECT p.id,p.topic_id tid,p.author,p.posted_at,substr(p.body_text,1,220) body,t.title "
        "FROM posts p JOIN topics t ON t.id=p.topic_id WHERE " + where +
        " ORDER BY p.posted_at DESC,p.id DESC LIMIT ? OFFSET ?",
        args + [PAGE_SIZE, (page_no - 1) * PAGE_SIZE]).fetchall()
    items = "".join("<div style='border-bottom:1px solid #eee;padding:6px 0'>"
                    "<div class='small'>%s &middot; %s &middot; in %s &middot; "
                    "<a href='/t/%d#pid%d'>open</a></div><div class='snip'>%s</div></div>"
                    % (fmt_dt(r["posted_at"]), user_link(r["author"]),
                       topic_link(r["tid"], r["title"]), r["tid"], r["id"],
                       esc(r["body"]) + (" &hellip;" if r["body"] and len(r["body"]) == 220 else ""))
                    for r in rows)
    msel = "<select name=month><option value=''>all months</option>%s</select>" % "".join(
        "<option value='%s'%s>%s (%d)</option>" % (m, " selected" if m == month else "",
                                                   m, S.arch.execute(
                                                       "SELECT COUNT(*) n FROM posts WHERE substr(posted_at,1,7)=?",
                                                       (m,)).fetchone()["n"])
        for m in reversed(months))
    fsel = "<select name=forum><option value=''>all forums</option>%s</select>" % "".join(
        "<option value=%d>%s</option>" % (fid2, esc(nm)) for fid2, nm in
        S.arch.execute("SELECT id,name FROM forums WHERE visible_to_guests=1 ORDER BY name"))
    chart = ""
    if S.has_prof:
        chart = svg_bar_chart([(r["month"], r["n"]) for r in S.prof.execute(
            "SELECT month,n FROM months ORDER BY month")], lambda m: "/browse?month=" + m)
    base = "?month=%s&forum=%s&page=" % (urllib.parse.quote(month), urllib.parse.quote(fid))
    return page("Timeline", "/browse",
                "<h1>Timeline</h1><div class='card'>%s"
                "<form method=get style='margin:8px 0'>%s %s <button class=btn>view</button></form>"
                "<p class=small>%s posts%s</p>%s%s</div>"
                % (chart, msel, fsel, "{:,}".format(total),
                   " in " + esc(next(nm for id2, nm in
                                     S.arch.execute("SELECT id,name FROM forums WHERE "
                                                    "visible_to_guests=1") if str(id2) == fid))
                   if fid.isdigit() else "",
                   pager(base, page_no, total), items or "<p>no posts</p>"))


def render_stats(params):
    if not S.has_prof:
        return page("Stats", "/stats", "<h1>Stats</h1><div class='card'>"
                    "profiles/analytics database not built.</div>")
    chart = svg_bar_chart([(r["month"], r["n"]) for r in S.prof.execute(
        "SELECT month,n FROM months ORDER BY month")], lambda m: "/browse?month=" + m)
    fsizes = S.arch.execute(
        "SELECT f.name nm, COUNT(*) n FROM posts p JOIN topics t ON t.id=p.topic_id "
        "JOIN forums f ON f.id=t.forum_id WHERE f.visible_to_guests=1 GROUP BY f.name "
        "ORDER BY n DESC").fetchall()
    fchart = svg_bar_chart([(r["nm"], r["n"]) for r in fsizes], lambda s: "/forums")
    top_posters = S.prof.execute(
        "SELECT username,role,post_count FROM user_profiles WHERE anonymous=0 "
        "ORDER BY post_count DESC LIMIT 25").fetchall()
    hot = S.arch.execute(
        "SELECT p.topic_id tid,t.title,COUNT(*) n FROM posts p JOIN topics t "
        "ON t.id=p.topic_id GROUP BY 1 ORDER BY n DESC LIMIT 20").fetchall()
    edited = S.arch.execute(
        "SELECT id,topic_id,author,edited_at,edit_times FROM posts "
        "WHERE edit_times IS NOT NULL ORDER BY CAST(edit_times AS INTEGER) DESC "
        ",id DESC LIMIT 12").fetchall()
    quoted = S.prof.execute("SELECT quoted,SUM(n) t FROM quote_edges GROUP BY 1 "
                            "ORDER BY t DESC LIMIT 15").fetchall()
    quoters = S.prof.execute("SELECT quoter,SUM(n) t FROM quote_edges GROUP BY 1 "
                             "ORDER BY t DESC LIMIT 15").fetchall()
    rivals = S.prof.execute(
        "SELECT e1.quoted a,e1.quoter b,e1.n an,e2.n bn FROM quote_edges e1 "
        "JOIN quote_edges e2 ON e2.quoted=e1.quoter AND e2.quoter=e1.quoted "
        "WHERE e1.quoted < e1.quoter ORDER BY MIN(e1.n,e2.n) DESC,e1.n DESC LIMIT 15").fetchall()
    copost = S.prof.execute("SELECT a,b,n FROM co_posters ORDER BY n DESC LIMIT 15").fetchall()
    domains = S.prof.execute("SELECT domain,n FROM domains ORDER BY n DESC LIMIT 20").fetchall()
    words = S.prof.execute("SELECT word,n FROM top_words ORDER BY n DESC LIMIT 120").fetchall()
    mx = max((w["n"] for w in words), default=1)
    tags = "".join("<a class='tag' style='font-size:%dpx' href='/search?mode=body&q=%s'>%s</a>"
                   % (11 + int(13 * w["n"] / mx), urllib.parse.quote(w["word"]), esc(w["word"]))
                   for w in words)

    def tbl(cap, head, body):
        return "<h3>%s</h3><table><tr>%s</tr>%s</table>" % (cap, head, body)

    return page("Stats", "/stats", "<h1>Stats &amp; graphs</h1>"
        "<div class='card'><h3>posts per month (click a bar to browse that month)</h3>%s"
        "<h3>posts per forum</h3>%s<h3>most-used words (click to full-text search them)</h3>"
        "<p>%s</p></div><div class='grid2'><div class='card'>%s%s%s%s%s</div>"
        "<div class='card'>%s%s%s</div></div>" % (
            chart, fchart, tags,
            tbl("Top 25 posters", "<th>user</th><th>role</th><th>posts</th>",
                "".join("<tr><td>%s</td><td>%s</td><td>%d</td></tr>"
                        % (user_link(r["username"]), esc(r["role"]), r["post_count"])
                        for r in top_posters)),
            tbl("Busiest threads", "<th>thread</th><th>posts</th>",
                "".join("<tr><td>%s</td><td>%d</td></tr>"
                        % (topic_link(r["tid"], r["title"]), r["n"]) for r in hot)),
            tbl("Most-edited posts", "<th>post</th><th>edits</th>",
                "".join("<tr><td>%s <span class='small'>by %s</span></td><td>edited %s time(s), last %s</td></tr>"
                        % (" <a class='small' href='/t/%d#pid%d'>#%d</a>"
                           % (r["topic_id"], r["id"], r["id"]),
                           user_link(r["author"]),
                           esc(r["edit_times"]), fmt_dt(r["edited_at"])) for r in edited)),
            tbl("Rivalries &mdash; mutual quoting (who feuded with whom)",
                "<th>pair</th><th>quotes each way</th>",
                "".join("<tr><td>%s vs %s</td><td>%d &harr; %d</td></tr>"
                        % (user_link(S.u(r["a"])), user_link(S.u(r["b"])), r["an"], r["bn"])
                        for r in rivals)),
            tbl("Co-posters (always in the same threads)", "<th>pair</th><th>shared threads</th>",
                "".join("<tr><td>%s + %s</td><td>%d</td></tr>"
                        % (user_link(S.u(r["a"])), user_link(S.u(r["b"])), r["n"]) for r in copost)),
            tbl("Most quoted users", "<th>user</th><th>times quoted</th>",
                "".join("<tr><td>%s</td><td>%d</td></tr>"
                        % (user_link(S.u(r["quoted"])), r["t"]) for r in quoted)),
            tbl("Heaviest quoters", "<th>user</th><th>quotes made</th>",
                "".join("<tr><td>%s</td><td>%d</td></tr>"
                        % (user_link(S.u(r["quoter"])), r["t"]) for r in quoters)),
            tbl("Most-linked external domains (nostalgia &amp; dead-link central)",
                "<th>domain</th><th>links</th>",
                "".join("<tr><td class='mono'>%s</td><td>%d</td></tr>"
                        % (esc(r["domain"]), r["n"]) for r in domains))))


def render_about():
    hidden = "".join("<li>%s (f%d)</li>" % (esc(n), i) for i, n in S.arch.execute(
        "SELECT id,name FROM forums WHERE visible_to_guests=0 ORDER BY id"))
    c = S.counts()
    return page("About", "/about", """<h1>About this archive</h1><div class='card'>
<h3>What this is</h3><p>A faithful, read-only mirror of <b>swaggercraft.forumotion.com</b>,
the forum of the SwaggerCraft Minecraft faction server (January&ndash;October 2012). A crawler
fetched every public page; posts are stored exactly as the forum rendered them (HTML) plus a
plain-text copy for search. Post IDs are the forum's real global IDs, so
<span class='mono'>/t1776-...#9130</span> permalinks correspond to the live site. Forumotion's
injected "Sponsored content" ad rows were discarded.</p>
<h3>What is <i>not</i> here</h3><ul>
<li>The login-only forums, hidden from guests and permanently unrecoverable (registration
on the dead site no longer works): <ul>%(hidden)s</ul>
The forum's own footer claims 8,791 total messages; %(gap)s of them live in those hidden
forums or in deleted content (visible in the gaps of the archived post-ID sequence).</li>
<li>Images themselves &mdash; they are kept as their original URLs (see the domain table in
<a href='/stats'>stats</a>; most 2012 imgur/servimg links are dead now).</li></ul>
<h3>User profiles</h3><p>%(profiles)s profiles were generated by an AI that read every
archived post of each user. The prose (summary, personality, positions, reputation, real-life
details) is synthesis with (p####) citations, not verbatim data &mdash; verify anything
important via the cited post. The harvested numbers (join date, location, group, counts) are
direct forum data. This site performs zero database writes.</p>
<h3>The files</h3><p class='mono'>swaggercraft.db (raw archive) &middot;
swaggercraft_profiles.db (profiles + analytics) &middot;
scrape_forum.py, dump_corpus.py, merge_profiles.py, app.py</p></div>""" % {
        "hidden": hidden,
        "gap": "{:,}".format(max(8791 - c["posts"], 0)),
        "profiles": c.get("profiles", "?")})


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, content, ctype="text/html; charset=utf-8"):
        data = content.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        try:
            self.route()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            import traceback
            try:
                self._send(500, "<pre>%s</pre>" % esc(traceback.format_exc()))
            except Exception:
                pass

    def route(self):
        parsed = urllib.parse.urlparse(self.path)
        path, params = parsed.path, urllib.parse.parse_qs(parsed.query)

        if path == "/":
            return self._send(200, render_home())
        if path == "/search":
            return self._send(200, render_search(
                params.get("q", [""])[0], params.get("mode", ["all"])[0], params))
        if path == "/forums":
            return self._send(200, render_forums_list())
        if path == "/users":
            return self._send(200, render_users(params))
        if path == "/browse":
            return self._send(200, render_browse(params))
        if path == "/stats":
            return self._send(200, render_stats(params))
        if path == "/about":
            return self._send(200, render_about())
        if path == "/robots.txt":
            return self._send(200, "Disallow: /\n", "text/plain")
        if path == "/favicon.ico":
            return self._send(204, "")
        m = re.match(r"^/f/(\d+)$", path)
        if m:
            out = render_forum(int(m.group(1)), params)
            return self._send(200, out) if out else self._send(
                404, page("404", "", "<h1>no such forum</h1>"))
        m = re.match(r"^/t/(\d+)$", path)
        if m:
            out = render_thread(int(m.group(1)), params)
            return self._send(200, out) if out else self._send(
                404, page("404", "", "<h1>no such thread</h1>"))
        m = re.match(r"^/u/(.+)$", path)
        if m:
            out = render_user(urllib.parse.unquote(m.group(1)), params)
            return self._send(200, out) if out else self._send(
                404, page("404", "", "<h1>no such user</h1>"))
        if path == "/random":
            r = S.arch.execute("SELECT id FROM topics ORDER BY RANDOM() LIMIT 1").fetchone()
            self.send_response(302)
            self.send_header("Location", "/t/%d" % (r["id"] if r else 1))
            self.end_headers()
            return
        return self._send(404, page("404", "", "<h1>not found</h1><p><a href='/'>home</a></p>"))


def main():
    global S
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1")
    args = ap.parse_args()
    S = Store()
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    print("SwaggerCraft archive UI: http://%s:%d  (Ctrl+C to stop)" % (args.host, args.port))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
