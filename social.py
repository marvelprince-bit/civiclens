#!/usr/bin/env python3
"""Daily digest of the newest verified discoveries, posted automatically to X and Instagram.

    py social.py preview DIR       compose today's digest and write it to DIR/public/social/ (posts nothing)
    py social.py run DIR           what the runner does every cycle: post once per day, at or after the configured hour
    py social.py status DIR

Nothing is written here that is not already in the public history. Every item is the text of a line that the publishing guard already passed (agent_published), cut only
at sentence boundaries; if the first sentence alone does not fit, a fixed sentence is used and the reader is sent to the full text. The banned-word guard runs again on every
post. The closing line "Not a statement about cause" is part of every post and is never cut. Retractions (finding_withdrawn) are posted as "Correction" lines and do not count
towards the number of discoveries. If fewer than the maximum qualify, fewer are posted; if none qualify, nothing is posted. There is no filler.

Settings (sources.json, "social"); everything is off until "enabled" is true, and "dry_run" defaults to true:
    {"enabled": false, "dry_run": true, "platforms": ["x", "instagram"], "max_items": 7, "post_hour_utc": 17, "lookback_hours": 24,
     "base_url": "https://your-public-site", "x_link_in_last_post_only": true}
Keys live only in environment variables, typed by the owner on the server:
    X:          X_API_KEY, X_API_SECRET, X_ACCESS_TOKEN, X_ACCESS_SECRET     (OAuth 1.0a user context; posts one thread per day)
    Instagram:  IG_USER_ID, IG_ACCESS_TOKEN                                  (professional account; one carousel per day; the card images must be reachable at base_url)
The runner never signs in to either site. It stops by itself when the history is halted. "enabled": false stops it at once.
"""
import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import textwrap
import time
import urllib.error
import urllib.parse
import urllib.request

import agents as A
import relevance
import investigator as inv

KIND_WEIGHT = {"form_check": 9, "collation_bound": 9, "photo_differs_from_inec_form": 8, "witness_photos_differ": 8, "reported_figure_differs": 7,
               "documents_differ": 6, "structured_difference": 6, "claim_check": 5, "investigation_update": 4}
LABEL = {"form_check": "Form check", "collation_bound": "Collation check", "photo_differs_from_inec_form": "Photo and form differ", "witness_photos_differ": "Photos differ",
         "reported_figure_differs": "Reported figures differ", "documents_differ": "Documents differ", "structured_difference": "Records differ", "claim_check": "Claim check",
         "investigation_update": "Update"}
FALLBACK = "Two published records give different figures for the same thing. The full text, with both sources and the arithmetic, is on the site."
SUFFIX = "Not a statement about cause."
DISCLAIM = ("A difference between records is a lead for people to check, not a finding of wrongdoing. Everything here is already in CivicLens's public history, "
            "with its sources and arithmetic.")
SCHEMA = """
CREATE TABLE IF NOT EXISTS social_posts(id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT, platform TEXT, seq INTEGER, at TEXT, status TEXT, remote_id TEXT, error TEXT, UNIQUE(day, platform, seq));
"""
X_URL = "https://api.x.com/2/tweets"
IG_HOST = "https://graph.instagram.com/v21.0"
# X pay-per-use list prices seen on 2026-12-24 (check the developer portal): a post $0.015, a post that contains a link $0.20.
X_COST_POST, X_COST_LINK_POST = 0.015, 0.20


def now_dt():
    return time.gmtime()


def cfg(d):
    try:
        c = inv.load_config(d).get("social") or {}
    except (OSError, ValueError):
        c = {}
    out = {"enabled": False, "dry_run": True, "platforms": ["x", "instagram"], "max_items": 7, "post_hour_utc": 17, "lookback_hours": 24, "base_url": "", "x_link_in_last_post_only": True}
    out.update(c)
    if not out.get("base_url"):
        try:
            out["base_url"] = (inv.load_config(d).get("site") or {}).get("base_url", "") or ""
        except (OSError, ValueError):
            pass
    out["max_items"] = max(1, min(int(out["max_items"]), 10))
    return out


def open_ledger(d):
    db = inv.open_db(d)
    db.executescript(SCHEMA)
    return db


def sentences(text):
    flat = re.sub(r"\s+", " ", text or "").strip()
    return [s for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'])", flat) if s]


def body_of(text):
    """The published text without its closing 'not a statement about cause' sentence (it is added back as a fixed suffix)."""
    ss = [s for s in sentences(text) if A.NOT_CAUSE not in s.lower()]
    return ss


def fit(text, budget):
    """Whole sentences only. Returns the text that fits, or '' when not even the first sentence does."""
    out = ""
    for s in body_of(text):
        cand = (out + " " + s).strip()
        if len(cand) > budget:
            break
        out = cand
    return out


def candidates(db, since_iso, kinds=tuple(KIND_WEIGHT)):
    q = ",".join("?" * len(kinds))
    rows = db.execute("SELECT key, at, kind, text FROM agent_published WHERE kind IN (%s) AND at > ? ORDER BY at DESC" % q, tuple(kinds) + (since_iso,)).fetchall()
    seen, out = set(), []
    for r in rows:
        k = re.sub(r"\W+", " ", (r["text"] or "").lower())[:90]
        if k in seen:
            continue
        seen.add(k)
        r = dict(r)
        r["tier"] = relevance.tier(r["text"])
        if r["tier"] == "archive":                      # general budgets, procurement and promises are kept but are not posted before the elections end
            continue
        out.append(r)
    out.sort(key=lambda r: (r["tier"] != "2027", -KIND_WEIGHT.get(r["kind"], 1), -time.mktime(time.strptime(r["at"][:19], "%Y-%m-%dT%H:%M:%S"))))
    return out


def corrections(db, since_iso):
    return [dict(r) for r in db.execute("SELECT key, at, kind, text FROM agent_published WHERE kind='finding_withdrawn' AND at > ? ORDER BY at", (since_iso,)).fetchall()]


def compose(d, db, day, since_iso, c=None):
    c = c or cfg(d)
    base = (c.get("base_url") or "").rstrip("/")
    link = (base + "/records") if base else "(site address not set)"
    picked = candidates(db, since_iso)[:c["max_items"]]
    items = []
    for i, r in enumerate(picked, 1):
        full = " ".join(body_of(r["text"])) or r["text"]
        head = "%d/%d %s: " % (i, len(picked), LABEL.get(r["kind"], "Difference"))
        short = fit(r["text"], 280 - len(head) - len(SUFFIX) - 1)
        fell_back = not short
        if fell_back:
            short = FALLBACK
            if len(head) + len(short) + len(SUFFIX) + 1 > 280:
                short = short[: 280 - len(head) - len(SUFFIX) - 2].rsplit(" ", 1)[0] + "."
        tweet = A.guard("%s%s %s" % (head, short, SUFFIX))
        items.append({"n": i, "key": r["key"], "kind": r["kind"], "published_at": r["at"], "tweet": tweet, "card_text": A.guard(full if len(full) <= 520 else (fit(r["text"], 520) or FALLBACK)),
                      "used_fallback": fell_back})
    corr = [A.guard("Correction: " + (fit(x["text"], 250) or "an earlier published difference was withdrawn; see the public history.")) for x in corrections(db, since_iso)][:3]
    n = len(items)
    cover = A.guard("CivicLens, %s: %d difference%s found between public records in the last 24 hours. %s" % (day, n, "" if n == 1 else "s", SUFFIX))
    thread = [cover] + [it["tweet"] for it in items] + corr
    last = thread[-1]
    tail = (" Sources and arithmetic: %s" % link)
    if len(last) + len(tail) <= 280:
        thread[-1] = last + tail
    else:
        thread.append("Sources and arithmetic for every item: %s" % link)
    caption = "\n\n".join([cover] + ["%d. %s" % (it["n"], it["card_text"]) for it in items] + corr + [DISCLAIM, "Link in bio. #Nigeria #Elections2027 #CivicTech"])[:2150]
    return {"day": day, "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", now_dt()), "items": items, "corrections": corr, "thread": thread, "caption": caption, "link": link,
            "x_posts": len(thread), "x_estimated_cost_usd": round(X_COST_POST * (len(thread) - sum(1 for t in thread if "http" in t)) + X_COST_LINK_POST * sum(1 for t in thread if "http" in t), 3)}


def render_cards(digest, outdir):
    """1080x1080 JPEG cards: a cover and one per item. Plain text on a solid background, written by the same code every day."""
    from PIL import Image, ImageDraw, ImageFont
    os.makedirs(outdir, exist_ok=True)
    fp = None
    for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/dejavu/DejaVuSans.ttf", "C:/Windows/Fonts/arial.ttf"):
        if os.path.exists(p):
            fp = p
            break
    def font(sz, bold=False):
        try:
            bp = fp.replace("DejaVuSans.ttf", "DejaVuSans-Bold.ttf") if (bold and fp and "DejaVu" in fp) else fp
            return ImageFont.truetype(bp, sz)
        except Exception:
            return ImageFont.load_default()
    paths = []

    def card(name, title, body, foot):
        im = Image.new("RGB", (1080, 1080), "#0b5d3b")
        dr = ImageDraw.Draw(im)
        dr.rectangle([60, 60, 1020, 1020], fill="#f3f5f1")
        dr.text((100, 100), "CivicLens", fill="#0b5d3b", font=font(46, True))
        dr.text((100, 170), title, fill="#17302a", font=font(40, True))
        y = 260
        for line in textwrap.wrap(body, 44):
            dr.text((100, y), line, fill="#17302a", font=font(36)); y += 52
            if y > 880:
                break
        dr.text((100, 930), foot, fill="#5d746b", font=font(26))
        dr.text((100, 970), "Not a statement about cause.", fill="#5d746b", font=font(26))
        p = os.path.join(outdir, name)
        im.save(p, "JPEG", quality=90)
        paths.append(p)
    n = len(digest["items"])
    card("0.jpg", digest["day"], "%d difference%s found between public records. Swipe to read each one." % (n, "" if n == 1 else "s"), "Leads for people to check, not findings of wrongdoing.")
    for it in digest["items"]:
        card("%d.jpg" % it["n"], "%d of %d  %s" % (it["n"], n, LABEL.get(it["kind"], "Difference")), it["card_text"], digest["day"])
    return paths


# ------------------------------------------------------------------ transport
def http_json(method, url, headers, body=None, timeout=60):
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read(2_000_000)
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read(200_000) or b"{}")
        except ValueError:
            return e.code, {}


def _pct(s):
    return urllib.parse.quote(str(s), safe="~")


def oauth1_header(method, url, env, nonce=None, ts=None):
    """OAuth 1.0a user-context header. A JSON body is not part of the signature."""
    p = {"oauth_consumer_key": env["X_API_KEY"], "oauth_nonce": nonce or secrets.token_hex(16), "oauth_signature_method": "HMAC-SHA1",
         "oauth_timestamp": str(ts or int(time.time())), "oauth_token": env["X_ACCESS_TOKEN"], "oauth_version": "1.0"}
    base = "&".join([method.upper(), _pct(url), _pct("&".join("%s=%s" % (_pct(k), _pct(v)) for k, v in sorted(p.items())))])
    key = _pct(env["X_API_SECRET"]) + "&" + _pct(env["X_ACCESS_SECRET"])
    p["oauth_signature"] = base64.b64encode(hmac.new(key.encode(), base.encode(), hashlib.sha1).digest()).decode()
    return "OAuth " + ", ".join('%s="%s"' % (_pct(k), _pct(v)) for k, v in sorted(p.items()))


def record(db, day, platform, seq, status, remote_id="", error=""):
    db.execute("INSERT OR REPLACE INTO social_posts(day,platform,seq,at,status,remote_id,error) VALUES(?,?,?,?,?,?,?)",
               (day, platform, seq, time.strftime("%Y-%m-%dT%H:%M:%SZ", now_dt()), status, remote_id, error[:300]))
    db.commit()


def done_seqs(db, day, platform):
    return {r["seq"]: r["remote_id"] for r in db.execute("SELECT seq, remote_id FROM social_posts WHERE day=? AND platform=? AND status='posted'", (day, platform))}


def post_x(db, digest, env, http=http_json):
    """One thread. Each post is recorded the moment it is accepted, so a failure half way resumes at the next post and never repeats one."""
    done = done_seqs(db, digest["day"], "x")
    prev = done.get(max(done)) if done else None
    for seq, text in enumerate(digest["thread"]):
        if seq in done:
            continue
        body = {"text": text}
        if prev:
            body["reply"] = {"in_reply_to_tweet_id": prev}
        data = json.dumps(body).encode()
        st, j = http("POST", X_URL, {"Authorization": oauth1_header("POST", X_URL, env), "Content-Type": "application/json"}, data)
        rid = ((j or {}).get("data") or {}).get("id")
        if st not in (200, 201) or not rid:
            record(db, digest["day"], "x", seq, "failed", "", "HTTP %s %s" % (st, json.dumps(j)[:200]))
            return {"ok": False, "posted": len(done_seqs(db, digest["day"], "x")), "error": "HTTP %s" % st}
        record(db, digest["day"], "x", seq, "posted", rid)
        prev = rid
    return {"ok": True, "posted": len(digest["thread"])}


def reachable(url):
    try:
        req = urllib.request.Request(url, method="HEAD")
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status == 200 and "image" in (r.headers.get("Content-Type") or "")
    except Exception:
        return False


def post_instagram(db, digest, env, http=http_json, sleep=time.sleep, reach=reachable):
    day = digest["day"]
    if done_seqs(db, day, "instagram"):
        return {"ok": True, "posted": 1, "note": "already posted today"}
    base = digest["base_url"]
    if not base:
        record(db, day, "instagram", 0, "failed", "", "base_url not set: Instagram needs a public address for the card images")
        return {"ok": False, "error": "base_url not set"}
    first = "%s/social/%s/0.jpg" % (base, day)
    if not reach(first):
        record(db, day, "instagram", 0, "failed", "", "card images are not reachable at %s yet; will retry" % first)
        return {"ok": False, "error": "card images not reachable yet"}
    uid, tok = env["IG_USER_ID"], env["IG_ACCESS_TOKEN"]
    hdr = {"Content-Type": "application/json", "Authorization": "Bearer " + tok}
    kids = []
    for i in range(len(digest["items"]) + 1):
        st, j = http("POST", "%s/%s/media" % (IG_HOST, uid), hdr, json.dumps({"image_url": "%s/social/%s/%d.jpg" % (base, day, i), "is_carousel_item": True}).encode())
        if st != 200 or "id" not in j:
            record(db, day, "instagram", 0, "failed", "", "card %d: HTTP %s %s" % (i, st, json.dumps(j)[:160]))
            return {"ok": False, "error": "card %d HTTP %s" % (i, st)}
        kids.append(j["id"])
    st, j = http("POST", "%s/%s/media" % (IG_HOST, uid), hdr, json.dumps({"media_type": "CAROUSEL", "children": ",".join(kids), "caption": digest["caption"]}).encode())
    if st != 200 or "id" not in j:
        record(db, day, "instagram", 0, "failed", "", "carousel: HTTP %s %s" % (st, json.dumps(j)[:160]))
        return {"ok": False, "error": "carousel HTTP %s" % st}
    cid = j["id"]
    for _ in range(6):
        st, s = http("GET", "%s/%s?fields=status_code" % (IG_HOST, cid), hdr)
        if (s or {}).get("status_code") == "FINISHED":
            break
        sleep(10)
    else:
        record(db, day, "instagram", 0, "failed", "", "carousel not ready")
        return {"ok": False, "error": "carousel not ready"}
    st, j = http("POST", "%s/%s/media_publish" % (IG_HOST, uid), hdr, json.dumps({"creation_id": cid}).encode())
    if st != 200 or "id" not in j:
        record(db, day, "instagram", 0, "failed", "", "publish: HTTP %s %s" % (st, json.dumps(j)[:160]))
        return {"ok": False, "error": "publish HTTP %s" % st}
    record(db, day, "instagram", 0, "posted", j["id"])
    return {"ok": True, "posted": 1}


# ------------------------------------------------------------------ run
def needs(platform, env):
    return {"x": ["X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_SECRET"], "instagram": ["IG_USER_ID", "IG_ACCESS_TOKEN"]}[platform]


def preview(d, day=None, c=None):
    c = c or cfg(d)
    day = day or time.strftime("%Y-%m-%d", now_dt())
    since = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - 3600 * int(c["lookback_hours"])))
    db = A.open_db(d)
    try:
        digest = compose(d, db, day, since, c)
    finally:
        db.close()
    digest["base_url"] = (c.get("base_url") or "").rstrip("/")
    out = os.path.join(d, "public", "social")
    os.makedirs(out, exist_ok=True)
    if digest["items"]:
        render_cards(digest, os.path.join(out, day))
    p = os.path.join(out, day + ".json")
    if not os.path.exists(p):                              # the day's digest is written once; a later call reads it back
        inv.write_file(p, json.dumps(digest, indent=1, ensure_ascii=False))
    return json.load(open(p, encoding="utf-8"))


def run(d, env=None, http=http_json, now=None, sleep=time.sleep, reach=reachable):
    env = os.environ if env is None else env
    c = cfg(d)
    if not c["enabled"]:
        return {"social": "off"}
    if A.halted(d):
        return {"social": "paused: the public history is halted"}
    t = now or now_dt()
    day = time.strftime("%Y-%m-%d", t)
    if t.tm_hour < int(c["post_hour_utc"]):
        return {"social": "waiting for %02d:00 UTC" % int(c["post_hour_utc"])}
    db = open_ledger(d)
    try:
        if db.execute("SELECT 1 FROM social_posts WHERE day=? AND status='skipped'", (day,)).fetchone():
            return {"social": "nothing to post today"}
        digest = preview(d, day, c)
        if not digest["items"] and not digest["corrections"]:
            record(db, day, "all", 0, "skipped", "", "no verified discoveries in the last %s hours" % c["lookback_hours"])
            return {"social": "nothing to post today"}
        res = {"day": day, "items": len(digest["items"])}
        if c["dry_run"]:
            return dict(res, social="dry run: composed and not posted", x_posts=digest["x_posts"], x_estimated_cost_usd=digest["x_estimated_cost_usd"])
        for plat in c["platforms"]:
            missing = [k for k in needs(plat, env) if not env.get(k)]
            if missing:
                res[plat] = "not set up: no value in %s" % ", ".join(missing)
                continue
            if plat == "x":
                res[plat] = post_x(db, digest, env, http)
            elif plat == "instagram" and digest["items"]:
                res[plat] = post_instagram(db, digest, env, http, sleep, reach)
        return res
    finally:
        db.close()


def prepare(d, now=None):
    """Runs before the site is rebuilt so the card images exist to be copied into it. Posts nothing and calls nothing."""
    c = cfg(d)
    t = now or now_dt()
    if not c["enabled"] or t.tm_hour < int(c["post_hour_utc"]) or A.halted(d):
        return {"social": "not due"}
    day = time.strftime("%Y-%m-%d", t)
    g = preview(d, day, c)
    return {"day": day, "items": len(g["items"]), "corrections": len(g["corrections"])}


def status(d):
    db = open_ledger(d)
    try:
        rows = [dict(r) for r in db.execute("SELECT day, platform, seq, status, at, error FROM social_posts ORDER BY id DESC LIMIT 30")]
    finally:
        db.close()
    return {"settings": cfg(d), "recent": rows}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = ap.add_subparsers(dest="cmd", required=True)
    for n in ("preview", "run", "status"):
        s.add_parser(n).add_argument("dir")
    a = ap.parse_args(argv)
    if a.cmd == "preview":
        print(json.dumps(preview(a.dir), indent=1, ensure_ascii=False))
    elif a.cmd == "run":
        print(json.dumps(run(a.dir), indent=1))
    else:
        print(json.dumps(status(a.dir), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
