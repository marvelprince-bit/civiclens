#!/usr/bin/env python3
"""Integrated benchmark: does the combination work? A synthetic election with planted problems, AI readers that make mistakes, and scoring.

    py bench_integrated.py run OUT_DIR [--units 2000] [--error 0.02] [--unclear 0.03]     planted-problem benchmark (minutes)
    py bench_integrated.py throughput OUT_DIR [--forms 640] [--latency 0.5] [--workers 64] parallel reading speed, extrapolated to 176,846 units
    py bench_integrated.py scale OUT_DIR [--units 176846]                               non-AI checks at national scale
    py bench_integrated.py real2023 OUT_DIR                                             the 2023 presidential collation check on real figures

What is planted (every kind is something one of the benchmark projects looks for):
  altered_upload   the form INEC uploads differs from the form posted at the unit, consistently (sums and words still agree)   [MundX, Testigo Digital, GroundWatch]
  replaced_upload  the portal replaces a unit's form with one whose figures differ                                         [MundX "document replacement"]
  arithmetic       an uploaded form whose party votes do not add up to its total                                           [all]
  words            an uploaded form whose APC words differ from its APC figure                                              [MundX]
  inflated_ward    a collated ward total above the sum of its forms (carried up to LGA, state and national)                [Testigo Digital multilevel reconciliation; Enhanced Audit]
  repeated_rows    three units with identical figures for every party                                                       [Testigo Digital "repeated blocks"]
  over_capacity    ballots used above the unit's registered voters                                                          [Testigo Digital "capacity"; GroundWatch]
  reused_photo     one witness photo sent for two units (must be kept out, never become a finding)                         [GroundWatch duplicate photos]
  circulating      a real photo of one unit passed off online as another unit's                                             [fact-checkers]
Simulated AI: each reader independently changes a digit with probability --error and marks a digit unreadable with probability --unclear, per cell.
Real models' mistakes are correlated (the same blurry digit fools both), so this measures the method's protection against independent errors only;
real accuracy is what the accuracy gate measures on INEC's certified forms.
Scored: every planted problem found or missed; every published finding about a unit or area with nothing planted (a false finding); the accuracy
of the combined readings; the risk-limiting audit's result; the independent verifier on the exported record.
"""
import argparse
import base64
import csv
import hashlib
import http.server
import io
import json
import os
import random
import re
import shutil
import sys
import tempfile
import threading
import time

PARTIES = ["APC", "LP", "PDP", "NNPP"]
ACCOUNT = ["REGISTERED", "ACCREDITED", "BALLOTS ISSUED", "UNUSED", "SPOILED", "REJECTED", "TOTAL VALID VOTES", "TOTAL USED"]
ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()


def words(n):
    if n < 20:
        return ONES[n]
    if n < 100:
        return TENS[n // 10] + ("-" + ONES[n % 10] if n % 10 else "")
    if n < 1000:
        return ONES[n // 100] + " hundred" + (" and " + words(n % 100) if n % 100 else "")
    return words(n // 1000) + " thousand" + ((" " if n % 1000 >= 100 else " and ") + words(n % 1000) if n % 1000 else "")


# ------------------------------------------------------------------ simulated AI service
class World:
    figs, form, error, unclear, latency, calls = {}, {}, 0.0, 0.0, 0.0, 0
    lock = threading.Lock()


def _noisy(model, sha, key, v):
    if v is None or v == "?":
        return "?"
    s = str(v)
    r = random.Random("%s|%s|%s" % (model, sha, key))
    if r.random() < World.error:
        i = r.randrange(len(s))
        s = s[:i] + str((int(s[i]) + r.randint(1, 9)) % 10) + s[i + 1:]
        if s[0] == "0" and len(s) > 1:
            s = "1" + s[1:]
    if r.random() < World.unclear:
        i = r.randrange(len(s))
        s = s[:i] + "?" + s[i + 1:]
    return s


class Fake(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_POST(self):
        b = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if World.latency:
            time.sleep(World.latency)
        with World.lock:
            World.calls += 1
        model = b["model"]
        parts = b["messages"][-1]["content"]
        txt = parts if isinstance(parts, str) else "".join(p.get("text", "") for p in parts if isinstance(p, dict))
        imgs = [] if isinstance(parts, str) else [p["image_url"]["url"] for p in parts if isinstance(p, dict) and p.get("type") == "image_url"]
        sha = hashlib.sha256(base64.b64decode(imgs[0].split(",", 1)[1])).hexdigest() if imgs else None
        if sha and "parties_printed" in txt:
            content = json.dumps(World.form.get(sha, {"pu_code": "", "parties_printed": [], "words": {}}))
        elif sha and "physical condition" in txt:
            content = json.dumps({})
        elif sha:
            m = re.search(r"these \d+ keys: (.*)$", txt.strip(), re.S) or re.search(r"exactly as written:\n(.*?)\n", txt, re.S)
            keys = [k.strip() for k in m.group(1).split(", ")]
            f = World.figs.get(sha, {})
            content = json.dumps({"cells": {k: _noisy(model, sha, k, f.get(k.split("|")[0])) for k in keys}})
        else:
            content = json.dumps({"figures": []})
        out = json.dumps({"choices": [{"message": {"content": content}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)


def serve():
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    s.daemon_threads = True
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s, "http://127.0.0.1:%d/v1/chat/completions" % s.server_address[1]


def picture(tag, w=640, h=440):
    from PIL import Image, ImageDraw
    r = random.Random(tag)
    im = Image.new("RGB", (w, h), "white"); d = ImageDraw.Draw(im)
    for k in range(7):
        x, y = r.randrange(w - 120), r.randrange(h - 90)
        d.rectangle([x, y, x + r.randint(40, 120), y + r.randint(30, 90)], fill=(r.randrange(256), r.randrange(256), r.randrange(256)))
    d.text((10, 10), str(tag), fill="black")
    b = io.BytesIO(); im.save(b, "PNG"); return b.getvalue()


def sheet(fig):
    return {k: fig[k] for k in PARTIES + ["REGISTERED", "ACCREDITED", "REJECTED", "TOTAL VALID VOTES", "TOTAL USED"]}


def config(url, extra=None):
    p = lambda n, m: {"name": n, "kind": "openai", "model": m, "url": url, "accept_images": True}
    c = {"publisher": "benchmark", "capture": {"elections": {"pres2027": "Presidential"}},
         "ai_reader": {"readers": [p("a", "model-a"), p("b", "model-b")], "arbiter": p("c", "model-c"), "rereaders": [p("d", "model-d"), p("e", "model-e")],
                       "parties": PARTIES, "send_capture_photos_to_ai": True, "workers": 32, "max_per_round": 100000},
         "agents": {"tabulate": {"workers": 32, "max_per_round": 100000}, "forensics": {"ai_visual": False, "max_per_round": 100000},
                    "audit": {"min_units": 10, "max_draws": 3000, "randomness": "checkpoint", "settle_hours": 0}, "coverage": {"sample_size": 300, "seed": "benchmark"}, "claims": {"send_to_ai": True},
                    "disabled": ["broadcast", "news"]}}
    c.update(extra or {})
    return c


# ------------------------------------------------------------------ the planted-problem benchmark
def build(d, n, seed, env):
    import capture as CP
    import investigator as inv
    import irev
    import pulist
    import results
    import agents as A
    rnd = random.Random(seed)
    db = A.open_db(d); db.executescript(results.RSCHEMA + irev.SCHEMA + pulist.SCHEMA)
    states = ["Benue", "Kano", "Lagos", "Rivers", "Enugu", "Sokoto"]
    units, truth = [], {}
    for i in range(n):
        w = i // 20
        st = states[w % len(states)]
        code = "%02d/%02d/%02d/%03d" % (states.index(st) + 1, w // 100, w % 100, i % 20)
        reg = rnd.randint(300, 1200)
        acc = int(reg * rnd.uniform(0.25, 0.55)); rej = rnd.randint(0, 15)
        valid = acc - rej
        shares = [rnd.random() * x for x in (1.3, 1.1, 0.9, 0.5)]
        tot = sum(shares)
        votes = [int(valid * s / tot) for s in shares]
        votes[0] += valid - sum(votes)
        fig = dict(zip(PARTIES, votes), REGISTERED=reg, ACCREDITED=acc, REJECTED=rej, **{"TOTAL VALID VOTES": valid, "TOTAL USED": valid + rej})
        units.append((code, st, "LGA %d" % (w // 10), "Ward %d" % w))
        truth[code] = fig
    codes = [u[0] for u in units]
    pool = codes[:]
    rnd.shuffle(pool)
    take = lambda k: [pool.pop() for _ in range(k)]
    k = max(2, n // 200)
    plant = {"altered_upload": take(2 * k), "replaced_upload": take(k), "arithmetic": take(k), "words": take(k), "repeated_rows": take(3),
             "over_capacity": take(2), "reused_photo": take(4), "circulating": take(1)}
    ward_of = {u[0]: u[3] for u in units}
    wards = sorted({u[3] for u in units})
    inflated = rnd.sample([w for w in wards if not any(ward_of[c] == w for p in plant.values() for c in p)] or wards, 2)
    plant["inflated_ward"] = inflated
    upload = {c: dict(f) for c, f in truth.items()}
    for c in plant["altered_upload"]:
        mv = min(40, upload[c]["LP"]); upload[c]["APC"] += mv; upload[c]["LP"] -= mv
    src = plant["repeated_rows"][0]
    for c in plant["repeated_rows"][1:]:
        truth[c] = dict(truth[src]); upload[c] = dict(truth[src])
    regs = {u[0]: truth[u[0]]["REGISTERED"] for u in units}
    for c in plant["over_capacity"]:
        regs[c] = truth[c]["TOTAL USED"] - 25
        for x in (truth[c], upload[c]):
            x["REGISTERED"] = regs[c]
    db.execute("INSERT INTO pu_snapshots VALUES('bench','pres2027','synthetic list','t','t','',NULL,?)", (n,))
    db.executemany("INSERT INTO pu_list VALUES('bench',?,?,?,?,?,?)", [(u[0], u[1], u[2], u[3], "unit", regs[u[0]]) for u in units])
    od = os.path.join(d, "archive", "objects"); os.makedirs(od, exist_ok=True)
    def put(code, version, fig, word_over=None):
        data = picture("upload|%s|%d" % (code, version))
        sha = hashlib.sha256(data).hexdigest()
        open(os.path.join(od, sha + ".png"), "wb").write(data)
        World.figs[sha] = sheet(fig)
        wd = {r: words(fig[r]) for r in PARTIES + ["TOTAL VALID VOTES", "REJECTED", "TOTAL USED", "ACCREDITED", "REGISTERED"]}
        wd.update(word_over or {})
        World.form[sha] = {"pu_code": code, "parties_printed": PARTIES, "words": wd}
        db.execute("INSERT INTO irev_forms(election,pu_code,version,seen_at,uploaded_at,form_url,form_sha256) VALUES('pres2027',?,?,?,?,?,?)",
                   (code, version, inv.now(), inv.now(), "https://forms.example/%s.png" % sha[:12], sha))
        return sha
    latest = {}
    for c in codes:
        f = dict(upload[c])
        over = None
        if c in plant["arithmetic"]:
            f["TOTAL VALID VOTES"] += 25; f["TOTAL USED"] += 25; f["ACCREDITED"] = max(f["ACCREDITED"], f["TOTAL USED"])
        if c in plant["words"]:
            over = {"APC": words(f["APC"] + 100)}
        put(c, 1, f, over)
        latest[c] = f
        if c in plant["replaced_upload"]:
            g = dict(f); mv = min(60, g["LP"]); g["APC"] += mv; g["LP"] -= mv
            put(c, 2, g); latest[c] = g
    for c, f in latest.items():
        db.execute("INSERT INTO pu_results(election,pu_code,version,seen_at,published_at,registered,accredited,valid,rejected,votes_cast,parties,form_url,form_sha256,source,checks,status) "
                   "VALUES('pres2027',?,1,'t','t',?,?,?,?,?,?,'',NULL,'inec','[]','ok')",
                   (c, f["REGISTERED"], f["ACCREDITED"], f["TOTAL VALID VOTES"], f["REJECTED"], f["TOTAL USED"], json.dumps({p: f[p] for p in PARTIES})))
    agg = {}
    for code, st, lga, ward in units:
        f = latest[code]
        for key in (("ward", st, lga, ward), ("lga", st, lga, ""), ("state", st, "", ""), ("national", "", "", "")):
            a = agg.setdefault(key, {p: 0 for p in PARTIES})
            for p in PARTIES:
                a[p] += f[p]
    for wname in inflated:
        st, lga = next((u[1], u[2]) for u in units if u[3] == wname)
        for key in (("ward", st, lga, wname), ("lga", st, lga, ""), ("state", st, "", ""), ("national", "", "", "")):
            agg[key]["APC"] += 500
    for (lvl, st, lga, ward), a in agg.items():
        db.execute("INSERT INTO agg_totals VALUES('pres2027',?,?,?,?,1,'t',NULL,NULL,NULL,NULL,NULL,?,NULL,NULL)", (lvl, st, lga, ward, json.dumps(a)))
    db.commit(); db.close()
    witness = set(rnd.sample(codes, max(1, int(0.15 * n)))) | set(plant["altered_upload"]) | set(plant["reused_photo"][:2])
    photo = {}
    for c in sorted(witness):
        data = picture("posted|%s" % c)
        sha = hashlib.sha256(data).hexdigest()
        World.figs[sha] = sheet(truth[c])
        World.form[sha] = {"pu_code": c, "parties_printed": PARTIES, "words": {}}
        photo[c] = (data, sha)
    a, b = plant["reused_photo"][0], plant["reused_photo"][2]
    photo[b] = photo[a]                                            # the same picture sent for a second unit
    a2, b2 = plant["reused_photo"][1], plant["reused_photo"][3]
    photo[b2] = photo[a2]
    for c, (data, sha) in sorted(photo.items()):
        CP.stage_stream(d, io.BytesIO(data), len(data), sha, 10 ** 9)
        CP.receive(d, {"receipt_code": hashlib.sha256(("r" + c + sha).encode()).hexdigest()[:30], "election": "pres2027", "pu_code": c, "how_seen": "posted",
                       "files": [{"sha256": sha, "role": "form"}]}, env)
    return units, truth, latest, plant, photo


def run(out, n=2000, error=0.02, unclear=0.03, seed=7):
    sys.dont_write_bytecode = True
    import agents as A
    import ag_claims as CL
    import autoread as AR
    import capture as CP
    import merkle as M
    import record
    import rla
    import tabulate as TB
    World.error, World.unclear, World.latency = error, unclear, 0.0
    srv, url = serve()
    d = os.path.join(out, "workspace"); shutil.rmtree(d, ignore_errors=True); os.makedirs(d)
    json.dump(config(url), open(os.path.join(d, "sources.json"), "w"))
    json.dump({"passed": True, "configured_models": sorted(__import__("ai_reader").configured_models(d) or []), "note": "benchmark: gate set; the benchmark measures accuracy itself"}, open(os.path.join(d, "ai_gate.json"), "w"))
    env = {CP.KEY_ENV: "5a" * 32, M.ENV: "6b" * 32}
    os.environ["CIVICLENS_FAST"] = "1"
    t0 = time.time()
    units, truth, latest, plant, photo = build(d, n, seed, env)
    t_build = time.time() - t0
    data, sha = photo[plant["circulating"][0]] if plant["circulating"][0] in photo else photo[sorted(photo)[0]]
    victim = sorted(set(truth) - set(photo))[0]
    CP.stage_stream(d, io.BytesIO(data), len(data), sha, 10 ** 9)
    owner = [c for c, (_, s) in photo.items() if s == sha][0]
    CL.receive_claim(d, {"election": "pres2027", "pu_code": victim, "sha256": sha})
    t1 = time.time()
    AR.once(d, env)
    t_witness = time.time() - t1
    CP.Sealer(d, threading.Lock(), env).once(); M.checkpoint(d, env)
    t2 = time.time()
    A.run_once(d, env)
    t_agents1 = time.time() - t2
    # certified copies (the truth) for every unit the audit drew that still lacks evidence
    rd = os.path.join(d, "public", "agents", "rla")
    need = set()
    for f in os.listdir(rd) if os.path.isdir(rd) else []:
        if f.endswith("_needs_evidence.csv"):
            need |= {r["code"] for r in csv.DictReader(open(os.path.join(rd, f)))}
    with open(os.path.join(rd, "ctc_pres2027.csv"), "w", newline="") as fh:
        w = csv.writer(fh); w.writerow(["code", "party", "low", "high", "used"])
        for c in sorted(need):
            for p in PARTIES:
                w.writerow([c, p, truth[c][p], truth[c][p], truth[c]["TOTAL USED"]])
    A.run_once(d, env)
    CP.Sealer(d, threading.Lock(), env).once(); M.checkpoint(d, env)
    db = A.open_db(d)
    rla.audit(d, db, env); record.record(d, db, env); db.commit()
    pub = [dict(r) for r in db.execute("SELECT agent, kind, key, text FROM agent_published")]
    quarantined = {r[0] for r in db.execute("SELECT s.pu_code FROM agent_quarantine q JOIN submissions s ON s.id=q.submission_id")}
    claims = [dict(r) for r in db.execute("SELECT verdict FROM agent_claim_results")]
    tally = {r["pu_code"]: r for r in TB.tally(db)}
    held_wards = {r[0].split(":")[5] for r in db.execute("SELECT key FROM agent_held WHERE key LIKE 'tab:%:ward:%'")}
    tallies = [dict(r) for r in db.execute("SELECT pu_code, version, record FROM machine_tally WHERE status='read'")]
    db.close()
    CP.Sealer(d, threading.Lock(), env).once(); M.checkpoint(d, env)
    zipp = os.path.join(out, "benchmark_record.zip")
    rec = record.export(d, zipp, {"CIVICLENS_SIGNING_KEY": env[M.ENV]})
    import subprocess
    vr = subprocess.run([sys.executable, "-I", "-c", "import zipfile,sys,os,tempfile; t=tempfile.mkdtemp(); zipfile.ZipFile(sys.argv[1]).extractall(t); "
                         "sys.path.insert(0, os.path.join(t,'verifier')); import verify_record; sys.exit(verify_record.main([t]))", zipp], capture_output=True, text=True, cwd="/")
    srv.shutdown()
    # ---------------- scoring
    code_re = re.compile(r"\b\d{2}/\d{2}/\d{2}/\d{3}\b")
    ward_by_code = {u[0]: u for u in units}
    planted_units = set(c for k, v in plant.items() if k != "inflated_ward" for c in v)
    expect = {"altered_upload": ("posted_form_differs_from_upload",), "replaced_upload": ("replaced_upload_differs",), "arithmetic": ("uploaded_form_check",),
              "words": ("uploaded_form_check",), "repeated_rows": ("repeated_figures",), "over_capacity": ("over_capacity", "uploaded_form_check")}
    found = {}
    for kind, kinds in expect.items():
        hit = [c for c in plant[kind] if any(p["kind"] in kinds and c in p["text"] and (kind != "words" or "words" in p["text"]) and (kind != "arithmetic" or "add up" in p["text"]) for p in pub)]
        found[kind] = {"planted": len(plant[kind]), "found": len(hit), "missed": sorted(set(plant[kind]) - set(hit))}
    infl = plant["inflated_ward"]
    area_lines = [p for p in pub if p["kind"] == "tabulation_bound"]
    hit_w = [w for w in infl if any(p["key"].split(":")[2] == "ward" and p["key"].split(":")[5] == w for p in area_lines)]
    held_w = held_wards - set(hit_w)
    found["inflated_ward"] = {"planted": len(infl), "found": len(hit_w), "caught_but_held_for_a_person": sorted(set(infl) & held_w), "missed": sorted(set(infl) - set(hit_w) - held_w)}
    found["reused_photo"] = {"planted": 2, "found": sum(1 for x, y in ((plant["reused_photo"][0], plant["reused_photo"][2]), (plant["reused_photo"][1], plant["reused_photo"][3])) if x in quarantined and y in quarantined),
                             "missed": []}
    found["circulating"] = {"planted": 1, "found": sum(1 for c in claims if c["verdict"] == "picture_of_other_unit"), "missed": []}
    unit_kinds = {"posted_form_differs_from_upload", "replaced_upload_differs", "uploaded_form_check", "repeated_figures", "over_capacity", "form_check",
                  "witness_photos_differ", "photo_differs_from_inec_form"}
    false_unit = [p for p in pub if p["kind"] in unit_kinds and not (set(code_re.findall(p["text"])) & planted_units)]
    infl_set = set(infl)
    def area_ok(key):
        parts = key.split(":")
        lvl, st, lga, ward = parts[2], parts[3], parts[4], parts[5]
        rel = [u for u in units if u[3] in infl_set]
        return any(lvl == "national" or (lvl == "state" and u[1] == st) or (lvl == "lga" and u[2] == lga) or (lvl == "ward" and u[3] == ward) for u in rel)
    false_area = [p for p in pub if p["kind"] in ("tabulation_bound", "collation_bound") and not area_ok(p["key"])]
    reused_leak = [p for p in pub if p["kind"] in unit_kinds and any(c in p["text"] for c in plant["reused_photo"][2:])]
    right = wrong = abstain = 0
    maxv = {}
    for r in tallies:
        maxv[r["pu_code"]] = max(maxv.get(r["pu_code"], 0), r["version"])
    for r in tallies:
        code = r["pu_code"]
        if r["version"] != maxv[code] or code in plant["arithmetic"]:
            continue
        true = sheet(latest[code])
        for k, v in json.loads(r["record"])["values"].items():
            if k not in true:
                continue
            got = v.get("FIGURE")
            if isinstance(got, int):
                right += got == true[k]; wrong += got != true[k]
            else:
                abstain += 1
    audits = []
    for f in sorted(os.listdir(rd)):
        if f.endswith(".json"):
            j = json.load(open(os.path.join(rd, f)))
            audits.append({"pair": "%s vs %s" % (j["party_with_most_reported_votes"], j["other_party"]), "draws": len(j["draws"]), "distinct_units": j["distinct_units"],
                           "measured_risk": round(j["measured_risk"], 6), "confirmed": j["confirmed"], "draws_to_confirm": j.get("draws_to_confirm"),
                           "units_needing_evidence": len(j["missing_evidence"])})
    total_planted = sum(v["planted"] for v in found.values())
    total_found = sum(v["found"] for v in found.values())
    report = {"units": n, "simulated_ai_error_per_cell": error, "simulated_unclear_per_cell": unclear, "seed": seed,
              "planted": {k: v for k, v in found.items()}, "recall": round(total_found / total_planted, 4), "planted_total": total_planted, "found_total": total_found,
              "false_unit_findings": len(false_unit), "false_area_findings": len(false_area), "reused_photo_leaks": len(reused_leak),
              "false_examples": [p["text"][:200] for p in (false_unit + false_area)[:5]],
              "published_lines": len(pub), "by_kind": {k: sum(1 for p in pub if p["kind"] == k) for k in sorted({p["kind"] for p in pub})},
              "combined_reading_accuracy": {"cells_right": right, "cells_wrong": wrong, "cells_unreadable": abstain,
                                            "accuracy_when_read": round(right / max(1, right + wrong), 6)},
              "risk_limiting_audits": audits,
              "independent_verifier": {"exit_code": vr.returncode, "summary": vr.stdout.strip().splitlines()[-1] if vr.stdout.strip() else vr.stderr[-300:],
                                       "checks": [l for l in vr.stdout.splitlines() if l.startswith(("PASS", "FAIL", "NOTE"))]},
              "seconds": {"build": round(t_build, 1), "witness_reading": round(t_witness, 1), "first_agent_round": round(t_agents1, 1)},
              "ai_calls": World.calls, "record": {"file": os.path.basename(zipp), "sha256": rec["sha256"], "files": rec["files"]}}
    json.dump(report, open(os.path.join(out, "benchmark_report.json"), "w"), indent=1)
    return report


def throughput(out, forms=640, latency=0.5, workers=64):
    import agents as A
    import capture as CP
    import investigator as inv
    import irev
    import merkle as M
    import results
    import tabulate as TB
    World.error, World.unclear, World.latency, World.calls = 0.0, 0.0, latency, 0
    srv, url = serve()
    d = os.path.join(out, "throughput"); shutil.rmtree(d, ignore_errors=True); os.makedirs(d)
    cfg = config(url); cfg["agents"]["tabulate"]["workers"] = workers
    json.dump(cfg, open(os.path.join(d, "sources.json"), "w"))
    db = A.open_db(d); db.executescript(results.RSCHEMA + irev.SCHEMA)
    od = os.path.join(d, "archive", "objects"); os.makedirs(od)
    for i in range(forms):
        data = picture("t%d" % i, 320, 220); sha = hashlib.sha256(data).hexdigest()
        open(os.path.join(od, sha + ".png"), "wb").write(data)
        World.figs[sha] = {"APC": 100, "LP": 80, "PDP": 40, "NNPP": 10, "REGISTERED": 900, "ACCREDITED": 300, "REJECTED": 10, "TOTAL VALID VOTES": 230, "TOTAL USED": 240}
        World.form[sha] = {"pu_code": "01/01/01/%03d" % (i % 1000), "parties_printed": PARTIES, "words": {}}
        db.execute("INSERT INTO irev_forms(election,pu_code,version,seen_at,uploaded_at,form_url,form_sha256) VALUES('pres2027',?,1,'t','t','x',?)", ("01/01/%02d/%03d" % (i // 1000, i % 1000), sha))
    db.commit()
    t = time.time()
    r = TB.tabulate(d, db, {})
    db.commit(); db.close()
    sec = time.time() - t
    srv.shutdown()
    per = World.calls / max(1, r["read"])
    rate = r["read"] / sec
    res = {"forms": forms, "read": r["read"], "failed": r["failed"], "workers": workers, "simulated_latency_per_ai_call_s": latency, "ai_calls_per_form": round(per, 2),
           "seconds": round(sec, 1), "forms_per_second": round(rate, 2), "theoretical_forms_per_second": round(workers / (per * latency), 2),
           "hours_for_176846_units_at_this_rate": round(176846 / rate / 3600, 2),
           "hours_for_176846_units_at_4s_per_call_and_256_workers": round(176846 * per * 4.0 / 256 / 3600, 2)}
    json.dump(res, open(os.path.join(out, "throughput_report.json"), "w"), indent=1)
    return res


def scale(out, n=176846, seed=11):
    """Everything after reading, at national size: tabulation bounds for every ward, LGA, state and the country, patterns, gaps, and a risk-limiting audit."""
    import agents as A
    import ag_collation as COL
    import gaps as G
    import irev
    import patterns as PT
    import pulist
    import results
    import rlacore as RC
    import tabulate as TB
    d = os.path.join(out, "scale"); shutil.rmtree(d, ignore_errors=True); os.makedirs(d)
    json.dump({"publisher": "benchmark", "ai_reader": {"parties": PARTIES, "confirm_findings": False}}, open(os.path.join(d, "sources.json"), "w"))
    json.dump({"passed": True, "configured_models": sorted(__import__("ai_reader").configured_models(d) or [])}, open(os.path.join(d, "ai_gate.json"), "w"))
    rnd = random.Random(seed)
    db = A.open_db(d); db.executescript(results.RSCHEMA + irev.SCHEMA + pulist.SCHEMA + TB.TSCHEMA)
    t = time.time()
    rows_list, rows_tally, agg = [], [], {}
    states = ["S%02d" % i for i in range(37)]
    for i in range(n):
        st = states[i % 37]; w = i // 20; lga = "L%d" % (w // 11); ward = "W%d" % w
        code = "%02d/%02d/%02d/%03d" % (i % 37 + 1, (w // 11) % 100, w % 100, i % 1000)
        reg = rnd.randint(300, 1200); used = int(reg * rnd.uniform(.25, .5)); rej = rnd.randint(0, 9); valid = used - rej
        a = int(valid * rnd.uniform(.3, .6)); b = int((valid - a) * rnd.uniform(.4, .7)); c_ = int((valid - a - b) * .6); e = valid - a - b - c_
        vals = {"APC": a, "LP": b, "PDP": c_, "NNPP": e, "REGISTERED": reg, "ACCREDITED": used, "REJECTED": rej, "TOTAL VALID VOTES": valid, "TOTAL USED": used}
        rows_list.append(("scale", code, st, lga, ward, "u", reg))
        rec = {"values": {k: {"FIGURE": v} for k, v in vals.items()}, "readers": [{"model": "model-a"}, {"model": "model-b"}], "arbiter": None}
        rows_tally.append((hashlib.sha256(code.encode()).hexdigest(), "pres2027", code, 1, "t", "read", json.dumps(rec), "[]", None))
        for key in (("ward", st, lga, ward), ("lga", st, lga, ""), ("state", st, "", ""), ("national", "", "", "")):
            g = agg.setdefault(key, {p: 0 for p in PARTIES})
            for p in PARTIES:
                g[p] += vals[p]
    db.execute("INSERT INTO pu_snapshots VALUES('scale','pres2027','l','t','t','',NULL,?)", (n,))
    db.executemany("INSERT INTO pu_list VALUES(?,?,?,?,?,?,?)", rows_list)
    db.executemany("INSERT INTO machine_tally VALUES(?,?,?,?,?,?,?,?,?)", rows_tally)
    keys = sorted(agg)
    for j, k in enumerate(keys):
        g = dict(agg[k])
        if k[0] == "ward" and j % 997 == 0:
            g["APC"] += 300                          # a few wrong ward totals to find
        db.execute("INSERT INTO agg_totals VALUES('pres2027',?,?,?,?,1,'t',NULL,NULL,NULL,NULL,NULL,?,NULL,NULL)", (k[0], k[1], k[2], k[3], json.dumps(g)))
    db.commit()
    t_load = time.time() - t
    times = {}
    t = time.time(); T = TB.tally(db); times["read_tally"] = time.time() - t
    byel = {}
    for r in T:
        byel.setdefault(r["election"], {}).setdefault(r["pu_code"], []).append(r)
    t = time.time(); db.executescript(COL.CSCHEMA); res = COL.check_totals(d, db, COL.latest_aggs(db), byel, TB.SRC); times["bounds_all_totals"] = time.time() - t
    t = time.time(); PT.patterns(d, db, {}); times["patterns"] = time.time() - t
    t = time.time(); G.gaps(d, db, {}); times["gaps"] = time.time() - t
    lst = [{"code": r["pu_code"], "N": max(r["values"]["REGISTERED"], r["values"]["TOTAL USED"]), "rep_a": r["values"]["APC"], "rep_b": r["values"]["LP"]} for r in T]
    ev = {r["pu_code"]: (r["values"]["APC"], r["values"]["LP"], r["values"]["TOTAL USED"]) for r in T}
    t = time.time(); au = RC.audit(lst, ev, "scale-seed", 2000); times["audit_2000_draws"] = time.time() - t
    db.commit(); db.close()
    out_ = {"units": n, "collated_totals": len(keys), "wrong_ward_totals_planted": sum(1 for j, k in enumerate(keys) if k[0] == "ward" and j % 997 == 0),
            "totals_contradicted": res["contradictions"], "seconds_to_load_synthetic_data": round(t_load, 1), "seconds": {k: round(v, 2) for k, v in times.items()},
            "audit": {"v": round(au["v"], 4), "confirmed": au["confirmed"], "draws_to_confirm": next((x["i"] + 1 for x in au["draws"] if x["T"] >= 20), None)}}
    json.dump(out_, open(os.path.join(out, "scale_report.json"), "w"), indent=1)
    return out_


def real2023(out):
    """2023 presidential, real figures: state rows of INEC's EC8D(A) (reference set from Evidence 001) against the national total row."""
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "research", "evidence_001", "reference_EC8DA_secondary.json")
    j = json.load(open(p))
    vals = j.get("values", j)
    states = sorted(r for r in vals if r != "TOTAL")
    res = {}
    for party in ("APC", "LP", "NNPP", "PDP"):
        s = sum(int(vals[st][party]) for st in states)
        t = int(vals["TOTAL"][party])
        res[party] = {"sum_of_state_rows": s, "national_total_row": t, "difference_total_minus_sum": t - s}
    out_ = {"source": "reference_EC8DA_secondary.json (state rows from community transcriptions with three slips corrected; national row from INEC's report); "
                      "Benue APC confirmed on the certified true copy (Evidence 001)",
            "states": len(states), "by_party": res}
    json.dump(out_, open(os.path.join(out, "real2023_report.json"), "w"), indent=1)
    return out_


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = ap.add_subparsers(dest="cmd", required=True)
    r = s.add_parser("run"); r.add_argument("out"); r.add_argument("--units", type=int, default=2000); r.add_argument("--error", type=float, default=0.02)
    r.add_argument("--unclear", type=float, default=0.03); r.add_argument("--seed", type=int, default=7)
    t = s.add_parser("throughput"); t.add_argument("out"); t.add_argument("--forms", type=int, default=640); t.add_argument("--latency", type=float, default=0.5); t.add_argument("--workers", type=int, default=64)
    c = s.add_parser("scale"); c.add_argument("out"); c.add_argument("--units", type=int, default=176846)
    s.add_parser("real2023").add_argument("out")
    a = ap.parse_args(argv)
    os.makedirs(a.out, exist_ok=True)
    if a.cmd == "run":
        res = run(a.out, a.units, a.error, a.unclear, a.seed)
    elif a.cmd == "throughput":
        res = throughput(a.out, a.forms, a.latency, a.workers)
    elif a.cmd == "scale":
        res = scale(a.out, a.units)
    else:
        res = real2023(a.out)
    print(json.dumps(res, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
