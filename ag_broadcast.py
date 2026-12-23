"""Agent `broadcast`: what Serenata de Amor's "Rosie" did on Twitter, done for CivicLens on X. Off until the operator switches it on.

Each new published line of the kinds listed is posted once, worded from a fixed template: the start of the published line, cut at a word, then
"Not a statement about cause." and the link to the public record. The same banned-word check as every published line applies.
Keys: the operator's X app keys (OAuth 1.0a user context), held only in environment variables whose NAMES are set here; nothing is written to files.
Lines published before broadcasting was switched on are never posted (no flood of old items). At most max_per_hour posts per hour; a rate-limit answer stops the round.
While switched off, the next posts are written to public/agents/broadcast_preview.json so the operator can see exactly what would go out.
Config: "agents": {"broadcast": {"enabled": false, "start_at": "2027-01-16T00:00:00Z", "public_url": "https://...", "max_per_hour": 20,
          "kinds": ["form_check", "witness_photos_differ", "photo_differs_from_inec_form", "collation_bound", "reported_figure_differs", "claim_check", "finding_withdrawn", "sample_rate", "documents_differ", "investigation_update", "structured_difference"],
          "endpoint": "https://api.x.com/2/tweets", "key_env": {"api_key": "X_API_KEY", "api_secret": "X_API_SECRET", "token": "X_ACCESS_TOKEN", "token_secret": "X_ACCESS_SECRET"}}}
Cost: X bills posting per request under its pay-per-use plan; check the current price on X's developer pages before switching on.
"""
import base64
import hashlib
import hmac
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

import agents as A
import investigator as inv

XSCHEMA = """
CREATE TABLE IF NOT EXISTS agent_broadcast(key TEXT PRIMARY KEY, at TEXT, status TEXT, text TEXT, response TEXT);
CREATE TRIGGER IF NOT EXISTS agent_broadcast_no_update BEFORE UPDATE ON agent_broadcast BEGIN SELECT RAISE(ABORT,'broadcast log is write-once'); END;
"""
KINDS = ["form_check", "witness_photos_differ", "photo_differs_from_inec_form", "collation_bound", "reported_figure_differs", "claim_check", "finding_withdrawn", "sample_rate"]
KEYS = {"api_key": "X_API_KEY", "api_secret": "X_API_SECRET", "token": "X_ACCESS_TOKEN", "token_secret": "X_ACCESS_SECRET"}
URL_WEIGHT = 23  # X counts every link as 23 characters


def _pct(s):
    return urllib.parse.quote(str(s), safe="~-._")


def oauth1_header(method, url, k, nonce=None, ts=None):
    p = {"oauth_consumer_key": k["api_key"], "oauth_nonce": nonce or secrets.token_hex(16), "oauth_signature_method": "HMAC-SHA1",
         "oauth_timestamp": str(ts or int(time.time())), "oauth_token": k["token"], "oauth_version": "1.0"}
    base = "&".join([method.upper(), _pct(url), _pct("&".join("%s=%s" % (_pct(a), _pct(b)) for a, b in sorted(p.items())))])
    sig = base64.b64encode(hmac.new(("%s&%s" % (_pct(k["api_secret"]), _pct(k["token_secret"]))).encode(), base.encode(), hashlib.sha1).digest()).decode()
    p["oauth_signature"] = sig
    return "OAuth " + ", ".join('%s="%s"' % (_pct(a), _pct(b)) for a, b in sorted(p.items()))


def compose(text, link=""):
    tail = " Not a statement about cause." + ((" " + link) if link else "")
    room = 280 - len(" Not a statement about cause.") - ((1 + URL_WEIGHT) if link else 0)
    body = text.split("; not a statement about cause")[0].split(". Not a statement about cause")[0].strip().rstrip(".;")
    if len(body) > room:
        body = body[: room - 3].rsplit(" ", 1)[0].rstrip(",;:") + "..."
    else:
        body += "."
    return A.guard(body + tail)


def post(endpoint, keys, text):
    req = urllib.request.Request(endpoint, data=json.dumps({"text": text}).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": oauth1_header("POST", endpoint, keys)})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read(4000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read(4000).decode("utf-8", "replace")


def broadcast(d, db, env):
    db.executescript(XSCHEMA)
    c = A.acfg(d, "broadcast")
    kinds = c.get("kinds") or KINDS
    link = c.get("public_url") or ""
    rows = db.execute("SELECT key, at, kind, text FROM agent_published WHERE kind IN (%s) AND key NOT IN (SELECT key FROM agent_broadcast) ORDER BY at, key"
                      % ",".join("?" * len(kinds)), kinds).fetchall()
    if not c.get("enabled"):
        A.write_public(d, "broadcast_preview.json", {"enabled": False, "would_post": [{"key": r[0], "text": compose(r[3], link)} for r in rows[:20]]})
        return {"enabled": False, "waiting": len(rows)}
    start = c.get("start_at")
    if not start:
        raise ValueError("agents.broadcast.start_at must be set when broadcasting is switched on (lines published before it are never posted)")
    names = dict(KEYS, **(c.get("key_env") or {}))
    keys = {k: env.get(v) for k, v in names.items()}
    missing = [names[k] for k, v in keys.items() if not v]
    if missing:
        raise ValueError("missing environment variables: " + ", ".join(missing))
    hour_ago = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3600))
    sent_last_hour = db.execute("SELECT COUNT(*) FROM agent_broadcast WHERE status='posted' AND at>?", (hour_ago,)).fetchone()[0]
    budget = int(c.get("max_per_hour", 20)) - sent_last_hour
    n = {"posted": 0, "skipped_old": 0, "failed": 0, "rate_limited": False}
    for key, at, kind, text in rows:
        if at < start:
            db.execute("INSERT INTO agent_broadcast VALUES(?,?,?,?,?)", (key, inv.now(), "skipped: published before broadcasting was switched on", None, None))
            n["skipped_old"] += 1; continue
        if budget <= 0:
            break
        msg = compose(text, link)
        code, resp = post(c.get("endpoint") or "https://api.x.com/2/tweets", keys, msg)
        if code == 429:
            n["rate_limited"] = True; break
        ok = code in (200, 201)
        db.execute("INSERT INTO agent_broadcast VALUES(?,?,?,?,?)", (key, inv.now(), "posted" if ok else "failed: HTTP %d" % code, msg, resp[:2000]))
        db.commit()
        n["posted" if ok else "failed"] += 1
        budget -= ok
    return n
