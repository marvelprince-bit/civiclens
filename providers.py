"""Provider gateway: read a form image with whichever configured AI service works, and fall over to another when one fails.

Configure "reader": {"providers": [...]} in sources.json. Each provider has: name, kind ("anthropic" or "openai"; "openai" means the common chat-completions
format, which OpenAI, Gemini's compatibility endpoint, DeepSeek, Ollama, vLLM and LM Studio all speak), model, url, key_env (the NAME of the environment
variable that holds the key; the key itself is never written anywhere), accept_images (must be true for any provider that is not on this machine: it is your
statement that INEC's published forms may be sent to that service), vision (default true; set false for text-only models, which are then never sent images),
token_cap (stop using it after this many tokens in one run), token_param (default "max_tokens").
Strategy "failover" (default) tries providers in order. "independent_passes" starts pass 0 on the first provider, pass 1 on the second and so on, so the two
readings of a form come from different services: agreement is then stronger evidence than the same service agreeing with itself.
A reply that does not parse counts as a failure of that provider for that call and the next provider is tried. After "fail_threshold" failures in a row a provider
rests for "cooldown_seconds". Every call is logged (provider, ok, tokens, time, error class) in the private ledger so the coverage page can show provider health.
Answers are cached by image fingerprint and pass in the private ledger, so a form is never paid for twice.
"""
import base64
import hashlib
import json
import os
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request

import investigator as inv
import review_archive as AR

SCHEMA = """
CREATE TABLE IF NOT EXISTS provider_calls(id INTEGER PRIMARY KEY AUTOINCREMENT, provider TEXT, model TEXT, at TEXT, ok INTEGER, error TEXT, tokens_in INTEGER, tokens_out INTEGER, ms INTEGER);
CREATE TABLE IF NOT EXISTS provider_cache(key TEXT PRIMARY KEY, provider TEXT, model TEXT, at TEXT, text TEXT, tokens_in INTEGER, tokens_out INTEGER);
"""
LOCAL = ("127.0.0.1", "localhost", "::1")


class NoProviderRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward credentials or evidence bytes to a redirected endpoint.
        return None


def provider_open(req, timeout=120):
    return urllib.request.build_opener(NoProviderRedirect()).open(req, timeout=timeout)


class Provider:
    def __init__(self, c, env=None):
        env = os.environ if env is None else env
        self.name = str(c.get("name") or c.get("kind") or "provider")[:40]
        self.kind = c.get("kind", "openai")
        if self.kind not in ("anthropic", "openai"):
            raise SystemExit("provider %s: kind must be anthropic or openai" % self.name)
        self.model = c.get("model") or ""
        self.url = c.get("url") or ""
        p = urllib.parse.urlparse(self.url)
        self.local = p.hostname in LOCAL
        if not (self.url.startswith("https://") or self.local):
            raise SystemExit("provider %s: url must be https (or on this machine)" % self.name)
        self.key_env = c.get("key_env") or ""
        if self.key_env and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", self.key_env):
            raise SystemExit("provider %s: key_env must be the NAME of an environment variable (like OPENAI_API_KEY), never the key itself" % self.name)
        self.key = env.get(self.key_env, "") if self.key_env else ""
        self.accept_images = bool(c.get("accept_images")) or self.local
        self.accept_text = bool(c.get("accept_text")) or self.local
        self.vision = c.get("vision", True) is not False
        self.token_cap = int(c.get("token_cap") or 0)
        self.token_param = c.get("token_param") or "max_tokens"
        self.paid = bool(c.get("paid"))
        self.extra = {k: v for k, v in (c.get("extra") or {}).items() if k in ("reasoning_effort", "temperature", "service_tier")}      # sent as given, for services that need them
        self.image_detail = c.get("image_detail") or ("high" if "api.openai.com" in self.url else "")
        self.price_in, self.price_out = float(c.get("price_in") or 0), float(c.get("price_out") or 0)      # US dollars per million tokens, for the cost report
        self.data_dir, self.no_cap_days = None, None                                                        # set by ai_reader: where use is counted, and the days without a cap
        self.used = 0
        self.fails = 0
        self.rest_until = 0.0

    def usable(self, now):
        if not self.vision:
            return "no vision"
        if not self.accept_images:
            return "images not accepted for this provider in sources.json"
        if not self.key and not self.local:
            return "no key in environment variable %s" % (self.key_env or "(none named)")
        if self.token_cap and self.used >= self.token_cap:
            return "token cap reached"
        if now < self.rest_until:
            return "resting after repeated failures"
        return ""

    def call(self, image, mime, prompt, max_tokens=6000, system=None):
        b64 = base64.b64encode(image).decode() if image else ""
        if self.kind == "anthropic" and not image:
            body = {"model": self.model, "max_tokens": max_tokens, "messages": [{"role": "user", "content": prompt}]}
            if system:
                body["system"] = system
            hdr = {"content-type": "application/json", "x-api-key": self.key, "anthropic-version": "2023-06-01"}
        elif self.kind == "openai" and not image:
            body = {"model": self.model, self.token_param: max_tokens, "messages": ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]}
            hdr = {"content-type": "application/json"}
            if self.key:
                hdr["authorization"] = "Bearer " + self.key
        elif self.kind == "anthropic":
            body = {"model": self.model, "max_tokens": max_tokens, "messages": [{"role": "user", "content": [{"type": "image", "source": {"type": "base64", "media_type": mime, "data": b64}}, {"type": "text", "text": prompt}]}]}
            hdr = {"content-type": "application/json", "x-api-key": self.key, "anthropic-version": "2023-06-01"}
        else:
            body = {"model": self.model, self.token_param: max_tokens, "messages": [{"role": "user", "content": [{"type": "text", "text": prompt}, {"type": "image_url", "image_url": dict({"url": "data:%s;base64,%s" % (mime, b64)}, **({"detail": self.image_detail} if self.image_detail else {}))}]}]}   # OpenAI is told to read at full detail; handwriting needs it
            hdr = {"content-type": "application/json"}
            if self.key:
                hdr["authorization"] = "Bearer " + self.key
        if self.kind == "openai":
            body.update(self.extra)
        hdr["user-agent"] = "CivicLens/1.0 (+https://github.com/marvelprince-bit/civiclens)"      # some providers' firewalls refuse the default Python agent (Groq answers 403 code 1010)
        last = "failed"
        for attempt in range(3):
            req = urllib.request.Request(self.url, data=json.dumps(body).encode(), method="POST", headers=hdr)
            try:
                with provider_open(req, timeout=120) as r:
                    payload = r.read(8_000_001)
                    if len(payload) > 8_000_000: raise ValueError("provider response too large")
                    j = json.loads(payload)
                if self.kind == "anthropic":
                    text = "".join(c.get("text", "") for c in j.get("content", []) if c.get("type") == "text")
                    u = j.get("usage") or {}
                    return text, int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0)
                text = ((j.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                u = j.get("usage") or {}
                return text, int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)
            except urllib.error.HTTPError as e:
                try:
                    why = e.read(400).decode("utf-8", "replace")
                except Exception:
                    why = ""
                if self.key:
                    why = why.replace(self.key, "***")
                last = "HTTP %d from %s (%s)%s" % (e.code, self.name, self.model, (": " + " ".join(why.split())[:200]) if why else "")
                if e.code not in (429, 500, 502, 503, 504, 529):
                    break
                if e.code == 429 and not os.environ.get("CIVICLENS_FAST"):
                    time.sleep(min(15 * (attempt + 1), 45))        # a rate limit needs a real wait, not a retry in a second
                    continue
            except Exception as e:
                last = "%s from %s (%s)" % (type(e).__name__, self.name, self.model)
            time.sleep(0 if os.environ.get("CIVICLENS_FAST") else min(2 ** attempt, 8))
        raise RuntimeError(last)


def log_call(d, p, ok, err, ti, to, ms):
    """One row in the private ledger for a call made outside the Gateway (the text investigator), so health and spend are visible."""
    db = inv.open_db(d)
    try:
        db.executescript(SCHEMA)
        db.execute("INSERT INTO provider_calls(provider,model,at,ok,error,tokens_in,tokens_out,ms) VALUES(?,?,?,?,?,?,?,?)", (p.name, p.model, inv.now(), 1 if ok else 0, err, ti, to, ms))
        db.commit()
    finally:
        db.close()


class Gateway:
    name = "gateway"

    def __init__(self, d, rc, prompt_fn, check_fn, env=None):
        self.d = d
        provs = rc.get("providers") or []
        if not provs:
            raise SystemExit('reader.providers is empty')
        self.providers = [Provider(c, env) for c in provs]
        names = [p.name for p in self.providers]
        if len(set(names)) != len(names):
            raise SystemExit("provider names must be unique")
        self.strategy = rc.get("strategy", "failover")
        if self.strategy not in ("failover", "independent_passes"):
            raise SystemExit('reader.strategy must be "failover" or "independent_passes"')
        if self.strategy == "independent_passes" and len(self.providers) < 2:
            raise SystemExit("independent_passes needs at least two providers")
        self.threshold = int(rc.get("fail_threshold", 3))
        self.cooldown = float(rc.get("cooldown_seconds", 300))
        self.prompt_fn, self.check_fn = prompt_fn, check_fn
        self.model = ""
        self.last = ""
        self.db = None

    def _db(self):
        if self.db is None:
            self.db = inv.open_db(self.d)
            self.db.executescript(SCHEMA)
        return self.db

    def _log(self, p, ok, err, ti, to, ms):
        db = self._db()
        db.execute("INSERT INTO provider_calls(provider,model,at,ok,error,tokens_in,tokens_out,ms) VALUES(?,?,?,?,?,?,?,?)", (p.name, p.model, inv.now(), 1 if ok else 0, err, ti, to, ms))
        db.commit()

    def order(self, pass_no):
        ps = list(self.providers)
        if self.strategy == "independent_passes" and ps:
            k = pass_no % len(ps)
            ps = ps[k:] + ps[:k]
        return ps

    def complete(self, prompt, system=None, avoid=(), max_tokens=3000):
        """Text only. Used for proposing checks. Needs accept_text on any provider that is not on this machine. Returns (text, provider_name)."""
        why = []
        for p in self.providers:
            if p.name in avoid:
                continue
            if not p.accept_text:
                why.append("%s: accept_text not set" % p.name)
                continue
            if not p.key and not p.local:
                why.append("%s: no key" % p.name)
                continue
            if p.token_cap and p.used >= p.token_cap:
                why.append("%s: token cap reached" % p.name)
                continue
            if time.time() < p.rest_until:
                why.append("%s: resting" % p.name)
                continue
            t0 = time.time()
            try:
                limit = min(max_tokens, p.token_cap-p.used) if p.token_cap else max_tokens
                text, ti, to = p.call(None, None, prompt, limit, system)
                p.used += ti + to
            except Exception as e:
                p.fails += 1
                if p.fails >= self.threshold:
                    p.rest_until, p.fails = time.time() + self.cooldown, 0
                self._log(p, False, str(e) if isinstance(e, RuntimeError) else type(e).__name__, 0, 0, int((time.time() - t0) * 1000))
                why.append("%s: %s" % (p.name, e))
                continue
            p.fails = 0
            self._log(p, True, "", ti, to, int((time.time() - t0) * 1000))
            AR.record(self.d,"text_response","before_downstream_filtering",text,provider=p.name,context={"model":p.model,"prompt_sha256":AR.digest(prompt),"system_sha256":AR.digest(system)})
            return text, p.name
        raise RuntimeError("no provider could answer (" + "; ".join(why)[:300] + ")")

    def _key(self, image, prompt):
        return hashlib.sha256(hashlib.sha256(image).digest() + ("|%s" % hashlib.sha256(prompt.encode()).hexdigest()).encode()).hexdigest()

    def earlier_providers(self, image, pass_no):
        """Providers that already read this image on an earlier pass (from the private cache)."""
        db = self._db()
        used = set()
        for k in range(pass_no):
            r = db.execute("SELECT provider FROM provider_cache WHERE key=?", (self._key(image, self.prompt_fn(k) + "|%d" % k),)).fetchone()
            if r:
                used.add(r["provider"])
        return used

    def read(self, image, mime, pass_no):
        prompt = self.prompt_fn(pass_no)
        key = self._key(image, prompt + "|%d" % pass_no)
        db = self._db()
        strict = self.strategy == "independent_passes"
        barred = self.earlier_providers(image, pass_no) if strict else set()
        hit = db.execute("SELECT * FROM provider_cache WHERE key=?", (key,)).fetchone()
        if hit and hit["provider"] not in barred:
            try:
                self.check_fn(hit["text"])
                self.name, self.model, self.last = "cache", hit["provider"] + "/" + hit["model"], hit["provider"]
                return hit["text"], 0, 0
            except Exception:
                pass
        why = []
        for p in self.order(pass_no):
            if p.name in barred:
                why.append("%s: already read this form on an earlier pass" % p.name)
                continue
            now = time.time()
            r = p.usable(now)
            if r:
                why.append("%s: %s" % (p.name, r))
                continue
            t0 = time.time()
            try:
                text, ti, to = p.call(image, mime, prompt)
                p.used += ti + to
                aid=AR.record(self.d,"vision_response","before_validation",text,provider=p.name,context={"model":p.model,"image_sha256":hashlib.sha256(image).hexdigest(),"pass":pass_no})
                try:
                    self.check_fn(text)
                except Exception as exc:
                    AR.record(self.d,"decision","rejected_vision_reply",{"error_class":type(exc).__name__},target=aid)
                    raise
            except AR.ArchiveError: raise
            except Exception as e:
                err = type(e).__name__ if not isinstance(e, RuntimeError) else str(e)
                if isinstance(e, (ValueError, KeyError, json.JSONDecodeError)):
                    err = "unreliable reply"
                p.fails += 1
                if p.fails >= self.threshold:
                    p.rest_until, p.fails = time.time() + self.cooldown, 0
                self._log(p, False, err, 0, 0, int((time.time() - t0) * 1000))
                why.append("%s: %s" % (p.name, err))
                continue
            p.fails = 0
            self._log(p, True, "", ti, to, int((time.time() - t0) * 1000))
            db.execute("INSERT OR REPLACE INTO provider_cache VALUES(?,?,?,?,?,?,?)", (key, p.name, p.model, inv.now(), text, ti, to))
            db.commit()
            self.name, self.model, self.last = p.name, p.model, p.name
            return text, ti, to
        raise RuntimeError(("no independent provider could read this form (" if strict else "no provider could read this form (") + "; ".join(why)[:300] + ")")


def health(d):
    """Per provider: calls, failures, last success. Numbers only."""
    import os as _os
    if not _os.path.exists(_os.path.join(d, "ledger.sqlite")):
        return []
    db = inv.open_db(d)
    try:
        db.executescript(SCHEMA)
        out = []
        for r in db.execute("SELECT provider, model, COUNT(*) n, SUM(1-ok) failed, SUM(tokens_in+tokens_out) tokens, MAX(CASE WHEN ok=1 THEN at END) last_ok FROM provider_calls GROUP BY provider, model ORDER BY provider").fetchall():
            out.append({"provider": r["provider"], "model": r["model"], "calls": r["n"], "failed": r["failed"] or 0, "tokens": r["tokens"] or 0, "last_ok": r["last_ok"] or ""})
        return out
    finally:
        db.close()
