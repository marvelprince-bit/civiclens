#!/usr/bin/env python3
"""CivicLens crawler 0.2: finds and archives PUBLIC documents, then hands them to the investigator.

    python crawler.py selfcheck                      # are all toolchain files present?
    python crawler.py crawl DIR                      # one crawl pass
    python crawler.py auto DIR --phase election --interval 3600   # crawl, investigate, publish, rebuild the website, repeat

Rules it keeps
  * Only hosts in crawl.allowed_hosts, https only (http only for hosts in allow_http_hosts), only links and sitemaps that
    sites publish. It never logs in, guesses URLs or probes unlinked paths.
  * robots.txt and Crawl-delay are honoured; if robots.txt cannot be read the host is skipped.
  * Every redirect hop is re-checked: host allowlist, no https-to-http downgrade, robots.txt for the target; each followed
    or refused redirect is written to the public log.
  * Progress is kept between runs (crawl_state.json): what was fetched, what is still queued, ETag and Last-Modified for
    conditional requests, failure back-off, and when each page is due for a re-check. A crawl that hits max_pages resumes
    where it stopped; it does not start again from the seeds.
  * Every fetched version is stored write-once under archive/objects/<sha256>, so no earlier version is ever overwritten,
    even when the site changes twice between two investigator runs.
  * Privacy is automatic: each document is screened before it is kept (see privacy.py). Voter-level documents are not kept
    at all; only their hash and the reason are recorded and published.
  * What to look for next comes from the ledger: open questions are derived from unconfirmed findings, conflicts and missing
    figures, and they steer which links are fetched first. An optional crawl.extra_questions_file (JSON list of
    {"text", "terms"}) can carry questions written by a person or a language model; these are advisory and only change
    fetch order. A model never decides what is published.

Live crawling of real sites has not been tested; the logic is tested against a local server.
"""
import argparse
import calendar
import hashlib
import heapq
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from html.parser import HTMLParser

try:
    import investigator as inv
    import triage
    import privacy  # noqa: F401
except ImportError as _e:  # pragma: no cover
    sys.stderr.write("crawler.py needs investigator.py and privacy.py in the same folder (missing: %s).\n"
                     "Unzip civiclens_toolchain.zip into one folder, then run: python investigator.py selfcheck\n" % _e)
    sys.exit(2)

UA = "CivicLens-Crawler/0.2 (public records; contact the publisher)"
RELEVANT = ["result", "register", "voter", "election", "audit", "report", "pvc", "accredit", "collation", "ec8", "declaration",
            "procurement", "budget", "financ", "annex", "statistic", "cvr", "revalidation", "polling", "ballot", "bvas", "irev"]
EXT = {"application/pdf": ".pdf", "text/html": ".html", "text/csv": ".csv", "text/plain": ".txt", "application/json": ".json"}
KEEP = {".pdf", ".html", ".htm", ".csv", ".txt", ".json", ".xlsx", ".xls", ".doc", ".docx"}
STOP = {"the", "for", "and", "with", "that", "from", "this", "other", "than", "find", "figures", "source", "doc"}
REDIRECTS = (301, 302, 303, 307, 308)


class RedirectRefused(Exception):
    pass


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links, self.title, self._in_title, self._href, self._text = [], "", False, None, []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "title":
            self._in_title = True
        if tag == "a" and a.get("href"):
            self._href, self._text = a["href"], []

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag == "a" and self._href:
            self.links.append((self._href, " ".join(self._text)))
            self._href = None

    def handle_data(self, d):
        if self._in_title:
            self.title += d
        if self._href is not None:
            self._text.append(d)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def norm(url):
    u = urllib.parse.urldefrag(url)[0]
    p = urllib.parse.urlparse(u)
    return urllib.parse.urlunparse((p.scheme, p.netloc.lower(), p.path or "/", "", p.query, ""))


class HostDown(Exception):
    pass


def s3_missing(code, headers, data):
    """Amazon's file storage answers 403 AccessDenied, not 404, for a file that is not there when listing is off. So this exact answer means the host publishes no robots.txt
    (RFC 9309, 2.3.1.3, also treats it so). Any other 403 still means keep out, and a refusal of the file itself is never retried another way."""
    return code == 403 and any(k.lower() == "server" and str(v).lower() == "amazons3" for k, v in (headers or {}).items()) and b"<Code>AccessDenied</Code>" in (data or b"")


class Crawler:
    def __init__(self, cfg):
        self.cfg = cfg
        self.primary = set(cfg.get("allowed_hosts", []))
        self.context = set(cfg.get("context_hosts", [])) - self.primary
        self.hosts = self.primary | self.context
        self.http_ok = set(cfg.get("allow_http_hosts", []))
        self.delay = float(cfg.get("delay", 2.0))
        self.robots = {}
        self.opener = urllib.request.build_opener(_NoRedirect)
        self.last = {}   # host -> time of the last request: the politeness delay is per host, so a slow site never holds up the others
        self.host_delay = {}
        self.notes = []  # (kind, text) for the public log
        self.timeout = float(cfg.get("timeout", 20))
        self.max_seconds = float(cfg.get("max_seconds_per_request", 90))   # whole-transfer limit; the socket timeout alone lets a trickling server hold a request for minutes
        self.down = {}   # host -> reason: a host that cannot be reached is skipped for the rest of this run, so one dead site cannot stall the others

    def is_context(self, url):
        return urllib.parse.urlparse(url).hostname in self.context

    def allowed(self, url):
        p = urllib.parse.urlparse(url)
        if p.hostname not in self.hosts:
            return False
        return p.scheme == "https" or (p.scheme == "http" and p.hostname in self.http_ok)

    def _raw(self, url, headers=None, max_bytes=25_000_000):
        if not self.allowed(url):
            raise ValueError("not allowed: " + url)
        host = urllib.parse.urlparse(url).hostname
        if host in self.down:
            raise HostDown("%s skipped for this run: %s" % (host, self.down[host]))
        wait = self.host_delay.get(host, self.delay) - (time.time() - self.last.get(host, 0.0))
        if wait > 0:
            time.sleep(wait)
        self.last[host] = time.time()
        h = {"User-Agent": UA}
        h.update(headers or {})
        limit = min(self.max_seconds, 30.0) if max_bytes <= 5_000_000 else self.max_seconds
        try:
            start = time.time()
            with self.opener.open(urllib.request.Request(url, headers=h), timeout=self.timeout) as r:
                parts, size = [], 0
                while True:
                    chunk = r.read(65536)
                    if not chunk:
                        break
                    parts.append(chunk)
                    size += len(chunk)
                    if size > max_bytes:
                        raise ValueError("too large")
                    if time.time() - start > limit:
                        raise TimeoutError("transfer took longer than %d seconds" % limit)
                return r.status, dict(r.headers), b"".join(parts)
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read(4096) if e.code == 403 else b""
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            if not isinstance(e, urllib.error.HTTPError):
                self.down[host] = type(getattr(e, "reason", e)).__name__
                self.notes.append(("fetch_failed", "Host could not be reached and is skipped until the next run: %s (%s)" % (host, self.down[host])))
            raise

    def redirect_ok(self, old, new, for_robots=False):
        po, pn = urllib.parse.urlparse(old), urllib.parse.urlparse(new)
        if not self.allowed(new):
            return False, "target host or scheme is not allowed"
        if po.scheme == "https" and pn.scheme == "http":
            return False, "downgrade from https to http"
        if for_robots:
            return (po.netloc == pn.netloc), "robots.txt may only redirect within the same host"
        if not self.can_fetch(new):
            return False, "target is disallowed by robots.txt"
        return True, ""

    def get(self, url, cond=None, for_robots=False, max_bytes=25_000_000):
        """Fetch with manual, fully checked redirects. Returns (status, headers, data, final_url, chain)."""
        cur, chain, headers = url, [url], dict(cond or {})
        for _ in range(4):
            code, h, data = self._raw(cur, headers, max_bytes)
            headers = {}
            if code in REDIRECTS:
                loc = h.get("Location")
                if not loc:
                    return code, h, b"", cur, chain
                nxt = norm(urllib.parse.urljoin(cur, loc))
                ok, why = self.redirect_ok(cur, nxt, for_robots)
                if not ok:
                    self.notes.append(("redirect_refused", "Redirect refused (%s): %s -> %s" % (why, cur, nxt)))
                    raise RedirectRefused("%s -> %s: %s" % (cur, nxt, why))
                self.notes.append(("redirect_followed", "Redirect followed: %s -> %s" % (cur, nxt)))
                cur = nxt
                chain.append(nxt)
                continue
            return code, h, data, cur, chain
        raise ValueError("too many redirects from " + url)

    def robots_for(self, url):
        p = urllib.parse.urlparse(url)
        key = (p.scheme, p.netloc)
        if key not in self.robots:
            rp = urllib.robotparser.RobotFileParser()
            try:
                code, h, data, _, _ = self.get("%s://%s/robots.txt" % key, for_robots=True, max_bytes=1_000_000)
                if code == 200:
                    rp.parse(data.decode("utf-8", "replace").splitlines())
                elif code in (404, 410) or s3_missing(code, h, data):
                    rp.parse([])
                else:
                    rp.parse(["User-agent: *", "Disallow: /"])
            except Exception:
                rp.parse(["User-agent: *", "Disallow: /"])
            self.robots[key] = rp
            cd = rp.crawl_delay(UA) or rp.crawl_delay("*")
            if cd:
                self.host_delay[p.hostname] = max(self.delay, float(cd))
        return self.robots[key]

    def can_fetch(self, url):
        return self.robots_for(url).can_fetch(UA, url)


# ------------------------------------------------------------------ research questions
def words(text):
    return sorted({w for w in re.findall(r"[a-z0-9]{3,}", text.lower()) if w not in STOP})


def research_questions(db, d, cfg):
    """Derive what the system still needs to know, from the ledger. Returns a list of question dicts and syncs the
    ledger table so citizens can see what is being looked for."""
    qs = {}

    def add(text, terms, reason, origin, finding_id=None, prefer_not=()):
        qid = hashlib.sha256(text.encode()).hexdigest()[:12]
        qs[qid] = {"id": qid, "text": text, "terms": sorted(set(terms)), "reason": reason, "origin": origin,
                   "finding_id": finding_id, "prefer_not": sorted(set(prefer_not))}

    for r in db.execute("SELECT id, payload FROM findings WHERE status='published'").fetchall():
        p = json.loads(r["payload"])
        if p.get("code", "").startswith("AUD-") or p.get("evidence_level") != "preliminary":
            continue
        labels = sorted({o["label"] for o in p.get("operands", [])})
        groups = sorted({o["origin_group"] for o in p.get("operands", []) if o.get("origin_group")})
        scope = p.get("scope", "")
        if p.get("kind") == "conflict":
            add("Find the primary document or a correction notice for %s in %s" % (", ".join(labels), scope),
                words(" ".join(labels) + " " + scope + " correction notice"), "open conflict", "ledger", r["id"], groups)
        else:
            add("Find an independent source, not %s, that reports %s for %s" % (" or ".join(groups) or "the same origin", ", ".join(labels), scope),
                words(" ".join(labels) + " " + scope), "single-origin discrepancy", "ledger", r["id"], groups)
    by_scope = {}
    for c in inv.current_claims(db):
        if c["scope"]:
            by_scope.setdefault(c["scope"], set()).add(c["metric"])
    for scope, have in by_scope.items():
        for code, title, kind, left, rest in inv.RELATIONS:
            parts = [rest] if isinstance(rest, str) else rest
            need = [left] + parts
            present = [m for m in need if m in have]
            if present and len(present) < len(need):
                missing = [inv.LABEL[m] for m in need if m not in have]
                add("Find reported figures for %s in %s" % (", ".join(missing), scope), words(" ".join(missing) + " " + scope),
                    "figure missing for check " + code, "ledger")
    extra = cfg.get("extra_questions_file", "investigation_questions.json")   # written each cycle by investigate.py
    if extra and os.path.exists(os.path.join(d, extra)):
        try:
            with open(os.path.join(d, extra), encoding="utf-8") as fh:
                for item in json.load(fh):
                    add(str(item["text"])[:300], [str(t).lower() for t in item.get("terms", [])], "advisory question", "external-advisory")
        except Exception:
            pass
    t = inv.now()
    for q in qs.values():
        db.execute("INSERT INTO questions(id,text,reason,origin,finding_id,status,created) VALUES(?,?,?,?,?,?,?) "
                   "ON CONFLICT(id) DO UPDATE SET status='open', closed=NULL", (q["id"], q["text"], q["reason"], q["origin"], q["finding_id"], "open", t))
    for r in db.execute("SELECT id FROM questions WHERE status='open'").fetchall():
        if r["id"] not in qs:
            db.execute("UPDATE questions SET status='closed', closed=? WHERE id=?", (t, r["id"]))
    db.commit()
    return list(qs.values())


def relevance(url, text):
    s = (url + " " + text).lower()
    return sum(1 for k in RELEVANT if k in s) + (2 if url.lower().endswith(".pdf") else 0)


def question_boost(url, text, questions):
    hay = (url + " " + text).lower()
    host = urllib.parse.urlparse(url).hostname
    b = 0
    for q in questions:
        hits = sum(1 for t in q["terms"] if t in hay)
        if hits:
            b += min(hits, 3) * 3 + (2 if q["prefer_not"] and host not in q["prefer_not"] else 0)
    return min(b, 30)


def sitemap_urls(c, base):
    out = []
    p = urllib.parse.urlparse(base)
    sm = "%s://%s/sitemap.xml" % (p.scheme, p.netloc)
    try:
        if c.allowed(sm) and c.can_fetch(sm):
            code, _, data, _, _ = c.get(sm, max_bytes=5_000_000)
            if code == 200:
                out = [norm(u) for u in re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", data.decode("utf-8", "replace"))]
    except Exception:
        pass
    return out


def scope_for(cfg, title, url, sid):
    for rule in cfg.get("scope_rules", []):
        if re.search(rule["pattern"], title + " " + url, re.I):
            return rule["scope"]
    return "doc:" + sid


# ------------------------------------------------------------------ state
def load_state(d):
    p = os.path.join(d, "crawl_state.json")
    st = {"urls": {}, "pending": {}, "aliases": {}, "runs": 0}
    if os.path.exists(p):
        with open(p, encoding="utf-8") as fh:
            raw = json.load(fh)
        if "urls" in raw:
            st.update(raw)
    return st


def save_state(d, st):
    p = os.path.join(d, "crawl_state.json")
    inv.write_file(p + ".tmp", json.dumps(st, indent=1))
    os.replace(p + ".tmp", p)


def _seen(db, url, ok, why=""):
    try:
        import coverage
        coverage.note_fetch(db, url, ok, why)
    except Exception:
        pass


def effective_recheck(cfg, now):
    """Seconds between re-fetches. Normally recheck_hours; within a day and a half of an election day (settings crawl.live_dates, YYYY-MM-DD) it is live_recheck_hours (default half an hour) so live blogs are re-read as they change."""
    base = float(cfg.get("recheck_hours", 6)) * 3600
    for ld in cfg.get("live_dates") or []:
        try:
            start = calendar.timegm(time.strptime(ld, "%Y-%m-%d"))
        except ValueError:
            continue
        if start - 43200 <= now <= start + 86400 + 43200:
            return min(base, float(cfg.get("live_recheck_hours", 0.5)) * 3600)
    return base


def crawl(d, progress=None):
    conf = inv.load_config(d)
    cfg = conf.get("crawl") or {}
    seeds = [norm(s) for s in cfg.get("seeds", []) + cfg.get("context_seeds", [])]
    if not seeds:
        raise ValueError("no seeds configured")
    c = Crawler(cfg)
    max_pages, max_depth = int(cfg.get("max_pages", 200)), int(cfg.get("max_depth", 3))
    recheck = effective_recheck(cfg, time.time())
    retry = float(cfg.get("retry_hours", 24)) * 3600
    state = load_state(d)
    urls, pending, aliases = state["urls"], state["pending"], state["aliases"]
    os.makedirs(os.path.join(d, "archive", ".incoming"), exist_ok=True)
    db = inv.open_db(d)
    questions = research_questions(db, d, cfg)
    now_ts = time.time()
    sm_done = state.setdefault("sitemaps", {})
    sm_every = float(cfg.get("sitemap_hours", 24)) * 3600
    for s in seeds:
        st = urls.get(s)
        if not st or now_ts - st.get("last_fetched_ts", 0) >= recheck:
            pending.setdefault(s, {"depth": 0, "text": "seed"})
    deadline = now_ts + float(cfg.get("max_minutes", 8)) * 60   # one pass stops here and resumes next cycle, so later stages still run
    for s in seeds:   # sitemaps only for official hosts (news sitemaps are huge indexes), and at most once a day per host
        host = urllib.parse.urlparse(s).hostname
        if c.is_context(s) or not cfg.get("sitemaps", True) or now_ts - sm_done.get(host, 0) < sm_every or time.time() > deadline - 60:
            continue
        sm_done[host] = now_ts
        for u in sitemap_urls(c, s):
            if c.allowed(u) and u not in urls and u not in aliases:
                pending.setdefault(u, {"depth": 1, "text": ""})
    for u, st in urls.items():                               # pages due for a re-check
        if st.get("last_fetched_ts") and now_ts - st["last_fetched_ts"] >= recheck:
            pending.setdefault(u, {"depth": st.get("depth", 0), "text": ""})
    heap = [(-(relevance(u, p["text"]) + question_boost(u, p["text"], questions) + (100 if p["text"] == "seed" else 0)), p["depth"], u)
            for u, p in pending.items()]
    heapq.heapify(heap)
    stats = {"time_limit": False, "fetched": 0, "unchanged": 0, "new": [], "changed": [], "blocked_by_robots": 0, "redirects_refused": 0,
             "quarantined": 0, "errors": [], "still_queued": 0, "left": 0, "context_kept": 0}
    tconf = triage.conf(d) if triage.enabled(triage.conf(d)) else None
    if tconf is not None:
        db.executescript(triage.TSCHEMA)
    registry = conf.get("sources", [])
    known = {s["id"]: s for s in registry}
    ctx_max, ctx_depth, ctx_done = int(cfg.get("context_max_pages", 100)), int(cfg.get("context_depth", 1)), 0
    try:
        while heap and stats["fetched"] + stats["unchanged"] < max_pages:
            if time.time() > deadline:
                stats["time_limit"] = True
                break
            _, depth, url = heapq.heappop(heap)
            if urllib.parse.urlparse(url).hostname in c.down:
                continue   # stays pending for the next run
            if c.is_context(url):
                if ctx_done >= ctx_max or depth > ctx_depth:
                    continue
                ctx_done += 1
            if url in aliases and aliases[url] != url:
                pending.pop(url, None)
                continue
            st = urls.setdefault(url, {"depth": depth})
            if st.get("fails", 0) >= 3 and now_ts - st.get("last_attempt_ts", 0) < retry:
                continue
            if not c.allowed(url):
                pending.pop(url, None)
                continue
            if not c.can_fetch(url):
                stats["blocked_by_robots"] += 1
                st["blocked_robots"] = True
                st["last_attempt_ts"] = time.time()
                pending.pop(url, None)
                continue
            cond = {}
            if st.get("etag"):
                cond["If-None-Match"] = st["etag"]
            if st.get("last_modified"):
                cond["If-Modified-Since"] = st["last_modified"]
            st["last_attempt_ts"] = time.time()
            try:
                code, headers, data, final, chain = c.get(url, cond)
            except RedirectRefused as e:
                stats["redirects_refused"] += 1
                st["fails"] = 3
                pending.pop(url, None)
                stats["errors"].append(str(e))
                continue
            except Exception as e:
                st["fails"] = st.get("fails", 0) + 1
                stats["errors"].append("%s: %s" % (url, e))
                _seen(db, url, False, type(e).__name__)
                continue
            _seen(db, url, True) if code in (200, 304) and (data or code == 304) else None
            if code == 304:
                stats["unchanged"] += 1
                st["last_fetched_ts"], st["fails"] = time.time(), 0
                links = st.get("links", [])
                pending.pop(url, None)
            elif code != 200 or not data:
                st["fails"] = st.get("fails", 0) + 1
                stats["errors"].append("%s: HTTP %s" % (url, code))
                _seen(db, url, False, "HTTP %s" % code)
                continue
            else:
                stats["fetched"] += 1
                pending.pop(url, None)
                if final != url:
                    aliases[final] = url
                    st["final_url"] = final
                ctype = (headers.get("Content-Type") or "").split(";")[0].strip().lower()
                ext = EXT.get(ctype) or os.path.splitext(urllib.parse.urlparse(final).path)[1].lower() or ".html"
                links = []
                if ext in KEEP:
                    sid = "auto-" + inv.sha_bytes(url.encode())[:10]
                    title = os.path.basename(urllib.parse.urlparse(final).path) or url
                    if ext in (".html", ".htm"):
                        lp = _Links()
                        lp.feed(data.decode("utf-8", "replace"))
                        title = " ".join(lp.title.split()) or title
                        links = [[norm(urllib.parse.urljoin(final, h)), t] for h, t in lp.links][:300]
                    h = inv.sha_bytes(data)
                    tmp = os.path.join(d, "archive", ".incoming", sid + ext)
                    inv.write_file(tmp, data, "wb")
                    verdict = inv.privacy_verdict(tmp)
                    entry = known.get(sid)
                    left_page = False
                    if tconf is not None and c.is_context(final) and not verdict["voter_level"]:
                        left_page = not triage.decide(db, tconf, final, title, ext, data, tmp, h)
                    if verdict["voter_level"]:
                        os.remove(tmp)
                        stats["quarantined"] += 1
                        if st.get("sha256") != h or not st.get("quarantined"):
                            inv.event(db, "private_data_quarantined",
                                      "Set aside automatically: the document appears to contain voter-level personal data (%s). It was not kept, "
                                      "published or analysed. Only its SHA-256 is recorded." % verdict["reason"], source_id=sid)
                        st.update(sha256=h, id=sid, quarantined=True)
                        flag = {"quarantined": True, "sha256": h}
                    elif left_page:
                        os.remove(tmp)
                        stats["left"] += 1
                        st.update(sha256=h, id=sid, quarantined=False, left=True)
                        flag = {}
                    else:
                        if tconf is not None and c.is_context(final):
                            stats["context_kept"] += 1
                        for old in os.listdir(os.path.join(d, "archive")):
                            if os.path.splitext(old)[0] == sid and old != sid + ext:
                                os.remove(os.path.join(d, "archive", old))
                        inv.store_object(d, data, ext)
                        os.replace(tmp, os.path.join(d, "archive", sid + ext))
                        prev = st.get("sha256")
                        if inv.record_version(db, sid, h, ext, len(data)):
                            if not prev:
                                stats["new"].append(url)
                                inv.event(db, "new_document", "Discovered and archived: " + url, source_id=sid)
                            elif prev != h:
                                stats["changed"].append(url)
                                inv.event(db, "version_archived", "New version archived: %s... to %s... (%s)" % (prev[:12], h[:12], url), source_id=sid)
                        st.update(sha256=h, id=sid, quarantined=False)
                        flag = {}
                    st["etag"], st["last_modified"] = headers.get("ETag"), headers.get("Last-Modified")
                    st["last_fetched_ts"], st["last_fetched"], st["fails"], st["links"] = time.time(), inv.now(), 0, links
                    if entry is None and not left_page:
                        entry = {"id": sid, "title": title, "url": final, "origin_group": ("context:" if c.is_context(final) else "") + urllib.parse.urlparse(final).hostname,
                                 "scope": scope_for(cfg, title, final, sid), "as_of": headers.get("Last-Modified"), "fetch": False,
                                 "auto": True, "depth": depth}
                        registry.append(entry)
                        known[sid] = entry
                    if entry is not None:
                        entry.update(flag) if flag else (entry.pop("quarantined", None), entry.pop("sha256", None))
                    if progress:
                        progress(url)
            if depth < max_depth:
                for u, t in links:
                    if u not in urls and u not in aliases and u not in pending and c.allowed(u):
                        pending[u] = {"depth": depth + 1, "text": t}
                        heapq.heappush(heap, (-(relevance(u, t) + question_boost(u, t, questions)), depth + 1, u))
        for kind, text in c.notes:
            inv.event(db, kind, text)
        if tconf is not None:
            if stats["left"] or stats["context_kept"]:
                inv.event(db, "triage", "Pages from other sources were scored by fixed rules: %d kept privately, %d left (address, title, fingerprint, score and reasons are listed in the triage file; left pages are not stored)."
                          % (stats["context_kept"], stats["left"]))
            triage.write_csv(db, d)
        db.commit()
    finally:
        db.close()
        state["runs"] = state.get("runs", 0) + 1
        stats["still_queued"] = len(pending)
        conf["sources"] = registry
        inv.write_file(os.path.join(d, "sources.json"), json.dumps(conf, indent=2))
        save_state(d, state)
    return stats


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("selfcheck")
    a = sub.add_parser("crawl"); a.add_argument("dir")
    b = sub.add_parser("auto"); b.add_argument("dir"); b.add_argument("--phase", default="before", choices=["before", "election", "after"])
    b.add_argument("--interval", type=int, default=3600); b.add_argument("--once", action="store_true")
    b.add_argument("--no-site", action="store_true", help="do not rebuild the public website after each pass")
    args = ap.parse_args(argv)
    if args.cmd == "selfcheck":
        return inv.selfcheck()
    if args.cmd == "crawl":
        s = crawl(args.dir)
        print(json.dumps({k: (len(v) if isinstance(v, list) else v) for k, v in s.items()}))
        for e in s["errors"][:10]:
            print("error:", e)
    else:
        while True:
            s = crawl(args.dir)
            stats, notes, feed = inv.run_once(args.dir, args.phase, False)
            site_note = ""
            if not args.no_site:
                try:
                    import civiclens_site
                    site_note = " site pages %d" % civiclens_site.build(args.dir)["pages"]
                except Exception as e:  # the site must never stop the investigation loop
                    site_note = " site build failed: %s" % str(e)[:120]
            print(inv.now(), "crawled", s["fetched"], "unchanged", s["unchanged"], "queued", s["still_queued"], "new", len(s["new"]),
                  "changed", len(s["changed"]), json.dumps(stats) + site_note, flush=True)
            if args.once:
                break
            time.sleep(args.interval)
    return 0


if __name__ == "__main__":
    sys.exit(main())
