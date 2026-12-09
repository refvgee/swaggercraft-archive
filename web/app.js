(() => {
  'use strict';

  const PAGE_SIZE = 50;
  const MODES = [
    ['all', 'Everything (titles + bodies + users + profiles)'],
    ['body', 'All post bodies (full text)'],
    ['title', 'Thread titles only'],
    ['titleop', 'Titles + first posts of threads'],
    ['author', 'Usernames'],
    ['profile', 'Generated user profiles'],
    ['regex', 'Regex over body, title, username'],
  ];

  // Global cached state
  let CORE = null;
  let CORE_PROMISE = null;
  let POSTS = null;
  let POSTS_PROMISE = null;
  let MEDIA = null;
  let MEDIA_PROMISE = null;
  const THREAD_CACHE = new Map();

  // Fast lookup maps built once from CORE / POSTS
  const FORUM_BY_ID = new Map();
  const TOPIC_BY_ID = new Map();
  const TOPICS_BY_FORUM = new Map();
  const PROFILE_BY_LOW = new Map();
  const PROFILE_TEXT = new Map();
  let POST_BY_ID = null;
  let POSTS_BY_TOPIC = null;
  let POSTS_BY_AUTHOR = null;

  // ------------------------------------------------------------------ utils

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function escRegExp(s) {
    return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  }

  function fmtDt(s) {
    return (s || '').replace('T', ' ');
  }

  function fmtNum(n) {
    return Number(n || 0).toLocaleString('en-US');
  }

  function hashHref(path, paramsObj) {
    if (!paramsObj) return '#' + path;
    const usp = new URLSearchParams();
    for (const [k, v] of Object.entries(paramsObj)) {
      if (v !== '' && v != null) usp.set(k, String(v));
    }
    const qs = usp.toString();
    return '#' + path + (qs ? '?' + qs : '');
  }

  function navigate(hash) {
    if (location.hash === hash) {
      route();
    } else {
      location.hash = hash;
    }
  }

  function userLink(name) {
    if (!name) return '(unknown)';
    return `<a class="user" href="#/u/${encodeURIComponent(String(name))}">${esc(name)}</a>`;
  }

  function topicLink(tid, title) {
    return `<a href="#/t/${tid}">${esc(title || '(untitled)')}</a>`;
  }

  function postLink(tid, pid, label) {
    return `<a href="#/t/${tid}?hl=${pid}">${label}</a>`;
  }

  function highlightTextNodes(htmlStr, term) {
    if (!term) return htmlStr;
    let re;
    try {
      re = new RegExp(escRegExp(term), 'gi');
    } catch {
      return htmlStr;
    }
    return htmlStr.split(/(<[^>]*>)/g).map((part, i) =>
      i % 2 ? part : part.replace(re, m => `<mark>${m}</mark>`)
    ).join('');
  }

  function highlightRegexEscaped(rawText, rx) {
    if (!rawText) return '';
    try {
      const g = new RegExp(rx.source, rx.flags.includes('g') ? rx.flags : rx.flags + 'g');
      let out = '';
      let last = 0;
      let m;
      let guard = 0;
      while ((m = g.exec(rawText)) !== null && guard++ < 500) {
        if (m[0].length === 0) {
          g.lastIndex++;
          continue;
        }
        out += esc(rawText.slice(last, m.index)) + `<mark>${esc(m[0])}</mark>`;
        last = m.index + m[0].length;
      }
      return out + esc(rawText.slice(last));
    } catch {
      return esc(rawText);
    }
  }

  function linkCitations(escapedText) {
    return escapedText.replace(/\(([^()]*\bp\d+\b[^()]*)\)/g, (full, inner) =>
      '(' + inner.replace(/\bp(\d+)\b/g, '<a href="#/p/$1">p$1</a>') + ')'
    );
  }

  function pager(path, baseParams, pageNo, total, per = PAGE_SIZE) {
    const pages = Math.max(1, Math.ceil(total / per));
    const parts = [];
    if (pageNo > 1) {
      parts.push(`<a href="${hashHref(path, { ...baseParams, page: pageNo - 1 })}">&laquo; prev</a>`);
    }
    parts.push(`<span class="small">page ${pageNo} / ${pages} &middot; ${fmtNum(total)} matches</span>`);
    if (pageNo < pages) {
      parts.push(`<a href="${hashHref(path, { ...baseParams, page: pageNo + 1 })}">next &raquo;</a>`);
    }
    return `<div class="pager">${parts.join(' ')}</div>`;
  }

  // ------------------------------------------------------------------ data loaders

  async function loadCore() {
    if (CORE) return CORE;
    if (!CORE_PROMISE) {
      CORE_PROMISE = fetch('data/core.json').then(r => {
        if (!r.ok) throw new Error('Failed to load core.json (' + r.status + ')');
        return r.json();
      }).then(data => {
        CORE = data;
        for (const f of CORE.forums) {
          FORUM_BY_ID.set(f.id, f);
          TOPICS_BY_FORUM.set(f.id, []);
        }
        for (const t of CORE.topics) {
          // [id, forum_id, title, starter, listed_replies, listed_views, last_post_at, archived_posts]
          const obj = {
            id: t[0],
            forum_id: t[1],
            title: t[2],
            starter: t[3],
            listed_replies: t[4],
            listed_views: t[5],
            last_post_at: t[6],
            archived_posts: t[7],
            title_low: (t[2] || '').toLowerCase(),
          };
          TOPIC_BY_ID.set(obj.id, obj);
          if (!TOPICS_BY_FORUM.has(obj.forum_id)) TOPICS_BY_FORUM.set(obj.forum_id, []);
          TOPICS_BY_FORUM.get(obj.forum_id).push(obj);
        }
        for (const list of TOPICS_BY_FORUM.values()) {
          list.sort((a, b) => {
            const cmp = (b.last_post_at || '').localeCompare(a.last_post_at || '');
            return cmp !== 0 ? cmp : b.id - a.id;
          });
        }
        for (const p of CORE.profiles) {
          const low = p.u.toLowerCase();
          PROFILE_BY_LOW.set(low, p);
          const blob = [
            p.u, p.rl, p.sm, p.ps, p.po, p.fc, p.rp, p.ac, p.nq,
            Array.isArray(p.re) ? p.re.join(' ') : (p.re || ''),
          ].filter(Boolean).join(' \n ');
          PROFILE_TEXT.set(low, blob);
        }
        const foot = document.getElementById('foot');
        if (foot && CORE.counts && CORE.counts.built_at) {
          const d = String(CORE.counts.built_at).split('T')[0];
          foot.textContent = `Static, read-only mirror of swaggercraft.forumotion.com (the SwaggerCraft Minecraft server forum; last post 2012-10-19). Built ${d}.`;
        }
        // Quietly prefetch posts.json in the background so Search / Timeline / User pages are instant
        setTimeout(() => { loadPosts().catch(() => {}); }, 150);
        return CORE;
      });
    }
    return CORE_PROMISE;
  }

  async function loadPosts() {
    if (POSTS) return POSTS;
    if (!POSTS_PROMISE) {
      POSTS_PROMISE = fetch('data/posts.json').then(r => {
        if (!r.ok) throw new Error('Failed to load posts.json (' + r.status + ')');
        return r.json();
      }).then(arr => {
        // [id, topic_id, ordinal, author, posted_at, edited_by, edited_at, edit_times, url, body_text]
        POST_BY_ID = new Map();
        POSTS_BY_TOPIC = new Map();
        POSTS_BY_AUTHOR = new Map();
        POSTS = arr.map(r => {
          const t = TOPIC_BY_ID.get(r[1]);
          const p = {
            id: r[0],
            tid: r[1],
            fid: t ? t.forum_id : 0,
            title: t ? t.title : '',
            ord: r[2],
            au: r[3] || '',
            au_low: (r[3] || '').toLowerCase(),
            at: r[4] || '',
            eb: r[5] || '',
            ea: r[6] || '',
            et: r[7] || '',
            url: r[8] || '#',
            body: r[9] || '',
            body_low: (r[9] || '').toLowerCase(),
          };
          POST_BY_ID.set(p.id, p);
          if (!POSTS_BY_TOPIC.has(p.tid)) POSTS_BY_TOPIC.set(p.tid, []);
          POSTS_BY_TOPIC.get(p.tid).push(p);
          if (!POSTS_BY_AUTHOR.has(p.au_low)) POSTS_BY_AUTHOR.set(p.au_low, []);
          POSTS_BY_AUTHOR.get(p.au_low).push(p);
          return p;
        });
        for (const list of POSTS_BY_TOPIC.values()) {
          list.sort((a, b) => (a.ord - b.ord) || (a.id - b.id));
        }
        return POSTS;
      });
    }
    return POSTS_PROMISE;
  }

  async function loadForumThreads(fid) {
    const key = String(fid);
    if (THREAD_CACHE.has(key)) return THREAD_CACHE.get(key);
    const resp = await fetch(`data/threads/f_${key}.json`);
    if (!resp.ok) throw new Error(`Failed to load thread data for forum ${key}`);
    const data = await resp.json();
    THREAD_CACHE.set(key, data);
    return data;
  }

  async function loadMedia() {
    if (MEDIA) return MEDIA;
    if (!MEDIA_PROMISE) {
      MEDIA_PROMISE = fetch('data/media.json').then(r => {
        if (!r.ok) throw new Error('Failed to load media.json (' + r.status + ')');
        return r.json();
      }).then(data => {
        MEDIA = data;
        return MEDIA;
      });
    }
    return MEDIA_PROMISE;
  }

  // ------------------------------------------------------------------ FTS query engine

  function parseFtsQuery(raw) {
    const q = (raw || '').trim();
    if (!q) return { branches: [], positive: [], warn: null };

    let warn = null;
    const tokens = [];
    let i = 0;
    while (i < q.length) {
      while (i < q.length && /\s/.test(q[i])) i++;
      if (i >= q.length) break;
      if (q[i] === '"') {
        const end = q.indexOf('"', i + 1);
        if (end === -1) {
          warn = 'unclosed quote — searched as plain words instead';
          return fallbackPlainQuery(q, warn);
        }
        const phrase = q.slice(i + 1, end).trim();
        if (phrase) tokens.push({ type: 'phrase', val: phrase.toLowerCase() });
        i = end + 1;
      } else {
        let j = i;
        while (j < q.length && !/\s/.test(q[j])) j++;
        const word = q.slice(i, j);
        i = j;
        if (word === 'OR') {
          tokens.push({ type: 'or' });
        } else if (word === 'AND') {
          tokens.push({ type: 'and' });
        } else if (word === 'NOT') {
          tokens.push({ type: 'not' });
        } else if (word.startsWith('-') && word.length > 1) {
          tokens.push({ type: 'not' });
          tokens.push(makeTermToken(word.slice(1)));
        } else {
          tokens.push(makeTermToken(word));
        }
      }
    }

    if (!tokens.length) return fallbackPlainQuery(q, null);

    // Split into OR branches; each branch has { pos: [...], neg: [...] }
    const branches = [];
    let cur = { pos: [], neg: [] };
    let negateNext = false;

    for (const tok of tokens) {
      if (tok.type === 'or') {
        if (cur.pos.length || cur.neg.length) {
          branches.push(cur);
          cur = { pos: [], neg: [] };
        }
        negateNext = false;
      } else if (tok.type === 'and') {
        continue;
      } else if (tok.type === 'not') {
        negateNext = true;
      } else if (tok.val) {
        if (negateNext) {
          cur.neg.push(tok);
          negateNext = false;
        } else {
          cur.pos.push(tok);
        }
      }
    }
    if (cur.pos.length || cur.neg.length) branches.push(cur);

    const validBranches = branches.filter(b => b.pos.length > 0);
    if (!validBranches.length) {
      return fallbackPlainQuery(q, 'query had no positive search terms — searched as plain words instead');
    }

    const positive = [];
    for (const b of validBranches) {
      for (const p of b.pos) positive.push(p);
    }
    return { branches: validBranches, positive, warn };
  }

  function makeTermToken(rawWord) {
    const prefix = rawWord.endsWith('*') && rawWord.length > 1;
    const cleaned = (prefix ? rawWord.slice(0, -1) : rawWord).toLowerCase();
    return {
      type: prefix ? 'prefix' : 'word',
      val: cleaned,
      rx: buildTermRegex(cleaned, prefix),
    };
  }

  function buildTermRegex(val, prefix) {
    if (!val) return null;
    const escaped = escRegExp(val);
    const startsWord = /^\w/.test(val);
    const endsWord = /\w$/.test(val);
    const pre = startsWord ? '\\b' : '';
    const post = prefix ? '\\w*' : (endsWord ? '\\b' : '');
    try {
      return new RegExp(pre + escaped + post, 'i');
    } catch {
      return null;
    }
  }

  function fallbackPlainQuery(q, warn) {
    const words = (q.match(/[a-z0-9_]+/gi) || []).filter(
      w => !['AND', 'OR', 'NOT', 'NEAR'].includes(w.toUpperCase())
    );
    if (!words.length) return { branches: [], positive: [], warn: warn || 'invalid search query' };
    const pos = words.map(w => makeTermToken(w));
    return { branches: [{ pos, neg: [] }], positive: pos, warn };
  }

  function termMatches(textLow, tok) {
    if (tok.type === 'phrase') {
      return textLow.includes(tok.val);
    }
    if (!textLow.includes(tok.val)) return false;
    return tok.rx ? tok.rx.test(textLow) : true;
  }

  function scoreFts(textLow, parsed) {
    if (!parsed.branches.length || !textLow) return 0;
    let best = 0;
    for (const b of parsed.branches) {
      let ok = true;
      for (const neg of b.neg) {
        if (termMatches(textLow, neg)) { ok = false; break; }
      }
      if (!ok) continue;
      let score = 0;
      for (const pos of b.pos) {
        if (!termMatches(textLow, pos)) { ok = false; break; }
        // Count occurrences (fast indexOf loop, capped)
        let count = 0;
        let idx = 0;
        const needle = pos.val;
        while ((idx = textLow.indexOf(needle, idx)) !== -1 && count < 20) {
          count++;
          idx += needle.length;
        }
        const weight = pos.type === 'phrase' ? 3.0 : (1.0 + Math.min(needle.length, 10) * 0.08);
        score += weight * (1 + Math.log(1 + count));
      }
      if (ok) {
        // Mild length normalization (BM25 flavor)
        const norm = 1 / (1 + Math.log1p(textLow.length / 400));
        const s = score * norm;
        if (s > best) best = s;
      }
    }
    return best;
  }

  function makeSnippet(rawText, positiveTerms, windowChars = 210) {
    const text = (rawText || '').replace(/\s+/g, ' ').trim();
    if (!text) return '';
    const low = text.toLowerCase();

    let firstPos = -1;
    for (const t of positiveTerms) {
      const idx = low.indexOf(t.val);
      if (idx !== -1 && (firstPos === -1 || idx < firstPos)) {
        firstPos = idx;
      }
    }

    let start = 0;
    let end = Math.min(text.length, windowChars);
    if (firstPos !== -1) {
      start = Math.max(0, firstPos - Math.floor(windowChars * 0.35));
      if (start > 0) {
        const sp = text.indexOf(' ', start);
        if (sp !== -1 && sp < firstPos) start = sp + 1;
      }
      end = Math.min(text.length, start + windowChars);
      if (end < text.length) {
        const sp = text.lastIndexOf(' ', end);
        if (sp > start + 40) end = sp;
      }
    }

    const prefix = start > 0 ? ' \u22ef ' : '';
    const suffix = end < text.length ? ' \u22ef ' : '';
    const slice = text.slice(start, end);

    // Build combined highlight regex from positive terms
    const parts = positiveTerms
      .filter(t => t.val)
      .sort((a, b) => b.val.length - a.val.length)
      .map(t => t.type === 'prefix' ? escRegExp(t.val) + '\\w*' : escRegExp(t.val));
    if (!parts.length) return prefix + esc(slice) + suffix;
    try {
      const rx = new RegExp(parts.join('|'), 'gi');
      return prefix + highlightRegexEscaped(slice, rx) + suffix;
    } catch {
      return prefix + esc(slice) + suffix;
    }
  }

  // ------------------------------------------------------------------ search core

  function filterPosts(posts, params) {
    const forumStr = params.get('forum') || params.get('f') || '';
    const fid = /^\d+$/.test(forumStr) ? parseInt(forumStr, 10) : null;
    const tidStr = params.get('tid') || '';
    const tid = /^\d+$/.test(tidStr) ? parseInt(tidStr, 10) : null;
    const user = (params.get('user') || '').trim().toLowerCase();
    const month = /^\d{4}-\d{2}$/.test(params.get('month') || '') ? params.get('month') : '';
    const from = /^\d{4}-\d{2}-\d{2}$/.test(params.get('from') || '') ? params.get('from') : '';
    const to = /^\d{4}-\d{2}-\d{2}$/.test(params.get('to') || '') ? params.get('to') + 'T23:59' : '';

    if (fid === null && tid === null && !user && !month && !from && !to) return posts;

    return posts.filter(p => {
      if (tid !== null && p.tid !== tid) return false;
      if (fid !== null && p.fid !== fid) return false;
      if (user && p.au_low !== user) return false;
      if (month && p.at.slice(0, 7) !== month) return false;
      if (from && p.at < from) return false;
      if (to && p.at > to) return false;
      return true;
    });
  }

  function searchBody(q, params, limit, offset, onlyOp = false) {
    const parsed = parseFtsQuery(q);
    if (!parsed.branches.length) return { rows: [], total: 0, warn: parsed.warn };

    let pool = filterPosts(POSTS, params);
    if (onlyOp) pool = pool.filter(p => p.ord === 1);

    const hits = [];
    for (const p of pool) {
      const sc = scoreFts(p.body_low, parsed);
      if (sc > 0) hits.push({ p, sc });
    }

    const sort = params.get('sort') || 'relevance';
    if (sort === 'newest') {
      hits.sort((a, b) => b.p.at.localeCompare(a.p.at) || b.p.id - a.p.id);
    } else if (sort === 'oldest') {
      hits.sort((a, b) => a.p.at.localeCompare(b.p.at) || a.p.id - b.p.id);
    } else {
      hits.sort((a, b) => b.sc - a.sc || b.p.at.localeCompare(a.p.at));
    }

    const total = hits.length;
    const rows = hits.slice(offset, offset + limit).map(h => ({
      p: h.p,
      snip: makeSnippet(h.p.body, parsed.positive),
    }));
    return { rows, total, warn: parsed.warn };
  }

  function searchTitles(q, params, limit) {
    const parsed = parseFtsQuery(q);
    if (!parsed.branches.length) return { rows: [], warn: parsed.warn };

    const forumStr = params.get('forum') || params.get('f') || '';
    const fid = /^\d+$/.test(forumStr) ? parseInt(forumStr, 10) : null;
    const user = (params.get('user') || '').trim().toLowerCase();

    const hits = [];
    for (const t of TOPIC_BY_ID.values()) {
      if (fid !== null && t.forum_id !== fid) continue;
      if (user && (t.starter || '').toLowerCase() !== user) continue;
      const sc = scoreFts(t.title_low, parsed);
      if (sc > 0) hits.push({ t, sc });
    }
    hits.sort((a, b) => b.sc - a.sc || b.t.id - a.t.id);
    return {
      rows: hits.slice(0, limit).map(h => ({
        t: h.t,
        snip: makeSnippet(h.t.title, parsed.positive, 160),
      })),
      warn: parsed.warn,
    };
  }

  function searchAuthors(q, limit) {
    const low = (q || '').trim().toLowerCase();
    if (!low) return [];
    return CORE.profiles
      .filter(p => p.u.toLowerCase().includes(low))
      .sort((a, b) => {
        const ae = a.u.toLowerCase() === low ? 0 : 1;
        const be = b.u.toLowerCase() === low ? 0 : 1;
        return ae - be || b.pc - a.pc;
      })
      .slice(0, limit);
  }

  function searchProfiles(q, limit) {
    const parsed = parseFtsQuery(q);
    if (!parsed.branches.length) return { rows: [], warn: parsed.warn };
    const hits = [];
    for (const p of CORE.profiles) {
      const blob = PROFILE_TEXT.get(p.u.toLowerCase()) || '';
      const sc = scoreFts(blob.toLowerCase(), parsed);
      if (sc > 0) hits.push({ p, sc, blob });
    }
    hits.sort((a, b) => b.sc - a.sc || b.p.pc - a.p.pc);
    return {
      rows: hits.slice(0, limit).map(h => ({
        p: h.p,
        snip: makeSnippet(h.blob, parsed.positive, 190),
      })),
      warn: parsed.warn,
    };
  }

  function searchRegex(q, params, limit) {
    let rx;
    try {
      rx = new RegExp(q, 'i');
    } catch {
      return { body: [], titles: [], users: [], rx: null, err: 'invalid regular expression' };
    }
    const pool = filterPosts(POSTS, params);
    const body = [];
    for (const p of pool) {
      if (rx.test(p.body)) {
        body.push(p);
        if (body.length >= limit) break;
      }
    }
    const titles = [];
    const allTopicsDesc = Array.from(TOPIC_BY_ID.values()).sort((a, b) => b.id - a.id);
    for (const t of allTopicsDesc) {
      if (rx.test(t.title)) {
        titles.push(t);
        if (titles.length >= limit) break;
      }
    }
    const users = CORE.profiles
      .filter(p => rx.test(p.u))
      .sort((a, b) => a.u.localeCompare(b.u))
      .slice(0, 30);
    return { body, titles, users, rx, err: null };
  }

  // ------------------------------------------------------------------ SVG charts

  function svgBarChart(pairs, hrefFmt, width = 980, height = 170) {
    if (!pairs || !pairs.length) return '<p class="small">(no data)</p>';
    const mx = Math.max(...pairs.map(([, v]) => v), 1);
    const n = pairs.length;
    const padL = 20, padR = 20, padT = 18, padB = 34;
    const plotW = width - padL - padR;
    const plotH = height - padT - padB;
    const slot = plotW / n;
    const bw = Math.max(4, Math.min(64, Math.floor(slot * 0.72)));
    const bars = [];
    const labels = [];
    const maxChars = Math.max(6, Math.floor(slot / 6.2));
    pairs.forEach(([label, v], i) => {
      const bh = Math.max(2, Math.floor(plotH * v / mx));
      const cx = padL + slot * (i + 0.5);
      const x = Math.round(cx - bw / 2);
      const y = padT + plotH - bh;
      bars.push(
        `<a href="${hrefFmt(label)}"><rect x="${x}" y="${y}" width="${bw}" height="${bh}" rx="2" fill="#3c7a5a">` +
        `<title>${esc(label)}: ${fmtNum(v)}</title></rect></a>`
      );
      if (slot >= 36) {
        bars.push(`<text x="${Math.round(cx)}" y="${y - 4}" class="barlbl" text-anchor="middle">${fmtNum(v)}</text>`);
      }
      const shortLbl = label.length > maxChars ? label.slice(0, maxChars - 1) + '\u2026' : label;
      labels.push(
        `<text x="${Math.round(cx)}" y="${height - 14}" class="barlbl" text-anchor="middle">` +
        `<title>${esc(label)}</title>${esc(shortLbl)}</text>`
      );
    });
    return `<svg class="chart-svg" viewBox="0 0 ${width} ${height}" width="${width}" height="${height}">${bars.join('')}${labels.join('')}</svg>`;
  }

  function renderSparkline(monthPairs, width = 520) {
    if (!monthPairs || !monthPairs.length) return '';
    const [firstY, firstM] = monthPairs[0][0].split('-').map(Number);
    const [lastY, lastM] = monthPairs[monthPairs.length - 1][0].split('-').map(Number);
    const months = [];
    let y = firstY, m = firstM;
    while (y < lastY || (y === lastY && m <= lastM)) {
      months.push(`${y}-${String(m).padStart(2, '0')}`);
      m++;
      if (m > 12) { m = 1; y++; }
      if (months.length > 400) break;
    }
    const vals = new Map(monthPairs);
    const mx = Math.max(...monthPairs.map(([, v]) => v), 1);
    const hgt = 46;
    const bw = Math.max(2, Math.min(14, Math.floor((width - 20) / Math.max(months.length, 1))));
    const bars = months.map((mo, i) => {
      const v = vals.get(mo) || 0;
      const bh = v ? Math.max(1, Math.floor(hgt * v / mx)) : 1;
      return `<rect x="${10 + i * bw}" y="${hgt - bh + 4}" width="${bw - 1}" height="${bh}" fill="${v ? '#3c7a5a' : '#ddd8c8'}"><title>${mo}: ${v} posts</title></rect>`;
    }).join('');
    const totalW = Math.max(width + 30, 20 + months.length * bw);
    const endX = 8 + months.length * bw;
    const labels =
      `<text x="8" y="${hgt + 14}" class="barlbl">${esc(months[0])}</text>` +
      `<text x="${endX}" y="${hgt + 14}" class="barlbl" text-anchor="end">${esc(months[months.length - 1])}</text>`;
    return `<svg class="chart-svg" style="margin-top:8px" viewBox="0 0 ${totalW} ${hgt + 20}" width="${totalW}" height="${hgt + 20}">${bars}${labels}</svg>`;
  }

  // ------------------------------------------------------------------ page renderers

  function renderHome() {
    const c = CORE.counts;
    const visForums = CORE.forums.filter(f => f.visible).sort((a, b) => b.posts - a.posts);
    const hidForums = CORE.forums.filter(f => !f.visible);
    const frows = [
      ...visForums.map(f => `<tr><td><a href="#/f/${f.id}">${esc(f.name)}</a></td><td>${fmtNum(f.posts)}</td><td>${fmtNum(f.topics)}</td></tr>`),
      ...hidForums.map(f => `<tr><td><span class="small">${esc(f.name)} (f${f.id}) &mdash; login-only, not archived</span></td><td colspan="2" class="small">&mdash;</td></tr>`),
    ].join('');

    const top10 = CORE.profiles
      .filter(p => !p.an)
      .slice(0, 10)
      .map(p => `<tr><td>${userLink(p.u)}</td><td>${esc(p.rl)}</td><td>${fmtNum(p.pc)}</td></tr>`)
      .join('');

    const fromDate = fmtDt(c.from).split(' ')[0];
    const toDate = fmtDt(c.to).split(' ')[0];

    return {
      title: 'Home',
      active: '/',
      html: `
        <h1>SwaggerCraft forum archive</h1>
        <p class="small">Complete read-only mirror of swaggercraft.forumotion.com &mdash; the forum of the
        SwaggerCraft Minecraft faction server. <b>${fmtNum(c.posts)}</b> posts in <b>${fmtNum(c.topics)}</b> threads across
        <b>${fmtNum(c.forums)}</b> forums, ${esc(fromDate)} &rarr; ${esc(toDate)}. <b>${fmtNum(c.users)}</b> members.
        Every word of every post is searchable &mdash; unlike the original site, which only searched titles.</p>
        <div class="card bigsearch">
          <form data-route="/search">
            <input type="text" name="q" placeholder='search everything... (e.g. "candib raided")' autofocus>
            <button class="btn" type="submit">Search</button>
            <a class="btn" href="#/search">advanced search</a>
            <span class="small"> &middot; <a href="#/random">random thread</a></span>
          </form>
        </div>
        <div class="grid2">
          <div>
            <h2>Forums</h2>
            <div class="tbl-wrap"><table><tr><th></th><th>posts</th><th>threads</th></tr>${frows}</table></div>
          </div>
          <div>
            <h2>Most active members</h2>
            <div class="tbl-wrap"><table><tr><th>user</th><th>role (AI-assigned)</th><th>posts</th></tr>${top10}</table></div>
            <p style="margin-top:12px">
              <a class="btn" href="#/users">all members &rarr;</a>
              <a class="btn" href="#/media">media gallery &rarr;</a>
              <a class="btn" href="#/stats">stats &amp; graphs &rarr;</a>
              <a class="btn" href="#/browse">timeline &rarr;</a>
            </p>
          </div>
        </div>`,
    };
  }

  function renderForumsList() {
    const vis = CORE.forums.filter(f => f.visible).sort((a, b) => a.name.localeCompare(b.name));
    const hid = CORE.forums.filter(f => !f.visible);
    const rows = [
      ...vis.map(f => `<tr><td><a href="#/f/${f.id}">${esc(f.name)}</a></td><td>${fmtNum(f.posts)}</td><td>${fmtNum(f.topics)}</td></tr>`),
      ...hid.map(f => `<tr><td><span class="small">${esc(f.name)} (f${f.id})</span></td><td colspan="2" class="small">login-only &mdash; permanently unrecoverable</td></tr>`),
    ].join('');
    return {
      title: 'Forums',
      active: '/forums',
      html: `<h1>Forums</h1><div class="card tbl-wrap"><table><tr><th>forum</th><th>posts archived</th><th>threads</th></tr>${rows}</table></div>`,
    };
  }

  function renderForum(fid, params) {
    const f = FORUM_BY_ID.get(fid);
    if (!f) return { title: '404', active: '/forums', html: '<h1>no such forum</h1><p><a href="#/forums">all forums</a></p>' };
    const pageNo = Math.max(1, parseInt(params.get('page') || '1', 10) || 1);
    const allTopics = TOPICS_BY_FORUM.get(fid) || [];
    const total = allTopics.length;
    const rows = allTopics.slice((pageNo - 1) * PAGE_SIZE, pageNo * PAGE_SIZE);
    const trs = rows.map(r => `
      <tr>
        <td>${topicLink(r.id, r.title)}<br><span class="small">started by ${userLink(r.starter)} &middot; last post ${esc(fmtDt(r.last_post_at))}</span></td>
        <td style="width:70px">${esc(r.listed_replies)}</td>
        <td style="width:70px">${esc(r.listed_views)}</td>
      </tr>`).join('');
    return {
      title: f.name,
      active: '/forums',
      html: `
        <div class="small"><a href="#/forums">all forums</a></div>
        <h1><a href="#/f/${fid}" style="color:inherit;text-decoration:none">${esc(f.name)}</a></h1>
        <p class="small"><a href="#/search?mode=body&amp;forum=${fid}">search all posts in this forum</a></p>
        <div class="card tbl-wrap">
          <table><tr><th>thread</th><th>replies</th><th>views</th></tr>${trs}</table>
          ${pager(`/f/${fid}`, {}, pageNo, total)}
        </div>`,
    };
  }

  async function renderThread(tid, params) {
    const t = TOPIC_BY_ID.get(tid);
    if (!t) return { title: '404', active: '', html: '<h1>no such thread</h1><p><a href="#/">home</a></p>' };

    const [_, forumChunk] = await Promise.all([
      loadPosts(),
      loadForumThreads(t.forum_id),
    ]);

    const posts = POSTS_BY_TOPIC.get(tid) || [];
    const htmlPairs = forumChunk[String(tid)] || [];
    const htmlByPid = new Map(htmlPairs);

    const hl = params.get('hl') || '';
    const term = params.get('hlq') || params.get('q') || '';
    const f = FORUM_BY_ID.get(t.forum_id);
    const fname = f ? f.name : '?';

    const blocks = posts.map(r => {
      const meta = [
        userLink(r.au),
        `posted ${esc(fmtDt(r.at))}`,
        `#${esc(r.ord || '?')}`,
        `<a href="${esc(r.url)}" target="_blank" rel="noopener">p${r.id} on live site</a>`,
      ];
      if (r.eb) {
        meta.push(
          `<span style="color:#a60">edited by ${esc(r.eb)} &middot; ${esc(fmtDt(r.ea))}` +
          (r.et ? ` &middot; ${esc(r.et)} times` : '') + '</span>'
        );
      }
      let body = htmlByPid.get(r.id) || '<span class="small">(empty post)</span>';
      if (term) body = highlightTextNodes(body, term);
      const isHl = hl && String(r.id) === hl;
      return `<div class="post${isHl ? ' hl' : ''}" id="pid${r.id}"><div class="postmeta">${meta.join(' &middot; ')}</div><div class="body">${body}</div></div>`;
    }).join('');

    // Prev / next thread by id within same forum
    const sameForumIds = (TOPICS_BY_FORUM.get(t.forum_id) || []).map(x => x.id).sort((a, b) => a - b);
    const idx = sameForumIds.indexOf(tid);
    const prv = idx > 0 ? sameForumIds[idx - 1] : null;
    const nxt = idx !== -1 && idx < sameForumIds.length - 1 ? sameForumIds[idx + 1] : null;

    let nav = `<a href="#/f/${t.forum_id}">&uarr; ${esc(fname)}</a>`;
    if (prv) nav += ` &middot; <a href="#/t/${prv}">&laquo; previous thread</a>`;
    if (nxt) nav += ` &middot; <a href="#/t/${nxt}">next thread &raquo;</a>`;

    const inthread = `
      <form data-route="/t/${tid}" style="margin:8px 0;display:flex;flex-wrap:wrap;gap:6px;align-items:center">
        <input type="text" name="hlq" value="${esc(term)}" placeholder="highlight a word inside this thread..." style="min-width:240px">
        <button class="btn" type="submit">highlight</button>
        <a class="btn" href="#/search?mode=body&amp;tid=${tid}">search all posts in this thread</a>
      </form>`;

    const note = term
      ? `<div class="note">highlighting &ldquo;${esc(term)}&rdquo; in this thread (&times; <a href="#/t/${tid}">clear</a>)</div>`
      : '';

    return {
      title: t.title,
      active: '/forums',
      scrollPid: hl || null,
      html: `
        <div class="small">${nav}</div>
        <h1>${esc(t.title)} <span class="small">thread #${tid}</span></h1>
        <div class="card">started by ${userLink(t.starter)} &middot; ${esc(fmtDt(t.last_post_at))} &middot; ${posts.length} posts archived${inthread}${note}</div>
        <div class="card">${blocks || '<p class="small">(no posts archived)</p>'}</div>`,
    };
  }

  async function renderSearch(params) {
    await loadPosts();
    const q = (params.get('q') || '').trim();
    let mode = params.get('mode') || 'all';
    if (!MODES.some(([m]) => m === mode)) mode = 'all';
    const pageNo = Math.max(1, parseInt(params.get('page') || '1', 10) || 1);
    const off = (pageNo - 1) * PAGE_SIZE;

    const forumVal = params.get('forum') || params.get('f') || '';
    const userVal = params.get('user') || '';
    const monthVal = params.get('month') || '';
    const fromVal = params.get('from') || '';
    const toVal = params.get('to') || '';
    const tidVal = params.get('tid') || '';
    const sortVal = params.get('sort') || 'relevance';

    const chipEntries = [
      ['forum', forumVal], ['user', userVal], ['month', monthVal],
      ['from', fromVal], ['to', toVal], ['tid', tidVal],
    ].filter(([, v]) => v);
    const chips = chipEntries.map(([k, v]) => `<span class="pill">${esc(k)}: ${esc(v)}</span>`).join('');

    const forumOpts = CORE.forums
      .filter(f => f.visible)
      .sort((a, b) => a.name.localeCompare(b.name))
      .map(f => `<option value="${f.id}"${String(f.id) === forumVal ? ' selected' : ''}>${esc(f.name)}</option>`)
      .join('');

    const modeOpts = MODES.map(([m, label]) =>
      `<option value="${m}"${m === mode ? ' selected' : ''}>${esc(label)}</option>`
    ).join('');

    const form = `
      <div class="card bigsearch">
        <form data-route="/search">
          <input type="text" name="q" value="${esc(q)}" placeholder="search everything..." autofocus>
          <select name="mode">${modeOpts}</select>
          <button class="btn" type="submit">Search</button>
          <div class="filters">
            <select name="forum"><option value="">all forums</option>${forumOpts}</select>
            <input type="text" name="user" placeholder="username" value="${esc(userVal)}">
            <input type="text" name="month" placeholder="YYYY-MM" size="8" value="${esc(monthVal)}">
            <input type="text" name="from" placeholder="from YYYY-MM-DD" size="13" value="${esc(fromVal)}">
            <input type="text" name="to" placeholder="to YYYY-MM-DD" size="13" value="${esc(toVal)}">
            <input type="text" name="tid" placeholder="topic id" size="7" value="${esc(tidVal)}">
            <select name="sort">
              <option value="relevance"${sortVal === 'relevance' ? ' selected' : ''}>sort: relevance</option>
              <option value="newest"${sortVal === 'newest' ? ' selected' : ''}>sort: newest</option>
              <option value="oldest"${sortVal === 'oldest' ? ' selected' : ''}>sort: oldest</option>
            </select>
            <button class="btn" type="submit">Refine</button>
          </div>
          <div class="modes">${chips || 'every word of every post is searchable; FTS syntax supported: <span class="mono">exact</span> &middot; <span class="mono">"exact phrase"</span> &middot; <span class="mono">word AND word</span> &middot; <span class="mono">word NOT word</span> &middot; <span class="mono">prefi*</span> &middot; filters: forum / user / month / date range / restrict to one thread (topic id)'}</div>
        </form>
      </div>`;

    if (!q) {
      return { title: 'Search', active: '/search', html: `<h1>Search</h1>${form}` };
    }

    const baseParams = {
      q, forum: forumVal, user: userVal, month: monthVal,
      from: fromVal, to: toVal, tid: tidVal, sort: sortVal !== 'relevance' ? sortVal : '',
    };
    const sections = [];
    let warn = null;

    if (mode === 'all') {
      const bRes = searchBody(q, params, 7, 0, false); warn = warn || bRes.warn;
      const tRes = searchTitles(q, params, 7); warn = warn || tRes.warn;
      const opRes = searchBody(q, params, 7, 0, true); warn = warn || opRes.warn;
      const pRes = searchProfiles(q, 7); warn = warn || pRes.warn;
      const auth = searchAuthors(q, 7);

      if (tRes.rows.length) {
        sections.push(
          `<h3>Threads by title (${tRes.rows.length})</h3><ul>` +
          tRes.rows.map(({ t }) =>
            `<li>${topicLink(t.id, t.title)} <span class="small">by ${userLink(t.starter)} &middot; last post ${esc(fmtDt(t.last_post_at))}</span></li>`
          ).join('') +
          `</ul><p><a href="${hashHref('/search', { ...baseParams, mode: 'title' })}">more &rarr;</a></p>`
        );
      }
      if (bRes.rows.length) {
        sections.push(
          `<h3>Post bodies (${fmtNum(bRes.total)})</h3>` +
          bRes.rows.map(({ p, snip }) =>
            `<div style="margin:6px 0">${topicLink(p.tid, p.title)} <span class="small">by ${userLink(p.au)} on ${esc(fmtDt(p.at))} &middot; p${p.id} &middot; ${postLink(p.tid, p.id, 'open &amp; highlight')}</span><br><span class="snip">${snip}</span></div>`
          ).join('') +
          `<p><a href="${hashHref('/search', { ...baseParams, mode: 'body' })}">more &rarr;</a></p>`
        );
      }
      if (opRes.rows.length) {
        sections.push(
          `<h3>Threads whose first post matches (${opRes.total})</h3><ul>` +
          opRes.rows.map(({ p, snip }) =>
            `<li>${topicLink(p.tid, p.title)} <span class="small">OP by ${userLink(p.au)} &middot; ${esc(fmtDt(p.at))}</span> <span class="snip">${snip}</span></li>`
          ).join('') +
          `</ul><p><a href="${hashHref('/search', { ...baseParams, mode: 'titleop' })}">more &rarr;</a></p>`
        );
      }
      if (pRes.rows.length) {
        sections.push(
          `<h3>Generated profiles (${pRes.rows.length})</h3><ul>` +
          pRes.rows.map(({ p, snip }) =>
            `<li>${userLink(p.u)} <span class="snip">${snip}</span></li>`
          ).join('') +
          `</ul><p><a href="${hashHref('/search', { ...baseParams, mode: 'profile' })}">more &rarr;</a></p>`
        );
      }
      if (auth.length) {
        sections.push(
          `<h3>Usernames (${auth.length})</h3><p>` +
          auth.map(r => `${userLink(r.u)} <span class="pill">${r.pc}</span>`).join(' &middot; ') +
          '</p>'
        );
      }
    } else if (mode === 'body') {
      const bRes = searchBody(q, params, PAGE_SIZE, off, false);
      warn = bRes.warn;
      if (bRes.rows.length) {
        const inner = bRes.rows.map(({ p, snip }) => `
          <div class="post" style="padding:10px 2px">
            <div class="postmeta">${topicLink(p.tid, p.title)} &middot; by ${userLink(p.au)} &middot; ${esc(fmtDt(p.at))} &middot; reply #${esc(p.ord)} &middot; ${postLink(p.tid, p.id, 'open &amp; highlight')} &middot; <a href="${esc(p.url)}" target="_blank" rel="noopener">live-site permalink</a></div>
            <div class="snip">${snip}</div>
          </div>`).join('');
        sections.push(inner + pager('/search', { ...baseParams, mode: 'body' }, pageNo, bRes.total));
      }
    } else if (mode === 'title') {
      const tRes = searchTitles(q, params, 300);
      warn = tRes.warn;
      if (tRes.rows.length) {
        sections.push(
          '<div class="tbl-wrap"><table><tr><th>thread</th><th>started by</th><th>replies</th><th>last post</th></tr>' +
          tRes.rows.map(({ t, snip }) =>
            `<tr><td>${topicLink(t.id, t.title)}<br><span class="small">${snip}</span></td><td>${userLink(t.starter)}</td><td>${esc(t.listed_replies)}</td><td>${esc(fmtDt(t.last_post_at))}</td></tr>`
          ).join('') + '</table></div>'
        );
      }
    } else if (mode === 'titleop') {
      const tRes = searchTitles(q, params, 150);
      const opRes = searchBody(q, params, 150, 0, true);
      warn = tRes.warn || opRes.warn;
      if (tRes.rows.length) {
        sections.push(
          `<h3>Threads by title (${tRes.rows.length})</h3><ul>` +
          tRes.rows.map(({ t, snip }) =>
            `<li>${topicLink(t.id, t.title)} <span class="small">by ${userLink(t.starter)} &middot; ${snip}</span></li>`
          ).join('') + '</ul>'
        );
      }
      if (opRes.rows.length) {
        sections.push(
          `<h3>Threads whose first post matches (${opRes.rows.length})</h3><ul>` +
          opRes.rows.map(({ p, snip }) =>
            `<li>${topicLink(p.tid, p.title)} <span class="small">OP by ${userLink(p.au)} &middot; ${esc(fmtDt(p.at))}</span><br><span class="snip">${snip}</span></li>`
          ).join('') + '</ul>'
        );
      }
    } else if (mode === 'author') {
      const rows = searchAuthors(q, 200);
      if (rows.length) {
        sections.push(
          '<div class="tbl-wrap"><table><tr><th>user</th><th>role</th><th>posts</th><th>threads</th><th>group</th><th></th></tr>' +
          rows.map(r =>
            `<tr><td>${userLink(r.u)}</td><td>${esc(r.rl)}</td><td>${r.pc}</td><td>${r.ts}</td><td>${esc(r.gn || '-')}</td><td class="small">${esc((r.sm || '').slice(0, 140))}</td></tr>`
          ).join('') + '</table></div>'
        );
      }
    } else if (mode === 'profile') {
      const pRes = searchProfiles(q, 200);
      warn = pRes.warn;
      if (pRes.rows.length) {
        sections.push(pRes.rows.map(({ p, snip }) =>
          `<div style="margin:10px 0"><b>${userLink(p.u)}</b> <span class="pill">${esc(p.rl)}</span> <span class="small">${p.pc} posts</span><br><span class="snip">${snip}</span> <a class="small" href="#/u/${encodeURIComponent(p.u)}">full profile &rarr;</a></div>`
        ).join(''));
      }
    } else if (mode === 'regex') {
      const res = searchRegex(q, params, PAGE_SIZE);
      warn = res.err;
      if (res.users.length) {
        sections.push(`<h3>Usernames (${res.users.length})</h3><p>${res.users.map(r => userLink(r.u)).join(' ')}</p>`);
      }
      if (res.titles.length) {
        sections.push(`<h3>Thread titles (${res.titles.length})</h3><ul>${res.titles.map(t => `<li>${topicLink(t.id, t.title)}</li>`).join('')}</ul>`);
      }
      if (res.body.length) {
        sections.push(
          `<h3>Post bodies (${res.body.length}, newest first)</h3>` +
          res.body.map(p => `
            <div class="post" style="padding:10px 2px">
              <div class="postmeta">${topicLink(p.tid, p.title)} &middot; ${esc(fmtDt(p.at))} &middot; ${userLink(p.au)} &middot; ${postLink(p.tid, p.id, 'open &amp; highlight')}</div>
              <div class="snip">${highlightRegexEscaped(p.body.slice(0, 260), res.rx)}</div>
            </div>`).join('')
        );
      }
    }

    const box = warn ? `<div class="note">${esc(warn)}</div>` : '';
    const inner = sections.length
      ? `${box}<div class="card">${sections.join('')}</div>`
      : `${box}<div class="card">nothing found.</div>`;

    return {
      title: 'Search: ' + q,
      active: '/search',
      html: `<h1>Search</h1>${form}${inner}`,
    };
  }

  async function renderUser(rawName, params) {
    await loadPosts();
    const low = rawName.toLowerCase();
    const prof = PROFILE_BY_LOW.get(low);
    const allPosts = POSTS_BY_AUTHOR.get(low) || [];
    if (!prof && !allPosts.length) {
      return { title: '404', active: '/users', html: `<h1>no such user</h1><p><a href="#/users">all users</a></p>` };
    }

    const titleTxt = prof ? prof.u : rawName;
    const anon = prof ? prof.an : 0;
    const pageNo = Math.max(1, parseInt(params.get('page') || '1', 10) || 1);
    const term = (params.get('q') || '').trim();

    let kv = [];
    let proseHtml = '<p class="small">No generated profile for this user yet.</p>';
    let relations = '';
    let forumsHtml = '';
    let startedHtml = '';
    let spark = '';

    if (prof) {
      const aliases = Array.isArray(prof.al) ? prof.al.join(', ') : prof.u;
      kv = [
        ['role', esc(prof.rl)],
        ['member group', `${esc(prof.gn || '-')} ${prof.cl ? `<span style="color:${esc(prof.cl)}">&#9632;</span>` : ''}`],
        ['joined the forum', esc(prof.jd || '?')],
        ['location (self-reported)', esc(prof.lo || '-')],
        ['post counter shown on forum', esc(prof.sn != null ? prof.sn : '?')],
        ['posts in this archive', `${fmtNum(prof.an_n)} in ${fmtNum(prof.an_tn)} threads`],
        ['first / last post', `${esc(fmtDt(prof.fs))} &rarr; ${esc(fmtDt(prof.ls))}`],
        ['name variants on posts', esc(aliases)],
        ['profile confidence', `<span class="pill">${esc(prof.cf)}</span>`],
        ['generated from', esc(prof.sf || '')],
      ];

      const prose = [];
      for (const [label, val] of [
        ['who they were', prof.sm],
        ['personality', prof.ps],
        ['positions &amp; opinions', prof.po],
        ['factions', prof.fc],
        ['reputation &amp; feuds', prof.rp],
        ['activity', prof.ac],
      ]) {
        const v = (val || '').trim();
        if (v) prose.push(`<h3>${label}</h3><p>${linkCitations(esc(v))}</p>`);
      }
      if (prof.re && prof.re.length) {
        prose.push(`<h3>real-life details revealed in posts</h3><ul>${prof.re.map(x => `<li>${linkCitations(esc(x))}</li>`).join('')}</ul>`);
      }
      if (prof.nq) {
        const qp = prof.qp;
        const citeParts = [];
        if (qp && prof.qt) citeParts.push(postLink(prof.qt, qp, `post p${esc(qp)}`));
        else if (qp) citeParts.push(`post p${esc(qp)}`);
        if (prof.qu) citeParts.push(`<a href="${esc(prof.qu)}" target="_blank" rel="noopener">live site</a>`);
        const cite = citeParts.length ? citeParts.join(' &middot; ') : 'post ?';
        prose.push(`<blockquote class="q">${esc(prof.nq)}<br><span class="small">&mdash; ${cite}</span></blockquote>`);
      }
      prose.push('<p class="small">Generated by AI analysis of every archived post by this user. Citations like (p1234) jump directly to the archived post. Numbers on the left are raw forum data.</p>');
      proseHtml = prose.join('');

      if (prof.qb && prof.qb.length) {
        relations += `<h3>who quotes this user most</h3><p>${prof.qb.map(([o, n]) => `${userLink(o)} <span class="pill">${n}</span>`).join(' ')}</p>`;
      }
      if (prof.qm && prof.qm.length) {
        relations += `<h3>users this user quoted most</h3><p>${prof.qm.map(([o, n]) => `${userLink(o)} <span class="pill">${n}</span>`).join(' ')}</p>`;
      }
      if (prof.co && prof.co.length) {
        relations += `<h3>always in the same threads (co-posters)</h3><p>${prof.co.map(([o, n]) => `${userLink(o)} <span class="pill">${n} shared threads</span>`).join(' ')}</p>`;
      }
      if (prof.fr && prof.fr.length) {
        forumsHtml = prof.fr.map(([nm, nn]) => `<span class="pill">${esc(nm)}: ${nn}</span>`).join(' ');
      }
      if (prof.st && prof.st.length) {
        startedHtml = `<h3>threads started</h3><ul>${prof.st.map(tid => {
          const t = TOPIC_BY_ID.get(tid);
          return `<li>${topicLink(tid, t ? t.title : `thread #${tid}`)}</li>`;
        }).join('')}</ul>`;
      }
      spark = renderSparkline(prof.mo);
    } else {
      const firstAt = allPosts[allPosts.length - 1]?.at || '';
      const lastAt = allPosts[0]?.at || '';
      kv = [
        ['posts in this archive', fmtNum(allPosts.length)],
        ['first / last', `${esc(fmtDt(firstAt))} &rarr; ${esc(fmtDt(lastAt))}`],
      ];
    }

    const filtered = term
      ? allPosts.filter(p => p.body_low.includes(term.toLowerCase()) || p.title.toLowerCase().includes(term.toLowerCase()))
      : allPosts;
    const total = filtered.length;
    const pageRows = filtered.slice((pageNo - 1) * PAGE_SIZE, pageNo * PAGE_SIZE);

    const postsHtml = pageRows.map(r => {
      let txt = esc(r.body.slice(0, 300));
      if (term) txt = highlightTextNodes(txt, term);
      return `
        <div style="border-bottom:1px solid #eee;padding:6px 0">
          <div class="small">${esc(fmtDt(r.at))} &middot; in ${topicLink(r.tid, r.title)} &middot; ${postLink(r.tid, r.id, 'open in thread')}</div>
          <div class="snip">${txt}${r.body.length > 300 ? ' &hellip;' : ''}</div>
        </div>`;
    }).join('');

    const uPath = `/u/${encodeURIComponent(titleTxt)}`;
    const uform = `
      <form data-route="${uPath}" style="margin:8px 0;display:flex;flex-wrap:wrap;gap:6px;align-items:center">
        <input type="text" name="q" value="${esc(term)}" placeholder="filter this user's posts...">
        <button class="btn" type="submit">filter</button>
        <a class="btn" href="#/search?mode=body&amp;user=${encodeURIComponent(titleTxt)}">full-text search their posts</a>
      </form>`;

    const kvHtml = kv.map(([k, v]) => `<tr><td>${esc(k)}</td><td>${v}</td></tr>`).join('');
    const note = term
      ? `<div class="note">filtering for &ldquo;${esc(term)}&rdquo; (&times; <a href="#${uPath}">clear</a>)</div>`
      : '';
    const anonPill = anon ? ' <span class="pill">anonymous bucket &mdash; many different people</span>' : '';
    const countLbl = `${fmtNum(total)} post(s)${term ? ' matching the filter' : ''}`;

    return {
      title: titleTxt,
      active: '/users',
      html: `
        <h1>${userLink(titleTxt)}${anonPill}</h1>
        <div class="grid2">
          <div class="card"><h3>harvested forum data</h3><table class="kv">${kvHtml}</table>${spark}</div>
          <div class="card"><h3>generated profile</h3>${proseHtml}</div>
        </div>
        <div class="card"><h3>footprint</h3><p>${forumsHtml || '<span class="small">(none)</span>'}</p>${relations}${startedHtml}</div>
        <div class="card">
          <h3>posts (newest first)</h3>
          ${uform}${note}
          <div class="small">${countLbl}</div>
          ${postsHtml || '<p class="small">no matching posts.</p>'}
          ${pager(uPath, term ? { q: term } : {}, pageNo, total)}
        </div>`,
    };
  }

  function renderUsers(params) {
    const pageNo = Math.max(1, parseInt(params.get('page') || '1', 10) || 1);
    const sort = params.get('sort') || 'posts';
    const q = (params.get('q') || '').trim();
    const grp = params.get('group') || '';

    // Build group counts
    const grpCounts = new Map();
    for (const p of CORE.profiles) {
      if (p.gi != null) {
        const cur = grpCounts.get(p.gi) || { id: p.gi, name: p.gn || `id ${p.gi}`, c: 0 };
        cur.c++;
        grpCounts.set(p.gi, cur);
      }
    }
    const groupsOpts = Array.from(grpCounts.values())
      .sort((a, b) => b.c - a.c)
      .map(g => `<option value="${g.id}"${grp === String(g.id) ? ' selected' : ''}>${esc(g.name)} (${g.c})</option>`)
      .join('');

    let rows = CORE.profiles.slice();
    if (/^\d+$/.test(grp)) {
      const gid = parseInt(grp, 10);
      rows = rows.filter(p => p.gi === gid);
    }
    if (q) {
      const low = q.toLowerCase();
      rows = rows.filter(p => p.u.toLowerCase().includes(low) || (p.sm || '').toLowerCase().includes(low));
    }

    rows.sort((a, b) => {
      if (a.an !== b.an) return a.an - b.an;
      switch (sort) {
        case 'name': return a.u.localeCompare(b.u, undefined, { sensitivity: 'base' });
        case 'join': return (a.jd || '9999').localeCompare(b.jd || '9999');
        case 'new': return (b.jd || '0000').localeCompare(a.jd || '0000');
        case 'last': return (b.ls || '0000').localeCompare(a.ls || '0000');
        case 'started': return b.ts - a.ts || b.pc - a.pc;
        default: return b.pc - a.pc;
      }
    });

    const total = rows.length;
    const pageRows = rows.slice((pageNo - 1) * 100, pageNo * 100);
    const trs = pageRows.map(r => `
      <tr>
        <td>${userLink(r.u)}</td>
        <td>${esc(r.rl)}</td>
        <td>${r.pc}</td>
        <td>${r.ts}</td>
        <td>${esc(r.gn || '-')}</td>
        <td>${esc(r.jd || '?')}</td>
        <td class="small">${esc(fmtDt(r.fs))}</td>
        <td class="small">${esc(fmtDt(r.ls))}</td>
        <td class="small">${esc((r.sm || '').slice(0, 80))}</td>
      </tr>`).join('');

    const sortOpts = [
      ['posts', 'by post count'], ['name', 'A-Z'], ['join', 'oldest members'],
      ['new', 'newest members'], ['last', 'last active'], ['started', 'threads started'],
    ].map(([v, lbl]) => `<option value="${v}"${sort === v ? ' selected' : ''}>${lbl}</option>`).join('');

    return {
      title: 'Users',
      active: '/users',
      html: `
        <h1>All users (${fmtNum(total)})</h1>
        <form data-route="/users" class="filters" style="margin-bottom:10px">
          <input type="text" name="q" value="${esc(q)}" placeholder="filter name or profile text...">
          <select name="sort">${sortOpts}</select>
          <select name="group"><option value="">any group</option>${groupsOpts}</select>
          <button class="btn" type="submit">apply</button>
        </form>
        <div class="card tbl-wrap">
          <table>
            <tr><th>user</th><th>role</th><th>posts</th><th>threads</th><th>group</th><th>joined</th><th>first post</th><th>last post</th><th>who</th></tr>
            ${trs}
          </table>
          ${pager('/users', { sort, group: grp, q }, pageNo, total, 100)}
        </div>`,
    };
  }

  async function renderBrowse(params) {
    await loadPosts();
    const monthsData = CORE.stats.months || [];
    const monthNames = monthsData.map(([m]) => m);
    const hasMonthParam = params.has('month');
    const reqMonth = params.get('month') || '';
    const month = hasMonthParam
      ? (monthNames.includes(reqMonth) ? reqMonth : '')
      : (monthNames[monthNames.length - 1] || '');
    const fidStr = params.get('forum') || '';
    const fid = /^\d+$/.test(fidStr) ? parseInt(fidStr, 10) : null;
    const pageNo = Math.max(1, parseInt(params.get('page') || '1', 10) || 1);

    const filtered = POSTS.filter(p => {
      if (!p.at) return false;
      if (month && p.at.slice(0, 7) !== month) return false;
      if (fid !== null && p.fid !== fid) return false;
      return true;
    });

    const total = filtered.length;
    const rows = filtered.slice((pageNo - 1) * PAGE_SIZE, pageNo * PAGE_SIZE);
    const items = rows.map(r => `
      <div style="border-bottom:1px solid #eee;padding:6px 0">
        <div class="small">${esc(fmtDt(r.at))} &middot; ${userLink(r.au)} &middot; in ${topicLink(r.tid, r.title)} &middot; ${postLink(r.tid, r.id, 'open')}</div>
        <div class="snip">${esc(r.body.slice(0, 220))}${r.body.length > 220 ? ' &hellip;' : ''}</div>
      </div>`).join('');

    const msel = `<select name="month"><option value="">all months</option>` +
      monthsData.slice().reverse().map(([m, n]) =>
        `<option value="${m}"${m === month ? ' selected' : ''}>${m} (${fmtNum(n)})</option>`
      ).join('') + '</select>';

    const fsel = `<select name="forum"><option value="">all forums</option>` +
      CORE.forums.filter(f => f.visible).sort((a, b) => a.name.localeCompare(b.name)).map(f =>
        `<option value="${f.id}"${fid === f.id ? ' selected' : ''}>${esc(f.name)}</option>`
      ).join('') + '</select>';

    const chart = svgBarChart(monthsData, m => `#/browse?month=${encodeURIComponent(m)}`);
    const forumLabel = fid !== null && FORUM_BY_ID.has(fid) ? ` in ${esc(FORUM_BY_ID.get(fid).name)}` : '';
    const baseParams = { month, forum: fidStr };

    return {
      title: 'Timeline',
      active: '/browse',
      html: `
        <h1>Timeline</h1>
        <div class="card">
          ${chart}
          <form data-route="/browse" class="filters" style="margin:10px 0">
            ${msel} ${fsel} <button class="btn" type="submit">view</button>
          </form>
          <p class="small">${fmtNum(total)} posts${forumLabel}</p>
          ${pager('/browse', baseParams, pageNo, total)}
          ${items || '<p>no posts</p>'}
        </div>`,
    };
  }

  function renderStats() {
    const st = CORE.stats;
    const chart = svgBarChart(st.months, m => `#/browse?month=${encodeURIComponent(m)}`);
    const fsizes = CORE.forums.filter(f => f.visible).sort((a, b) => b.posts - a.posts);
    const fchart = svgBarChart(fsizes.map(f => [f.name, f.posts]), name => {
      const f = fsizes.find(x => x.name === name);
      return f ? `#/f/${f.id}` : '#/forums';
    });

    const words = st.top_words || [];
    const mx = Math.max(...words.map(([, n]) => n), 1);
    const tags = words.map(([w, n]) =>
      `<a class="tag" style="font-size:${11 + Math.floor(13 * n / mx)}px" href="#/search?mode=body&amp;q=${encodeURIComponent(w)}">${esc(w)}</a>`
    ).join('');

    const top25 = CORE.profiles.filter(p => !p.an).slice(0, 25);
    const tbl = (cap, head, body) => `<h3>${cap}</h3><div class="tbl-wrap"><table><tr>${head}</tr>${body}</table></div>`;

    return {
      title: 'Stats',
      active: '/stats',
      html: `
        <h1>Stats &amp; graphs</h1>
        <div class="card">
          <h3>posts per month (click a bar to browse that month)</h3>${chart}
          <h3>posts per forum (click a bar to open that forum)</h3>${fchart}
          <h3>most-used words (click to full-text search them)</h3><p>${tags}</p>
        </div>
        <div class="grid2">
          <div class="card">
            ${tbl('Top 25 posters', '<th>user</th><th>role</th><th>posts</th>',
              top25.map(r => `<tr><td>${userLink(r.u)}</td><td>${esc(r.rl)}</td><td>${r.pc}</td></tr>`).join(''))}
            ${tbl('Busiest threads', '<th>thread</th><th>posts</th>',
              st.hot_threads.map(([tid, title, n]) => `<tr><td>${topicLink(tid, title)}</td><td>${n}</td></tr>`).join(''))}
            ${tbl('Most-edited posts', '<th>post</th><th>edits</th>',
              st.most_edited.map(([id, tid, au, ea, et]) => `<tr><td>${postLink(tid, id, '#' + id)} <span class="small">by ${userLink(au)}</span></td><td>edited ${esc(et)} time(s), last ${esc(fmtDt(ea))}</td></tr>`).join(''))}
            ${tbl('Rivalries &mdash; mutual quoting (who feuded with whom)', '<th>pair</th><th>quotes each way</th>',
              st.rivals.map(([a, b, an, bn]) => `<tr><td>${userLink(a)} vs ${userLink(b)}</td><td>${an} &harr; ${bn}</td></tr>`).join(''))}
            ${tbl('Co-posters (always in the same threads)', '<th>pair</th><th>shared threads</th>',
              st.co_posters.map(([a, b, n]) => `<tr><td>${userLink(a)} + ${userLink(b)}</td><td>${n}</td></tr>`).join(''))}
          </div>
          <div class="card">
            ${tbl('Most quoted users', '<th>user</th><th>times quoted</th>',
              st.most_quoted.map(([u, t]) => `<tr><td>${userLink(u)}</td><td>${t}</td></tr>`).join(''))}
            ${tbl('Heaviest quoters', '<th>user</th><th>quotes made</th>',
              st.heaviest_quoters.map(([u, t]) => `<tr><td>${userLink(u)}</td><td>${t}</td></tr>`).join(''))}
            ${tbl('Most-linked external domains (nostalgia &amp; dead-link central)', '<th>domain</th><th>links</th>',
              st.domains.map(([d, n]) => `<tr><td class="mono">${esc(d)}</td><td>${n}</td></tr>`).join(''))}
          </div>
        </div>`,
    };
  }

  function renderAbout() {
    const hidden = CORE.forums.filter(f => !f.visible)
      .map(f => `<li>${esc(f.name)} (f${f.id})</li>`).join('');
    const c = CORE.counts;
    const gap = fmtNum(Math.max(8791 - c.posts, 0));
    return {
      title: 'About',
      active: '/about',
      html: `
        <h1>About this archive</h1>
        <div class="card">
          <h3>What this is</h3>
          <p>A faithful, read-only mirror of <b>swaggercraft.forumotion.com</b>,
          the forum of the SwaggerCraft Minecraft faction server (January&ndash;October 2012). A crawler
          fetched every public page; posts are stored exactly as the forum rendered them (HTML) plus a
          plain-text copy for search. Post IDs are the forum's real global IDs, so
          <span class="mono">/t1776-...#9130</span> permalinks correspond to the live site. Forumotion's
          injected &ldquo;Sponsored content&rdquo; ad rows were discarded.</p>
          <h3>What is <i>not</i> here</h3>
          <ul>
            <li>The login-only forums, hidden from guests and permanently unrecoverable (registration
            on the dead site no longer works): <ul>${hidden}</ul>
            The forum's own footer claims 8,791 total messages; ${gap} of them live in those hidden
            forums or in deleted content (visible in the gaps of the archived post-ID sequence).</li>
            <li>Images themselves &mdash; surviving images from 2012 have been mirrored locally into this
            archive so they won&rsquo;t break further (browse them in the <a href="#/media">Media</a> tab);
            dead/missing 2012 image links remain as their original URLs.</li>
          </ul>
          <h3>User profiles</h3>
          <p>${fmtNum(c.profiles)} profiles were generated by an AI that read every
          archived post of each user. The prose (summary, personality, positions, reputation, real-life
          details) is synthesis with (p####) citations, not verbatim data &mdash; click any citation to verify
          it directly in the archived thread. The harvested numbers (join date, location, group, counts) are
          direct forum data. This static site performs zero writes and runs completely in your browser.</p>
          <h3>The files</h3>
          <p class="mono">swaggercraft.db (raw archive) &middot; swaggercraft_profiles.db (profiles + analytics) &middot;
          media_status.json &middot; media/img/ &middot; scrape_forum.py, merge_profiles.py, check_media.py, app.py, build_site.py</p>
        </div>`,
    };
  }

  async function renderMedia(params) {
    const data = await loadMedia();
    const status = params.get('status') || 'working'; // 'working' | 'all'
    const type = params.get('type') || 'all'; // 'all' | 'video' | 'yt_embed' | 'yt_link' | 'img'
    const fidStr = params.get('forum') || '';
    const fid = /^\d+$/.test(fidStr) ? parseInt(fidStr, 10) : null;
    const userVal = (params.get('user') || '').trim();
    const userLow = userVal.toLowerCase();
    const q = (params.get('q') || '').trim();
    const qLow = q.toLowerCase();
    const sort = params.get('sort') || 'newest';
    const pageNo = Math.max(1, parseInt(params.get('page') || '1', 10) || 1);
    const PER_PAGE = 30;

    function itemMatchesType(it) {
      if (type === 'video') return it.t === 'yt';
      if (type === 'yt_embed') return it.t === 'yt' && it.k === 'embed';
      if (type === 'yt_link') return it.t === 'yt' && it.k === 'link';
      if (type === 'img') return it.t === 'img';
      return true;
    }

    // Filter posts and collect visible items per post
    const matched = [];
    let totalVideos = 0;
    let totalImgs = 0;
    let totalDeadHidden = 0;

    for (const p of data.posts) {
      if (fid !== null && p.fid !== fid) continue;
      if (userLow && p.au.toLowerCase() !== userLow) continue;

      const typeItems = p.it.filter(itemMatchesType);
      if (!typeItems.length) continue;

      const visibleItems = status === 'all' ? typeItems : typeItems.filter(it => it.ok);
      if (!visibleItems.length) continue;

      if (qLow) {
        const hay = [
          p.ti, p.sn, p.au,
          ...visibleItems.map(it => (it.t === 'yt' ? (it.ti || '') + ' ' + (it.ch || '') + ' ' + it.id : (it.u || ''))),
        ].join(' ').toLowerCase();
        if (!hay.includes(qLow)) continue;
      }

      const hiddenDead = typeItems.length - visibleItems.length;
      totalDeadHidden += hiddenDead;
      for (const it of visibleItems) {
        if (it.t === 'yt') totalVideos++;
        else totalImgs++;
      }
      matched.push({ p, items: visibleItems, hiddenDead });
    }

    if (sort === 'oldest') {
      matched.sort((a, b) => a.p.at.localeCompare(b.p.at) || a.p.pid - b.p.pid);
    } else {
      matched.sort((a, b) => b.p.at.localeCompare(a.p.at) || b.p.pid - a.p.pid);
    }

    const totalPosts = matched.length;
    const pageRows = matched.slice((pageNo - 1) * PER_PAGE, pageNo * PER_PAGE);

    const forumOpts = CORE.forums
      .filter(f => f.visible)
      .sort((a, b) => a.name.localeCompare(b.name))
      .map(f => `<option value="${f.id}"${fid === f.id ? ' selected' : ''}>${esc(f.name)}</option>`)
      .join('');

    const statusOpts = [
      ['working', 'Working only'],
      ['all', 'All (including dead)'],
    ].map(([v, lbl]) => `<option value="${v}"${status === v ? ' selected' : ''}>${lbl}</option>`).join('');

    const typeOpts = [
      ['all', 'All media (videos + images)'],
      ['video', 'Videos (all YouTube)'],
      ['yt_embed', 'Videos (embeds only)'],
      ['yt_link', 'Videos (plain links only)'],
      ['img', 'Images only'],
    ].map(([v, lbl]) => `<option value="${v}"${type === v ? ' selected' : ''}>${lbl}</option>`).join('');

    const checkedDate = (data.checked_at || '').split('T')[0] || 'unknown';
    const baseParams = {
      status: status !== 'working' ? status : '',
      type: type !== 'all' ? type : '',
      forum: fidStr,
      user: userVal,
      q,
      sort: sort !== 'newest' ? sort : '',
    };

    const cards = pageRows.map(({ p, items, hiddenDead }) => {
      const f = FORUM_BY_ID.get(p.fid);
      const fname = f ? f.name : '';
      const mediaHtml = items.map(it => {
        if (it.t === 'yt') {
          const watchUrl = `https://www.youtube.com/watch?v=${encodeURIComponent(it.id)}`;
          const kindPill = it.k === 'embed'
            ? '<span class="pill">embed</span>'
            : '<span class="pill badge-link">link</span>';
          if (it.ok) {
            const thumb = `https://i.ytimg.com/vi/${encodeURIComponent(it.id)}/hqdefault.jpg`;
            return `
              <div class="media-item">
                <div class="yt-wrap" data-yt="${esc(it.id)}" title="Click to play video">
                  <img loading="lazy" src="${thumb}" alt="${esc(it.ti || 'YouTube video')}">
                  <div class="yt-play"><span>&#9654;</span></div>
                </div>
                <div class="media-cap">
                  <div><b>${esc(it.ti || 'YouTube video')}</b>${it.ch ? `<br><span class="small">${esc(it.ch)}</span>` : ''}</div>
                  <div>${kindPill}<a class="small" href="${watchUrl}" target="_blank" rel="noopener">YouTube &nearr;</a></div>
                </div>
              </div>`;
          }
          return `
            <div class="media-item dead">
              <div><span class="pill badge-dead">dead video</span> ${kindPill} <span class="mono">${esc(it.id)}</span></div>
              <div class="small">Unavailable (${esc(it.re || 'removed')}) &middot; <a href="${watchUrl}" target="_blank" rel="noopener">YouTube &nearr;</a> &middot; <a href="https://web.archive.org/web/*/${encodeURIComponent(watchUrl)}" target="_blank" rel="noopener">Wayback &nearr;</a></div>
            </div>`;
        }

        // Image item
        if (it.ok) {
          const dims = it.w && it.h ? `${it.w}&times;${it.h}` : '';
          const badge = it.m ? '<span class="pill badge-ok">mirrored</span>' : '<span class="pill">external</span>';
          return `
            <div class="media-item">
              <div class="media-img-wrap" data-lb-src="${esc(it.s)}" data-lb-orig="${esc(it.u)}" title="Click to zoom">
                <img loading="lazy" src="${esc(it.s)}" alt="Archived forum image" onerror="this.closest('.media-item').classList.add('dead')">
              </div>
              <div class="media-cap">
                <span class="small">${badge}${dims ? ` ${dims}` : ''}</span>
                <a class="small" href="${esc(it.s)}" target="_blank" rel="noopener">open &nearr;</a>
              </div>
            </div>`;
        }
        return `
          <div class="media-item dead">
            <div><span class="pill badge-dead">${esc(it.st === 'placeholder' ? 'placeholder' : 'dead image')}</span> <span class="small">${esc(it.re || '')}</span></div>
            <div class="mono" style="word-break:break-all">${esc(it.u)}</div>
          </div>`;
      }).join('');

      const hiddenNote = hiddenDead > 0
        ? ` &middot; <span class="small">+${hiddenDead} dead item(s) hidden</span>`
        : '';

      return `
        <div class="card">
          <div class="postmeta">
            <b>${topicLink(p.tid, p.ti)}</b> &middot; by ${userLink(p.au)} &middot; ${esc(fmtDt(p.at))}
            ${fname ? ` &middot; <a href="#/f/${p.fid}">${esc(fname)}</a>` : ''}
            &middot; ${postLink(p.tid, p.pid, 'open in thread')}${hiddenNote}
          </div>
          ${p.sn ? `<div class="snip" style="margin-bottom:6px">${esc(p.sn)}${p.sn.length >= 220 ? ' &hellip;' : ''}</div>` : ''}
          <div class="media-grid">${mediaHtml}</div>
        </div>`;
    }).join('');

    return {
      title: 'Media',
      active: '/media',
      html: `
        <h1>Media gallery</h1>
        <p class="small">Posts containing images (excluding forum smilies) and YouTube embeds or links.
        Surviving 2012 images (${fmtNum(data.mirrored_files)} unique files) are mirrored directly in this archive so they won&rsquo;t break further.
        Last audited ${esc(checkedDate)}.</p>
        <div class="card">
          <form data-route="/media" class="filters" style="margin-top:0">
            <select name="status">${statusOpts}</select>
            <select name="type">${typeOpts}</select>
            <select name="forum"><option value="">all forums</option>${forumOpts}</select>
            <input type="text" name="user" value="${esc(userVal)}" placeholder="username" size="14">
            <input type="text" name="q" value="${esc(q)}" placeholder="filter title, text, video..." size="20">
            <select name="sort">
              <option value="newest"${sort === 'newest' ? ' selected' : ''}>newest first</option>
              <option value="oldest"${sort === 'oldest' ? ' selected' : ''}>oldest first</option>
            </select>
            <button class="btn" type="submit">Apply</button>
            ${(status !== 'working' || type !== 'all' || fidStr || userVal || q || sort !== 'newest') ? '<a class="small" href="#/media">reset</a>' : ''}
          </form>
          <p class="small" style="margin:10px 0 0">
            Showing <b>${fmtNum(totalPosts)}</b> posts &middot; <b>${fmtNum(totalImgs)}</b> images &middot; <b>${fmtNum(totalVideos)}</b> videos${totalDeadHidden ? ` (${fmtNum(totalDeadHidden)} dead/placeholder items hidden)` : ''}
          </p>
        </div>
        ${pager('/media', baseParams, pageNo, totalPosts, PER_PAGE)}
        ${cards || '<div class="card">No matching posts with media.</div>'}
        ${totalPosts > PER_PAGE ? pager('/media', baseParams, pageNo, totalPosts, PER_PAGE) : ''}`,
    };
  }

  // ------------------------------------------------------------------ router

  let renderSeq = 0;

  async function route() {
    const mySeq = ++renderSeq;
    const app = document.getElementById('app');

    let rawHash = location.hash || '#/';
    if (!rawHash.startsWith('#/')) {
      if (rawHash === '' || rawHash === '#') rawHash = '#/';
      else rawHash = '#/' + rawHash.replace(/^#/, '');
    }

    const withoutHash = rawHash.slice(1); // starts with '/'
    const qIdx = withoutHash.indexOf('?');
    const path = qIdx === -1 ? withoutHash : withoutHash.slice(0, qIdx);
    const params = new URLSearchParams(qIdx === -1 ? '' : withoutHash.slice(qIdx + 1));

    try {
      await loadCore();
      if (mySeq !== renderSeq) return;

      // Redirect routes
      if (path === '/random') {
        const topics = CORE.topics;
        const pick = topics[Math.floor(Math.random() * topics.length)];
        location.replace('#/t/' + (pick ? pick[0] : 1));
        return;
      }

      const pMatch = path.match(/^\/p\/(\d+)$/);
      if (pMatch) {
        app.innerHTML = '<div class="loading">Locating post&hellip;</div>';
        await loadPosts();
        if (mySeq !== renderSeq) return;
        const pid = parseInt(pMatch[1], 10);
        const post = POST_BY_ID.get(pid);
        if (post) {
          location.replace(`#/t/${post.tid}?hl=${pid}`);
        } else {
          setView({ title: 'Post not archived', active: '', html: `<h1>Post p${pid} not found</h1><div class="card"><p>Post #${pid} is not in the guest-visible archive (it may be in a login-only forum or deleted).</p><p><a href="#/">home</a></p></div>` });
        }
        return;
      }

      let view;
      if (path === '/' || path === '') {
        view = renderHome();
      } else if (path === '/forums') {
        view = renderForumsList();
      } else if (path === '/users') {
        view = renderUsers(params);
      } else if (path === '/stats') {
        view = renderStats();
      } else if (path === '/about') {
        view = renderAbout();
      } else if (path === '/search') {
        if (!POSTS) app.innerHTML = '<div class="loading">Loading archive index for search&hellip;</div>';
        view = await renderSearch(params);
      } else if (path === '/browse') {
        if (!POSTS) app.innerHTML = '<div class="loading">Loading timeline&hellip;</div>';
        view = await renderBrowse(params);
      } else if (path === '/media') {
        if (!MEDIA) app.innerHTML = '<div class="loading">Loading media gallery&hellip;</div>';
        view = await renderMedia(params);
      } else {
        let m;
        if ((m = path.match(/^\/f\/(\d+)$/))) {
          view = renderForum(parseInt(m[1], 10), params);
        } else if ((m = path.match(/^\/t\/(\d+)$/))) {
          app.innerHTML = '<div class="loading">Loading thread&hellip;</div>';
          view = await renderThread(parseInt(m[1], 10), params);
        } else if ((m = path.match(/^\/u\/(.+)$/))) {
          if (!POSTS) app.innerHTML = '<div class="loading">Loading user profile&hellip;</div>';
          view = await renderUser(decodeURIComponent(m[1]), params);
        } else {
          view = { title: '404', active: '', html: '<h1>not found</h1><p><a href="#/">home</a></p>' };
        }
      }

      if (mySeq !== renderSeq) return;
      setView(view);
    } catch (err) {
      if (mySeq !== renderSeq) return;
      app.innerHTML = `<div class="card"><h1>Error loading archive</h1><pre class="mono">${esc(err && err.stack ? err.stack : err)}</pre></div>`;
    }
  }

  function setView(view) {
    const app = document.getElementById('app');
    document.title = `${view.title} \u2013 SwaggerCraft archive`;
    document.querySelectorAll('nav a[data-nav]').forEach(a => {
      a.classList.toggle('active', a.getAttribute('data-nav') === view.active);
    });
    app.innerHTML = view.html;

    // Bind SPA forms
    app.querySelectorAll('form[data-route]').forEach(form => {
      form.addEventListener('submit', ev => {
        ev.preventDefault();
        const target = form.getAttribute('data-route');
        const fd = new FormData(form);
        const usp = new URLSearchParams();
        for (const [k, v] of fd.entries()) {
          const sv = String(v).trim();
          // Preserve explicit empty month in /browse ("all months")
          if (sv !== '' || (target === '/browse' && k === 'month')) {
            usp.set(k, sv);
          }
        }
        const qs = usp.toString();
        navigate('#' + target + (qs ? '?' + qs : ''));
      });
    });

    // Click-to-play YouTube embeds
    app.querySelectorAll('.yt-wrap[data-yt]').forEach(el => {
      el.addEventListener('click', () => {
        const vid = el.getAttribute('data-yt');
        if (!vid) return;
        el.innerHTML = `<iframe src="https://www.youtube.com/embed/${encodeURIComponent(vid)}?autoplay=1" allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture" allowfullscreen></iframe>`;
        el.style.cursor = 'default';
      }, { once: true });
    });

    // Click-to-zoom image lightbox
    app.querySelectorAll('.media-img-wrap[data-lb-src]').forEach(el => {
      el.addEventListener('click', () => {
        const src = el.getAttribute('data-lb-src');
        if (!src) return;
        const lb = document.getElementById('lightbox');
        const img = document.getElementById('lb-img');
        const orig = document.getElementById('lb-orig');
        if (lb && img) {
          img.src = src;
          if (orig) orig.href = src;
          lb.classList.add('open');
        }
      });
    });

    if (view.scrollPid) {
      const el = document.getElementById('pid' + view.scrollPid);
      if (el) {
        el.scrollIntoView({ behavior: 'auto', block: 'center' });
        return;
      }
    }
    window.scrollTo(0, 0);
  }

  function closeLightbox() {
    const lb = document.getElementById('lightbox');
    const img = document.getElementById('lb-img');
    if (lb) lb.classList.remove('open');
    if (img) img.src = '';
  }

  window.addEventListener('DOMContentLoaded', () => {
    const lb = document.getElementById('lightbox');
    const lbClose = document.getElementById('lb-close');
    if (lb) lb.addEventListener('click', ev => { if (ev.target === lb) closeLightbox(); });
    if (lbClose) lbClose.addEventListener('click', closeLightbox);
    window.addEventListener('keydown', ev => { if (ev.key === 'Escape') closeLightbox(); });
    route();
  });
  window.addEventListener('hashchange', route);
})();
