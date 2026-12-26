import urllib.error, base64, csv, hashlib, hmac, http.server, io, json, os, re, shutil, tempfile, threading, unittest, urllib.parse, urllib.request
from PIL import Image, ImageDraw
import agents as A
import ai_reader as AIR
import ag_broadcast as BC
import ag_bulletin as BU
import ag_claims as CL
import ag_collation as COL
import ag_coverage as COV
import ag_crosscheck as XC
import ag_news as NW
import autoread as AR
import capture as CP
import investigator as inv
import merkle as M
import pulist
import results
import triage

IMG = {}       # model -> fn(keys, sha) -> cells           (image reads)
TXT = {}       # model -> fn(prompt) -> text                (text-only calls)
FORM = {}      # model -> fn(image sha) -> form-details answer
VIS = {}       # model -> fn(image sha) -> visual-condition answer
POSTS = []     # (auth header, body) received on the fake X endpoint
XKEYS = {"api_key": "ck", "api_secret": "cs", "token": "tk", "token_secret": "ts"}
PARTIES = ["APC", "LP", "PDP"]


def _verify_oauth(header, url):
    p = dict(re.findall(r'(\w+)="([^"]*)"', header))
    sig = urllib.parse.unquote(p.pop("oauth_signature"))
    q = {k: urllib.parse.unquote(v) for k, v in p.items()}
    exp = BC.oauth1_header("POST", url, XKEYS, nonce=q["oauth_nonce"], ts=q["oauth_timestamp"])
    return urllib.parse.unquote(dict(re.findall(r'(\w+)="([^"]*)"', exp))["oauth_signature"]) == sig


class Fake(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        b = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/2/tweets":
            url = "http://%s:%d/2/tweets" % self.server.server_address
            ok = _verify_oauth(self.headers["Authorization"], url)
            POSTS.append((ok, b["text"]))
            out = json.dumps({"data": {"id": str(len(POSTS))}}).encode()
            self.send_response(201 if ok else 401)
        else:
            model = b["model"]
            parts = b["messages"][-1]["content"]
            if isinstance(parts, str):
                content = TXT[model](parts)
            else:
                txt = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
                imgs = [p["image_url"]["url"] for p in parts if isinstance(p, dict) and p.get("type") == "image_url"]
                if not imgs:
                    content = TXT[model](txt)
                else:
                    sha = hashlib.sha256(base64.b64decode(imgs[0].split(",", 1)[1])).hexdigest()
                    if "physical condition" in txt:
                        content = json.dumps(VIS.get(model, lambda s: {})(sha))
                        out = json.dumps({"choices": [{"message": {"content": content}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}).encode()
                        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)
                        return
                    if "parties_printed" in txt and "keys:" not in txt:
                        content = json.dumps(FORM.get(model, lambda s: {"pu_code": "", "parties_printed": [], "words": {}})(sha))
                        out = json.dumps({"choices": [{"message": {"content": content}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}).encode()
                        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)
                        return
                    m = re.search(r"these \d+ keys: (.*)$", txt.strip(), re.S) or re.search(r"exactly as written:\n(.*?)\n", txt, re.S)
                    keys = [k.strip() for k in m.group(1).split(", ")]
                    content = json.dumps(dict(FORM.get(model, lambda s: {})(sha) if "parties_printed" in txt else {}, cells=IMG[model](keys, sha)))
            out = json.dumps({"choices": [{"message": {"content": content}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}).encode()
            self.send_response(200)
        self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)


def png(n, jpeg=False, quality=90):
    im = Image.new("RGB", (1300, 900), "white"); d = ImageDraw.Draw(im)
    for k in range(6):
        x, y = (n * 211 + k * 397) % 1100, (n * 157 + k * 263) % 700
        d.rectangle([x, y, x + 180, y + 140], fill=(40 * k % 255, 90, 160))
    d.text((20, 20), "unit %d" % n, fill="black")
    b = io.BytesIO(); im.save(b, "JPEG" if jpeg else "PNG", quality=quality); return b.getvalue()


def form(apc=120, lp=80, pdp=40, reg=900, acc=300, rej=10, valid=None, used=None):
    valid = apc + lp + pdp if valid is None else valid
    used = valid + rej if used is None else used
    return {"APC": apc, "LP": lp, "PDP": pdp, "REGISTERED": reg, "ACCREDITED": acc, "BALLOTS ISSUED": "?", "UNUSED": "?", "SPOILED": "?",
            "REJECTED": rej, "TOTAL VALID VOTES": valid, "TOTAL USED": used}


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = "http://127.0.0.1:%d" % cls.srv.server_address[1]
        cls.url = cls.base + "/v1/chat/completions"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def p(self, name, model):
        return {"name": name, "kind": "openai", "model": model, "url": self.url, "accept_images": True}

    def setUp(self):
        IMG.clear(); TXT.clear(); POSTS.clear(); FORM.clear(); VIS.clear()
        os.environ["CIVICLENS_FAST"] = "1"
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d, True)
        self.env = {CP.KEY_ENV: "5a" * 32, M.ENV: "6b" * 32}
        self.figs = {}   # image sha -> form dict the fake readers return
        self.cfg = {"publisher": "t", "capture": {"elections": {"pres2027": "x"}},
                    "ai_reader": {"readers": [self.p("a", "model-a"), self.p("b", "model-b")], "arbiter": self.p("c", "model-c"),
                                  "rereaders": [self.p("d", "model-d"), self.p("e", "model-e")], "parties": PARTIES, "send_capture_photos_to_ai": True},
                    "agents": {}}
        self.save()
        for m in ("model-a", "model-b", "model-c", "model-d", "model-e"):
            IMG[m] = lambda keys, sha: {k: str(self.figs[sha].get(k.split("|")[0], "?")) for k in keys}
        n = 0

    def save(self):
        json.dump(self.cfg, open(os.path.join(self.d, "sources.json"), "w"))

    def gate(self, on=True):
        json.dump({"passed": on, "configured_models": sorted(AIR.configured_models(self.d) or [])}, open(os.path.join(self.d, "ai_gate.json"), "w"))

    def cap(self, pu, data, figures, code=None, el="pres2027"):
        sha = hashlib.sha256(data).hexdigest()
        self.figs[sha] = figures
        CP.stage_stream(self.d, io.BytesIO(data), len(data), sha, 10 ** 8)
        code = code or hashlib.sha256((pu + sha).encode()).hexdigest()[:30]
        r = CP.receive(self.d, {"receipt_code": code, "election": el, "pu_code": pu, "how_seen": "posted", "files": [{"sha256": sha, "role": "form"}]}, self.env)
        return r["body"]["submission"], sha

    def read(self):
        return AR.once(self.d, self.env)

    def db(self):
        db = A.open_db(self.d); self.addCleanup(db.close); return db

    def published(self, agent=None):
        db = A.open_db(self.d)
        try:
            q = "SELECT key, kind, text FROM agent_published" + (" WHERE agent=?" % () if agent else "")
            return [dict(r) for r in db.execute(q, (agent,) if agent else ())]
        finally:
            db.close()

    def run_agent(self, name):
        db = A.open_db(self.d)
        try:
            r = A._agent_fn(name)(self.d, db, self.env); db.commit(); return r
        finally:
            db.close()

    def changelog(self):
        CP.Sealer(self.d, threading.Lock(), self.env).once()
        return open(os.path.join(self.d, "public", "changelog.jsonl"), encoding="utf-8").read()


class Rules(Base):
    def test_guard_refuses_banned_words_and_publish_is_once_only_and_halts(self):
        for t in ("APC is the winner", "the result was declared", "LP is leading", "clear fraud", "rigged ward", "PDP ahead"):
            with self.assertRaises(ValueError):
                A.guard(t)
        A.guard("Polling unit 13/02/03/001: check fails; not a statement about cause.")
        db = self.db()
        self.assertTrue(A.publish(db, self.d, "t", "k1", "x", "A line; not a statement about cause."))
        self.assertFalse(A.publish(db, self.d, "t", "k1", "x", "A line; not a statement about cause."))
        json.dump({"reason": "test"}, open(os.path.join(self.d, A.HALT), "w"))
        self.assertFalse(A.publish(db, self.d, "t", "k2", "x", "Another line."))
        self.assertEqual(db.execute("SELECT COUNT(*) FROM agent_held WHERE key='k2'").fetchone()[0], 1)
        with self.assertRaises(Exception):
            db.execute("DELETE FROM agent_published")

    def test_integrity_agent_halts_everything_when_the_history_is_edited(self):
        db = self.db()
        A.publish(db, self.d, "t", "k1", "x", "First line."); db.commit()
        self.changelog()
        M.checkpoint(self.d, self.env)
        self.assertTrue(A.integrity(self.d, db, self.env)["ok"])
        p = os.path.join(self.d, "public", "changelog.jsonl")
        lines = open(p, encoding="utf-8").read().splitlines()
        j = json.loads(lines[0]); j["text"] = "Edited."; lines[0] = json.dumps(j)
        open(p, "w", encoding="utf-8").write("\n".join(lines) + "\n")
        r = A.integrity(self.d, db, self.env)
        self.assertFalse(r["ok"]); self.assertTrue(A.halted(self.d))
        self.assertFalse(A.publish(db, self.d, "t", "k9", "x", "Line while halted."))
        self.assertEqual(A.main(["resume", self.d]), 1)


    def _fork(self):
        import verify_chain as VC
        db = self.db()
        A.publish(db, self.d, "t", "k1", "x", "First line."); db.commit()
        self.changelog()
        M.checkpoint(self.d, self.env)
        p = os.path.join(self.d, "public", "changelog.jsonl")
        lines = open(p, encoding="utf-8").read().splitlines()
        head = json.loads(lines[-1])["hash"]
        stale = "ab" * 32
        e1 = {"n": None, "ts": "2026-12-20T21:32:28+00:00", "kind": "fetch_failed", "text": "late writer", "author": "system"}
        e1["prev"] = stale; e1["hash"] = VC.link(stale, e1)
        e2 = {"n": None, "ts": "2026-12-20T21:32:29+00:00", "kind": "fetch_failed", "text": "next", "author": "system"}
        e2["prev"] = e1["hash"]; e2["hash"] = VC.link(e1["hash"], e2)
        lines += [json.dumps(e1), json.dumps(e2)]
        open(p, "w", encoding="utf-8").write("\n".join(lines) + "\n")
        return db, p, len(lines) - 1, head

    def test_a_fork_can_be_acknowledged_openly_without_touching_the_history(self):
        db, p, line, head = self._fork()
        before = open(p, "rb").read()
        r = A.integrity(self.d, db, self.env)
        self.assertFalse(r["ok"]); self.assertTrue(A.halted(self.d))
        db.commit()
        with self.assertRaises(Exception):
            A.acknowledge(self.d, line - 1, "wrong line")
        A.acknowledge(self.d, line, "two writers appended at the same moment")
        self.changelog()
        after = open(p, "rb").read()
        self.assertTrue(after.startswith(before))                      # history only grew (the acknowledgement is an ordinary new entry)
        self.assertEqual(json.load(open(os.path.join(self.d, "public", "known_breaks.json")))["breaks"][0]["line"], line)
        self.assertIn(b"chain_break_acknowledged", after)
        self.assertTrue(A.integrity(self.d, db, self.env)["ok"])
        self.assertEqual(A.main(["resume", self.d]), 0); self.assertFalse(A.halted(self.d))

    def test_every_verifier_accepts_the_same_acknowledged_break(self):
        """Command line, browser code and the agent all read known_breaks.json and agree; an unacknowledged copy still fails."""
        import shutil, subprocess, verify_chain as VC
        db, p, line, head = self._fork()
        A.acknowledge(self.d, line, "two writers appended at the same moment")
        db.commit()
        pub = os.path.join(self.d, "public")
        kb = os.path.join(pub, "known_breaks.json")
        text = open(p, encoding="utf-8").read()
        ack = json.load(open(kb))["breaks"]
        self.assertTrue(VC.check(text, None, ack)["ok"])
        self.assertFalse(VC.check(text)["ok"])                                      # without the acknowledgement it is still a problem
        self.assertEqual(VC.main([p, kb]), 0)
        self.assertEqual(VC.main([p]), 1)
        self.assertEqual(inv.main(["verify", self.d]), 0)
        if shutil.which("node"):
            js = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "verify.js")
            tmp = os.path.join(self.d, "h.json")
            json.dump({"log": text, "ack": ack}, open(tmp, "w", encoding="utf-8"))
            run = lambda code: json.loads(subprocess.run(["node", "-e", "const V=require(%s);const j=JSON.parse(require('fs').readFileSync(%s,'utf8'));%s" % (json.dumps(js), json.dumps(tmp), code)], capture_output=True, text=True, timeout=60).stdout)
            with_ack = run("console.log(JSON.stringify(V.checkChain(j.log,null,j.ack)))")
            self.assertTrue(with_ack["ok"], with_ack["problems"])
            self.assertEqual(with_ack["acknowledged_lines"], [line])
            self.assertFalse(run("console.log(JSON.stringify(V.checkChain(j.log,null,[])))")["ok"])
            lines = text.splitlines(); e = json.loads(lines[line - 1]); e["text"] = "edited after it was acknowledged"; lines[line - 1] = json.dumps(e)
            json.dump({"log": "\n".join(lines) + "\n", "ack": ack}, open(tmp, "w", encoding="utf-8"))
            self.assertFalse(run("console.log(JSON.stringify(V.checkChain(j.log,null,j.ack)))")["ok"])   # an edited line is not covered

    def test_acknowledgement_covers_only_that_exact_line(self):
        db, p, line, head = self._fork()
        db.commit()
        A.acknowledge(self.d, line, "two writers")
        lines = open(p, encoding="utf-8").read().splitlines()
        j = json.loads(lines[line - 1]); j["text"] = "changed afterwards"; lines[line - 1] = json.dumps(j)
        open(p, "w", encoding="utf-8").write("\n".join(lines) + "\n")
        self.assertFalse(A.integrity(self.d, db, self.env)["ok"])      # edited after being acknowledged: refused again


class Reuse(Base):
    def test_same_file_for_two_units_is_kept_out_and_an_earlier_finding_is_withdrawn(self):
        self.gate()
        bad = form(apc=999)                         # party votes do not add up -> a published finding
        bad["TOTAL VALID VOTES"] = 240
        s1, sha = self.cap("13/02/03/001", png(1), bad)
        self.assertEqual(self.read()["published"], 1)
        data = png(1)
        r = CP.receive(self.d, {"receipt_code": "z" * 24, "election": "pres2027", "pu_code": "13/02/03/002", "how_seen": "posted", "files": [{"sha256": sha, "role": "form"}]}, self.env)
        self.read()
        db = self.db()
        self.assertEqual({x[0] for x in db.execute("SELECT submission_id FROM agent_quarantine")}, {s1, r["body"]["submission"]})
        kinds = [p["kind"] for p in self.published()]
        self.assertIn("finding_withdrawn", kinds)
        self.assertFalse([p for p in self.published() if p["kind"] == "form_check" and "13/02/03/002" in p["text"]])   # the second unit's identical photo published nothing
        self.assertEqual([x for x in A.readings(db)], [])

    def test_near_copy_kept_out_only_when_the_figures_also_agree(self):
        self.gate()
        a, sa = self.cap("13/02/03/001", png(7), form())
        self.read()
        b, sb = self.cap("13/02/03/002", png(7, jpeg=True, quality=60), form())     # re-saved copy, same figures
        c, sc = self.cap("13/02/03/003", png(7, jpeg=True, quality=40), form(apc=200, valid=320, used=330))  # looks alike, different figures
        self.read()
        self.run_agent("reuse")
        q = {x[0] for x in self.db().execute("SELECT submission_id FROM agent_quarantine")}
        self.assertIn(a, q); self.assertIn(b, q)
        st = {(r[0], r[1]): r[2] for r in self.db().execute("SELECT sid_a, sid_b, status FROM photo_near")}
        self.assertTrue(any(v.startswith("cleared") for k, v in st.items() if c in k), st)


class FormDetails(Base):
    def details(self, pu="", parties=("APC", "LP", "PDP"), words=None, b_words=None):
        FORM["model-a"] = lambda sha: {"pu_code": pu, "parties_printed": list(parties), "words": words or {}}
        FORM["model-b"] = lambda sha: {"pu_code": pu, "parties_printed": list(parties), "words": b_words if b_words is not None else (words or {})}

    def test_figures_against_words(self):
        self.gate()
        self.details(pu="13/2/3/1", words={"APC": "Two hundred and ten only", "LP": "eighty", "TOTAL VALID VOTES": "two hundred and forty"})
        self.cap("13/02/03/001", png(1), form())
        self.read()
        lines = [p["text"] for p in self.published("ai-reader")]
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("figure and words agree for APC", lines[0]); self.assertIn("the figure reads 120 and the words read 210", lines[0])
        rec = AR.show(self.d, 1)[0]
        st = {c["check"]: c["status"] for c in rec["checks"]}
        self.assertEqual(st["figure and words agree for LP"], "passes"); self.assertEqual(st[AR.IDENTITY], "passes")

    def test_unclear_digit_and_reader_disagreement_are_not_findings(self):
        self.gate()
        self.details(words={"APC": "one hundred and twenty"}, b_words={"APC": "one hundred and fifty"})
        self.cap("13/02/03/001", png(1), dict(form(), APC="1?0"))
        self.read()
        self.assertEqual(self.published("ai-reader"), [])
        self.details(words={"APC": "one hundred and twenty"})
        self.cap("13/02/03/002", png(2), dict(form(), APC="1?0"))
        self.read()
        st = {c["check"]: c["status"] for c in AR.show(self.d, 2)[0]["checks"]}
        self.assertEqual(st["figure and words agree for APC"], "undetermined")

    def test_wrong_unit_on_the_form_publishes_nothing_and_is_left_out(self):
        self.gate()
        self.details(pu="13/02/03/009")
        bad = form(); bad["TOTAL VALID VOTES"] = 1
        self.cap("13/02/03/001", png(1), bad)
        self.read()
        self.assertEqual(self.published(), [])
        self.assertEqual(A.readings(self.db()), [])

    def test_a_party_missing_from_the_configuration_never_makes_a_false_sum_finding(self):
        self.gate()
        self.details(parties=("APC", "LP", "PDP", "XYZ"))
        f = form(acc=400); f["TOTAL VALID VOTES"] = 300; f["TOTAL USED"] = 310         # XYZ's 60 votes are not in the configured list
        self.cap("13/02/03/001", png(1), f)
        self.read()
        self.assertEqual(self.published(), [])
        st = {c["check"]: c for c in AR.show(self.d, 1)[0]["checks"]}
        self.assertEqual(st["party votes add up to total valid votes"]["status"], "undetermined"); self.assertIn("XYZ", st["party votes add up to total valid votes"]["why"])


class Directory(Base):
    def test_numbers_in_words(self):
        import numwords as N
        self.assertEqual(N.to_int("Three hundred and ten thousand, four hundred and sixty-eight only"), 310468)
        self.assertEqual(N.to_int("Nil"), 0); self.assertEqual(N.to_int("fourty five"), 45); self.assertEqual(N.to_int("8,794,726"), 8794726)
        for bad in ("two two", "twenty eleven", "thousand thousand", "five thousand six thousand", "banana", "", "sixty eight and a half"):
            self.assertIsNone(N.to_int(bad), bad)

    def test_contest_counts_and_pages(self):
        import contests, unitpage
        c = contests.counts()
        self.assertEqual((c["presidential"], c["governorship"], c["senate"], c["house"], c["total_without_state_assembly"]), (1, 28, 109, 360, 498))
        p = os.path.join(self.d, "c.csv")
        open(p, "w").write("office,state,code,name\nstate_assembly,Benue,SC1,Gboko East\nsenate,Benue,BN-N,Benue North\nhouse,Nowhere,X,Y\n")
        r = contests.load(self.d, p)
        self.assertEqual((r["loaded"], r["refused"]), (2, 1)); self.assertIn("senate Benue: 1 loaded, 3 expected", r["count_differences"])
        self.assertIn("498 contests", unitpage.contests_page(self.d))
        self.gate()
        s1, sha = self.cap("13/02/03/001", png(1), form(apc=120))
        self.read()
        db = self.db(); db.executescript(results.RSCHEMA + pulist.SCHEMA)
        db.execute("INSERT INTO pu_snapshots VALUES('s1','pres2027','list','t','t','',NULL,1)")
        db.execute("INSERT INTO pu_list VALUES('s1','13/02/03/001','Benue','Gboko','Ward <A>','unit',900)"); db.commit()
        h = unitpage.unit_page(self.d, "13/02/03/001")
        self.assertIn("Ward &lt;A&gt;", h); self.assertIn("Witness photos held: 1", h); self.assertIn("<td>120</td>", h)
        self.assertIn("not look like", unitpage.unit_page(self.d, "<script>"))
        self.gate(False)
        self.assertNotIn("<td>120</td>", unitpage.unit_page(self.d, "13/02/03/001"))


class Cross(Base):
    def test_witness_photos_that_differ_are_published_only_after_the_gate_and_only_when_proven(self):
        s1, _ = self.cap("13/02/03/001", png(1), form(apc=120))
        s2, _ = self.cap("13/02/03/001", png(2), form(apc=210, valid=330, used=340))
        s3, _ = self.cap("13/02/03/004", png(3), form(apc=120))
        s4, _ = self.cap("13/02/03/004", png(4), dict(form(apc=120), APC="1?0"))   # 1?0 could be 120: not proven
        self.read()
        r = self.run_agent("crosscheck")
        self.assertEqual(r["published"], 0); self.assertEqual(r["held_until_gate"], 1)
        self.gate()
        r = self.run_agent("crosscheck")
        self.assertEqual(r["published"], 1)
        t = [p for p in self.published("crosscheck")][0]["text"]
        self.assertIn("APC 120 against 210", t); self.assertIn("13/02/03/001", t); self.assertIn("not a statement about cause", t)
        self.assertEqual(self.run_agent("crosscheck")["published"], 0)      # never twice

    def test_witness_photo_against_inec_form(self):
        self.gate()
        s1, _ = self.cap("13/02/03/001", png(1), form(apc=120))
        self.read()
        db = self.db(); db.executescript(results.RSCHEMA)
        db.execute("INSERT INTO pu_results(election,pu_code,version,seen_at,published_at,registered,accredited,valid,rejected,votes_cast,parties,form_url,form_sha256,source,checks,status) "
                   "VALUES('pres2027','13/02/03/001',1,'t','t',900,300,330,10,340,?, 'https://x/f.jpg','ab'*32,'inec','[]','ok')", (json.dumps({"APC": 210, "LP": 80, "PDP": 40}),))
        db.commit()
        self.run_agent("crosscheck")
        t = [p["text"] for p in self.published("crosscheck") if p["kind"] == "photo_differs_from_inec_form"]
        self.assertEqual(len(t), 1); self.assertIn("APC 120 against 210", t[0]); self.assertIn("TOTAL VALID VOTES 240 against 330", t[0])


class Collation(Base):
    def setup_area(self, apc_total, valid_total):
        db = self.db(); db.executescript(results.RSCHEMA + pulist.SCHEMA)
        db.execute("INSERT INTO pu_snapshots VALUES('s1','pres2027','list','2026-12-01','2026-12-01','',NULL,3)")
        for i, reg in ((1, 500), (2, 400), (3, 300)):
            db.execute("INSERT INTO pu_list VALUES('s1',?,?,?,?,?,?)", ("13/02/03/00%d" % i, "Benue", "Gboko", "Ward A", "unit", reg))
        db.execute("INSERT INTO agg_totals VALUES('pres2027','ward','Benue','Gboko','Ward A',1,'t',1200,700,?,20,NULL,?,NULL,NULL)",
                   (valid_total, json.dumps({"APC": apc_total, "LP": 100, "PDP": 50})))
        db.commit()

    def test_totals_below_what_photographed_forms_add_up_to_or_above_what_the_area_can_hold(self):
        self.gate()
        self.cap("13/02/03/001", png(1), form(apc=300, lp=50, pdp=20, reg=500, acc=400))
        self.cap("13/02/03/002", png(2), dict(form(apc=200, lp=40, pdp=10, reg=400, acc=300), APC="2?0"))
        self.read()
        self.setup_area(apc_total=450, valid_total=2000)
        r = self.run_agent("collation")
        texts = [p["text"] for p in self.published("collation")]
        self.assertEqual(r["contradictions"], 2, texts)
        apc = [t for t in texts if "votes for APC" in t][0]
        self.assertIn("lower than 500", apc)                     # 300 + 200 (smallest value of 2?0)
        valid = [t for t in texts if ", valid:" in t][0]
        self.assertIn("higher than 920", valid)                  # upper bound: 370 + 250 + 300 registered for the unit without a photo
        b = json.load(open(os.path.join(self.d, "public", "agents", "collation_bounds.json")))
        row = [x for x in b["areas"] if x["metric"] == "valid"][0]
        self.assertEqual((row["lower_bound"], row["upper_bound"]), (620, 920))

    def test_consistent_totals_publish_nothing(self):
        self.gate()
        self.cap("13/02/03/001", png(1), form(apc=300, lp=50, pdp=20, reg=500, acc=400))
        self.read()
        self.setup_area(apc_total=450, valid_total=700)
        self.assertEqual(self.run_agent("collation")["contradictions"], 0)


class Challenges(Base):
    def test_challenge_corrects_withdraws_and_confirms(self):
        self.gate()
        f = form(); f["APC"] = 170                                   # misread: party votes then do not add up
        s1, sha = self.cap("13/02/03/001", png(1), f)
        self.read()
        self.assertEqual([p["kind"] for p in self.published("ai-reader")], ["form_check"])
        IMG["model-d"] = IMG["model-e"] = lambda keys, sha_: {k: "120" for k in keys}
        CL.receive_challenge(self.d, {"election": "pres2027", "pu_code": "13/02/03/001", "photo": sha[:16], "row": "APC", "note": "it says 120"})
        r = self.run_agent("challenges")
        self.assertEqual(r["corrected"], 1); self.assertEqual(r["withdrawn"], 1)
        kinds = [p["kind"] for p in self.published()]
        self.assertIn("challenge_outcome", kinds); self.assertIn("finding_withdrawn", kinds)
        self.assertEqual(A.readings(self.db())[0]["values"]["APC"], 120)
        CL.receive_challenge(self.d, {"election": "pres2027", "pu_code": "13/02/03/001", "photo": sha[:16], "row": "APC"})
        self.run_agent("challenges")
        self.assertEqual(self.db().execute("SELECT outcome FROM agent_challenge_results ORDER BY challenge_id DESC LIMIT 1").fetchone()[0], "already_reread")
        IMG["model-d"] = lambda keys, sha_: {k: "300" for k in keys}
        IMG["model-e"] = lambda keys, sha_: {k: "301" for k in keys}
        CL.receive_challenge(self.d, {"election": "pres2027", "pu_code": "13/02/03/001", "photo": sha[:16], "row": "REGISTERED"})
        self.run_agent("challenges")
        self.assertIsNone(A.readings(self.db())[0]["values"]["REGISTERED"])
        with self.assertRaises(ValueError):
            CL.receive_challenge(self.d, {"election": "pres2027", "pu_code": "13/02/03/001", "photo": sha[:16], "row": "DROP TABLE"})

    def test_rereaders_must_be_other_models(self):
        self.gate()
        self.cfg["ai_reader"]["rereaders"] = [self.p("a2", "model-a"), self.p("b2", "model-b")]; self.save()
        s1, sha = self.cap("13/02/03/001", png(1), form())
        self.read()
        CL.receive_challenge(self.d, {"election": "pres2027", "pu_code": "13/02/03/001", "photo": sha[:16], "row": "APC"})
        self.run_agent("challenges")
        self.assertEqual(self.db().execute("SELECT outcome FROM agent_challenge_results").fetchone()[0], "not_reread")


class Claims(Base):
    def claim(self, data, pu, figures=None):
        sha = hashlib.sha256(data).hexdigest()
        if figures:
            self.figs[sha] = figures
        CP.stage_stream(self.d, io.BytesIO(data), len(data), sha, 10 ** 8)
        return CL.receive_claim(self.d, {"election": "pres2027", "pu_code": pu, "sha256": sha, "url": "https://example.org/post/1"})

    def test_circulating_images_are_checked(self):
        self.cfg["agents"] = {"claims": {"send_to_ai": True}}; self.save()
        self.cap("13/02/03/001", png(1), form(apc=120))
        self.read()
        self.claim(png(1), "13/02/03/009")                                  # a witness photo of 001 passed off as 009
        self.claim(png(5), "13/02/03/001", form(apc=420, valid=540, used=550))  # a different sheet for 001
        self.claim(png(6), "13/02/03/001", form(apc=120))                   # consistent
        self.run_agent("claims")
        texts = [p["text"] for p in self.published("claims")]
        self.assertEqual(len(texts), 1)                                     # gate not passed: only the non-AI verdict goes out
        self.assertIn("different unit, 13/02/03/001", texts[0])
        self.assertNotIn("example.org", texts[0])
        verdicts = [r[0] for r in self.db().execute("SELECT verdict FROM agent_claim_results ORDER BY claim_id")]
        self.assertEqual(verdicts, ["picture_of_other_unit", "figures_differ", "figures_match"])

    def test_links_are_fetched_only_from_listed_hosts(self):
        CL.receive_claim(self.d, {"election": "pres2027", "pu_code": "13/02/03/001", "url": "https://not-listed.example/x.jpg"})
        self.run_agent("claims")
        r = self.db().execute("SELECT verdict, detail FROM agent_claim_results").fetchone()
        self.assertEqual(r[0], "not_fetched"); self.assertIn("not in the list", r[1])
        with self.assertRaises(ValueError):
            CL.receive_claim(self.d, {"election": "pres2027", "pu_code": "13/02/03/001", "url": "http://insecure.example/x"})


class News(Base):
    def test_two_models_cannot_turn_polling_units_or_reversed_scores_into_votes(self):
        self.page("https://paper-one.ng/a","<p>Benue: APC won 12 polling units while LP won 3.</p>")
        self.page("https://paper-two.ng/b","<p>Benue: APC and LP got 450 and 300 votes respectively.</p>")
        def replies(prompt):
            pairs = [("APC",12),("LP",3)] if "12 polling units" in prompt else [("LP",450),("APC",450),("LP",300)]
            return json.dumps({"figures":[{"office":"presidential","level":"state","state":"Benue",
                "party":party,"metric":"party_votes","value":v} for party,v in pairs]})
        TXT["model-a"] = TXT["model-b"] = replies
        db = self.db(); db.executescript(results.RSCHEMA)
        self.assertEqual(self.run_agent("news")["figures_kept"],2)
        self.assertEqual(set(map(tuple,db.execute("SELECT party,value FROM news_figures"))),{("APC",450),("LP",300)})
        db.execute("INSERT INTO news_figures SELECT url,sha256,host,at,office,election,level,state,'LP',metric,450 FROM news_figures WHERE party='APC'")
        db.commit()
        self.run_agent("news")
        with open(os.path.join(self.d,"public","agents","reported_figures.csv")) as f:
            self.assertEqual(len(list(csv.reader(f))),3)

    def page(self, url, html):
        data = html.encode(); sha = hashlib.sha256(data).hexdigest()
        od = os.path.join(self.d, "archive", "objects"); os.makedirs(od, exist_ok=True)
        open(os.path.join(od, sha + ".html"), "wb").write(data)
        db = triage.open_db(self.d)
        db.execute("INSERT INTO triage VALUES(?,?,?,?,?,?,?,?)", (url, sha, urllib.parse.urlparse(url).hostname, "t", 9, "keep", "[]", inv.now())); db.commit(); db.close()

    def test_only_agreed_printed_figures_count_and_two_outlets_are_needed(self):
        self.page("https://paper-one.ng/a", "<p>INEC declared in Benue: APC 310,648 votes, LP 1,000 votes.</p>")
        self.page("https://paper-two.ng/b", "<p>Benue result: APC 310648.</p>")
        self.page("https://paper-three.ng/c", "<p>Benue: LP 2,000.</p>")
        fig = lambda party, v: {"office": "presidential", "level": "state", "state": "Benue State", "party": party, "metric": "party_votes", "value": v}
        def a(prompt):
            out = []
            if "310" in prompt: out += [fig("APC", 310648), fig("PDP", 5)]          # PDP 5 is not printed: dropped
            if "LP 1,000" in prompt: out += [fig("LP", 1000)]
            if "LP 2,000" in prompt: out += [fig("LP", 2000)]
            return json.dumps({"figures": out})
        def b(prompt):
            j = json.loads(a(prompt)); j["figures"] = [x for x in j["figures"] if x["party"] != "LP" or "2,000" in prompt]   # model b misses LP 1,000
            return json.dumps(j)
        TXT["model-a"], TXT["model-b"] = a, b
        db = self.db(); db.executescript(results.RSCHEMA)
        db.execute("INSERT INTO agg_totals VALUES('pres2027','state','Benue','','',1,'t',NULL,NULL,NULL,NULL,NULL,?,NULL,NULL)", (json.dumps({"APC": 310468, "LP": 2000}),)); db.commit()
        r = self.run_agent("news")
        self.assertEqual(r["pages_read"], 3)
        kept = {(x[0], x[1]) for x in self.db().execute("SELECT party, value FROM news_figures")}
        self.assertEqual(kept, {("APC", 310648), ("LP", 2000)})
        texts = [p["text"] for p in self.published("news")]
        self.assertEqual(len(texts), 1)
        self.assertIn("310,648", texts[0]); self.assertIn("310,468", texts[0]); self.assertIn("+180", texts[0]); self.assertIn("paper-one.ng, paper-two.ng", texts[0])
        rows = list(csv.reader(open(os.path.join(self.d, "public", "agents", "reported_figures.csv"))))
        self.assertEqual(len(rows), 3)

    def test_printed_matching(self):
        self.assertTrue(NW.printed(310648, "APC got 310,648 votes"))
        self.assertTrue(NW.printed(310648, "APC: 310 648"))
        self.assertFalse(NW.printed(310648, "APC: 3,310,648"))
        self.assertFalse(NW.printed(1000, "turnout 1000.5"))


class Coverage(Base):
    def test_sample_is_reproducible_stratified_and_the_rate_has_a_range(self):
        db = self.db(); db.executescript(results.RSCHEMA + pulist.SCHEMA)
        db.execute("INSERT INTO pu_snapshots VALUES('s1','pres2027','list','t','t','',NULL,60)")
        units = {}
        for i in range(60):
            code = "%02d/01/01/%03d" % (1 if i < 40 else 2, i)
            st = "Benue" if i < 40 else "Kano"
            units[code] = (st, "L", "W", 100)
            db.execute("INSERT INTO pu_list VALUES('s1',?,?,?,?,?,?)", (code, st, "L", "W", "u", 100))
        db.commit()
        pick = COV.draw(units, 30, "seed-1")
        self.assertEqual(pick, COV.draw(units, 30, "seed-1"))
        self.assertEqual(sum(1 for _, s in pick if s == "Benue"), 20)
        self.assertNotEqual(pick, COV.draw(units, 30, "seed-2"))
        self.cfg["agents"] = {"coverage": {"sample_size": 6, "min_sample_reads": 2, "min_response": 0.3, "seed": "fixed"}}; self.save()
        self.gate()
        self.run_agent("coverage")
        sample = [r[0] for r in self.db().execute("SELECT pu_code FROM coverage_sample")]
        self.assertEqual(len(sample), 6)
        bad = form(); bad["TOTAL VALID VOTES"] = 1
        self.cap(sample[0], png(1), bad); self.cap(sample[1], png(2), form())
        self.read()
        self.run_agent("coverage")
        cov = json.load(open(os.path.join(self.d, "public", "agents", "coverage_pres2027.json")))
        self.assertEqual(cov["sample"]["machine_read"], 2); self.assertEqual(cov["sample"]["with_a_failed_check"], 1)
        lo, hi = cov["sample"]["rate_95_range"]
        self.assertLess(lo, 0.5); self.assertGreater(hi, 0.5)
        needed = list(csv.reader(open(os.path.join(self.d, "public", "agents", "needed_pres2027.csv"))))
        self.assertEqual(len(needed), 1 + 4)
        kinds = [p["kind"] for p in self.published("coverage")]
        self.assertEqual(sorted(kinds), ["sample_drawn", "sample_rate"])
        self.assertEqual([round(x, 4) for x in COV.wilson(1, 2)], [0.0945, 0.9055])


class Writing(Base):
    def put(self, day, rows):
        db = self.db()
        for i, (kind, text) in enumerate(rows):
            db.execute("INSERT INTO agent_published VALUES(?,?,?,?,?,NULL)", ("k%s%d" % (day, i), "t", day + "T10:00:0%dZ" % i, kind, text))
        db.commit()

    def test_bulletin_uses_the_ai_draft_only_if_every_number_is_in_the_records(self):
        lines = [("form_check", "Polling unit 13/02/03/001 (pres2027): check fails: parts 250, total 240, difference +10; not a statement about cause."),
                 ("witness_photos_differ", "Polling unit 13/02/03/004 (pres2027): APC 120 against 210; not a statement about cause.")]
        self.put("2027-01-16", lines)
        self.cfg["agents"] = {"bulletin": {"writer": self.p("w", "model-w")}}; self.save()
        TXT["model-w"] = lambda p: "Two records. Unit 13/02/03/001 shows 250 against 240, and about 9,000 votes are affected. These are records of arithmetic and comparisons, not a statement about cause."
        self.run_agent("bulletin")
        meta = json.load(open(os.path.join(self.d, "public", "agents", "bulletin", "2027-01-16.json")))
        self.assertEqual(meta["method"], "template"); self.assertIn("9000", meta["draft_problems"][0])
        self.put("2027-01-17", lines)
        TXT["model-w"] = lambda p: "Two records were published. At unit 13/02/03/001 the parts add to 250 against a total of 240; at 13/02/03/004 two photos show APC 120 and 210. These are records of arithmetic and comparisons, not a statement about cause."
        self.run_agent("bulletin")
        meta = json.load(open(os.path.join(self.d, "public", "agents", "bulletin", "2027-01-17.json")))
        self.assertEqual(meta["method"], "ai draft, checked", meta["draft_problems"])
        self.assertEqual(self.run_agent("bulletin")["bulletins"], 0)

    def test_broadcast_previews_when_off_and_posts_signed_when_on(self):
        self.put("2027-01-15", [("form_check", "Old line, before start; not a statement about cause.")])
        self.put("2027-01-16", [("form_check", "Polling unit 13/02/03/001 (pres2027), result form photographed by a witness (fingerprint abcdef0123456789): check 'party votes add up to total valid votes' fails: parts 250, total 240, difference +10. Machine-read by two independent AI models (model-a, model-b); not a statement about cause.")] * 1
                 + [("sample_rate", "x" * 400 + "; not a statement about cause.")])
        r = self.run_agent("broadcast")
        self.assertFalse(r["enabled"])
        prev = json.load(open(os.path.join(self.d, "public", "agents", "broadcast_preview.json")))
        self.assertEqual(len(prev["would_post"]), 3)
        self.cfg["agents"] = {"broadcast": {"enabled": True, "start_at": "2027-01-16T00:00:00Z", "endpoint": self.base + "/2/tweets", "public_url": "https://civiclens.example", "max_per_hour": 5}}; self.save()
        with self.assertRaises(ValueError):
            self.run_agent("broadcast")
        self.env.update({"X_API_KEY": "ck", "X_API_SECRET": "cs", "X_ACCESS_TOKEN": "tk", "X_ACCESS_SECRET": "ts"})
        r = self.run_agent("broadcast")
        self.assertEqual((r["posted"], r["skipped_old"]), (2, 1))
        self.assertTrue(all(ok for ok, _ in POSTS))
        for _, t in POSTS:
            self.assertTrue(t.endswith("Not a statement about cause. https://civiclens.example"))
            self.assertLessEqual(len(t) - len("https://civiclens.example") + BC.URL_WEIGHT, 280)
        self.assertEqual(self.run_agent("broadcast")["posted"], 0)


class Confirmation(Base):
    def test_a_finding_the_third_model_does_not_confirm_is_held_not_published(self):
        self.gate()
        bad = form(); bad["TOTAL VALID VOTES"] = 1
        self.cap("13/02/03/001", png(1), bad)
        for m in ("model-c", "model-d"):                                                                   # models outside the reading see the true sheet
            IMG[m] = lambda keys, sha_: {k: str(form().get(k.split("|")[0], "?")) for k in keys}
        self.read()
        self.assertEqual(self.published("ai-reader"), [])
        held = [r[0] for r in self.db().execute("SELECT why FROM agent_held WHERE agent='ai-reader'")]
        self.assertTrue(held and all(w.startswith("not confirmed") for w in held), held)
        self.assertTrue(any("TOTAL VALID VOTES reads 240 to model-c" in w for w in held), held)


class EndToEnd(Base):
    def test_run_all_agents_cases_endpoints_and_public_wording(self):
        self.gate()
        bad = form(); bad["TOTAL VALID VOTES"] = 230
        s1, sha = self.cap("13/02/03/001", png(1), bad)
        self.cap("13/02/03/001", png(2), form(apc=210, valid=330, used=340))
        self.read()
        srv = CP.Server(("127.0.0.1", 0), self.d, env=self.env, seal=False)
        threading.Thread(target=srv.serve_forever, daemon=True).start(); self.addCleanup(srv.shutdown)
        base = "http://127.0.0.1:%d" % srv.server_address[1]
        req = lambda path, body: json.loads(urllib.request.urlopen(urllib.request.Request(base + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})).read())
        self.assertIn("challenge", req("/api/challenge", {"election": "pres2027", "pu_code": "13/02/03/001", "photo": sha[:16], "row": "LP"}))
        self.assertIn("claim", req("/api/claim", {"election": "pres2027", "pu_code": "13/02/03/001", "url": "https://example.org/a.jpg"}))
        self.assertIn(b"Check a result sheet", urllib.request.urlopen(base + "/check").read())
        IMG["model-d"] = IMG["model-e"] = lambda keys, sha_: {k: "80" for k in keys}
        res = A.run_once(self.d, self.env)
        self.assertFalse(os.path.exists(os.path.join(self.d, "cases", "INDEX.csv")) and list(csv.DictReader(open(os.path.join(self.d, "cases", "INDEX.csv")))))  # receipts not sealed yet: packs wait
        self.changelog()
        res = A.run_once(self.d, self.env)
        self.assertFalse([k for k, v in res.items() if isinstance(v, dict) and "error" in v and k not in ("news",)], res)
        st = json.load(open(os.path.join(self.d, "public", "agents", "status.json")))
        self.assertIn("certificate for electronic evidence (Evidence Act s.84)", " ".join(st["people_needed_for"]))
        self.assertTrue(os.path.exists(os.path.join(self.d, "cases", "INDEX.csv")))
        idx = list(csv.DictReader(open(os.path.join(self.d, "cases", "INDEX.csv"))))
        self.assertTrue(idx and all("s.84" in r["what_a_person_must_do"] for r in idx))
        for r in idx:
            f = os.path.join(self.d, r["pack_folder"])
            self.assertTrue(os.path.exists(os.path.join(f, "00_INDEX.txt")) and os.path.exists(os.path.join(f, "witness_statement_DRAFT.txt")), os.listdir(f))
        self.assertFalse([x for x in os.listdir(os.path.dirname(os.path.join(self.d, idx[0]["pack_folder"]))) if x.endswith(".building")])
        log = self.changelog().lower()
        self.assertIn(b"public records", urllib.request.urlopen(base + "/records").read())
        self.assertIn(b"Polling unit 13/02/03/001", urllib.request.urlopen(base + "/unit?code=13/02/03/001").read())
        self.assertIn(b"498 contests", urllib.request.urlopen(base + "/contests").read())
        self.assertIn(b"accuracy_gate_passed", urllib.request.urlopen(base + "/public/agents/status.json").read())
        for bad in ("/public/../ledger.sqlite", "/public/%2e%2e/sources.json", "/public/.x.json", "/public/agents/../../sources.json"):
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(base + bad)
        for w in ("winner", "winning", "declared", "leading", " ahead", "fraud", "rigged"):
            self.assertNotIn(w, log)
        self.assertIn("challenge", log)


if __name__ == "__main__":
    unittest.main()
