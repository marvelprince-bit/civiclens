"""The collation ladder: every announced total beside the sum of the sheets under it, and the first step where they stop adding up.

INEC does not publish the ward, local government and state sheets online. This agent puts what CivicLens could get for each step in one place and checks it against the step below:

    polling unit sheets  ->  ward  ->  local government  ->  state  ->  Nigeria

Where a figure for an area came from decides what is said about it:
    a photo of the sheet, an official copy or INEC's own total    "the sheet shows X; the polling units add up to Y"
    a recording of the announcement                               "X was announced; the polling units add up to Y"
    news, a party, an observer or a post                          "X was reported, not verified"
    nothing                                                       "figure not obtained"
Missing sheets are counted, never estimated ("14 of 17 sheets"). A figure is called out only when no value of the missing or unclear sheets could make it fit.

Sealed sums. Before any ward figure reaches CivicLens, the sum of that ward's polling unit sheets is fixed: written down with the sheets it used and the sheets still missing, fingerprinted with a
random salt, and the fingerprint of the whole batch goes into the signed, independently timestamped public history. Nobody can say later that the sum was made to fit the announcement. Until the
reading test (accuracy gate) is passed only fingerprints are public; then the sums are opened and anyone can recompute them:

    python ladder.py verify BATCH_FILE.json
    python ladder.py run DIR

A sealed sum is arithmetic on named sheets. It is not a result. Figures are public only after the reading test is passed, and a step is called out only after other models have re-read the cells it rests on.
Written to public/agents/ladder_<election>.json, public/agents/ladder/<election>_<state>.json and public/agents/sealed/<batch>.json; shown at /ladder.
"""
import hashlib
import html
import json
import os
import re
import secrets
import sys
import time
import urllib.parse

import addup
import ag_collation as COL
import ag_sheets as SH
import agents as A
import investigator as inv
import reported_totals as RT
import tabulate as TB

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS ls_batches(batch TEXT PRIMARY KEY, election TEXT, at TEXT, wards INTEGER, sheets INTEGER)",
    "CREATE TABLE IF NOT EXISTS ls_seals(id INTEGER PRIMARY KEY AUTOINCREMENT, batch TEXT, election TEXT, area TEXT, at TEXT, leaf TEXT, salt TEXT, digest TEXT, payload TEXT)",
    "CREATE INDEX IF NOT EXISTS ls_seals_area ON ls_seals(election, area, id)")
LEVELS = ("ward", "lga", "state", "national")
WORD = {"unit": "polling unit", "ward": "ward", "lga": "local government", "state": "state", "national": "Nigeria"}
FORM = {"EC8B": "ward", "EC8C": "lga", "EC8D": "state", "EC8E": "national"}
HEARD = ("livestream", "radio")
VALID = "TOTAL VALID VOTES"
OFFICIAL_ROWS = {"valid": VALID, "rejected": "REJECTED", "accredited": "ACCREDITED", "votes_cast": "TOTAL USED", "registered": "REGISTERED"}
FITS, BREAKS, WAITS, NONE, CHECKING = "adds up", "does not add up", "cannot be checked yet", "figure not obtained", "being read again"
LAST = {}


def ensure(db):
    for s in SCHEMA:
        db.execute(s)
    for t in ("ls_batches", "ls_seals"):
        for op in ("update", "delete"):
            db.execute("CREATE TRIGGER IF NOT EXISTS %s_no_%s BEFORE %s ON %s BEGIN SELECT RAISE(ABORT,'%s is write-once'); END" % (t, op, op.upper(), t, t))


# ------------------------------------------------------------------ the areas and what is held for them
def tree(areas):
    """{key: {"units": [...], "children": [...], "code": "13/02/03", "name": (state, lga, ward)}} with keys as in twin.py."""
    out = {}
    for pu, (st, lg, wd, _) in sorted(areas.items()):
        s, l, w = COL._norm(st), COL._norm(lg), COL._norm(wd)
        chain = [("national",), ("state", s), ("lga", s, l), ("ward", s, l, w)]
        for i, k in enumerate(chain):
            n = out.setdefault(k, {"units": [], "children": [], "names": (st, lg, wd)[:i], "codes": {}})
            n["units"].append(pu)
            c = "/".join(pu.split("/")[:i]) or "NG"
            n["codes"][c] = n["codes"].get(c, 0) + 1
            if i + 1 < 4 and chain[i + 1] not in out:
                n["children"].append(chain[i + 1])
    for n in out.values():
        n["code"] = max(n.pop("codes").items(), key=lambda x: x[1])[0]
    return out


def unit_sheets(db, election):
    """One entry per unit: INEC's upload as read, else the photos of the sheet posted or handed over there. The source is kept beside it."""
    try:
        up = {r["pu_code"]: r for r in TB.tally(db, election)}
    except Exception:                                             # no upload has been read yet
        up = {}
    ph = {}
    for r in A.readings(db, election):
        ph.setdefault(r["pu_code"], []).append(r)
    out = {}
    for u in set(up) | set(ph):
        out[u] = {"from": "INEC upload" if u in up else "photo of the sheet", "reads": [up[u]] if u in up else ph[u]}
    return out


def total(units, sheets, areas, row, skip=()):
    """What the sheets of these units add up to for one row: (least, most or None, sheets used, units left open)."""
    lo, hi, used, left = 0, 0, 0, []
    for u in units:
        s = sheets.get(u)
        rg = COL.unit_ranges(s["reads"], row) if s and u not in skip else None
        if isinstance(skip, dict) and skip.get(u):
            rg = skip[u]
        reg = areas[u][3]
        if rg is None or (rg[0] == 0 and rg[1] is None):
            left.append(u)
            hi = None if hi is None or reg is None else hi + reg
            continue
        lo += rg[0]
        used += 1
        top = rg[1] if rg[1] is not None else reg
        if rg[1] is None or rg[0] != rg[1]:
            left.append(u)
        hi = None if hi is None or top is None else hi + max(top, rg[0])
    return lo, hi, used, left


def figures(db, election, nodes):
    """Everything held for each area, best evidence first: [{"how","rank","values","at","copies","rival_agents","sources"}]."""
    out = {}
    code = {(k[0], tuple(SH.code(n["code"]) or ())): k for k, n in nodes.items()}
    when = dict(db.execute("SELECT id, created_at FROM submissions").fetchall())
    for r in A.sheet_readings(db, election):
        k = code.get((FORM.get(r["form_type"]), tuple(SH.code(r["pu_code"]) or ())))
        if not k:
            continue
        for f in out.setdefault(k, []):                            # another photo with the same figures strengthens the first, it is not a second figure
            both = [x for x in f["values"] if r["values"].get(x) is not None and f["values"][x] is not None]
            if f["how"] == "sheet" and both and all(f["values"][x] == r["values"][x] for x in both):
                f["copies"] += 1; f["_who"].add((r["capacity"], r["party"])); f["reads"].append(r)
                f["values"] = dict(r["values"], **{x: v for x, v in f["values"].items() if v is not None})
                break
        else:
            out[k].append({"how": "sheet", "rank": 0, "values": {x: v for x, v in r["values"].items() if v is not None}, "at": when.get(r["submission_id"]) or "", "copies": 1,
                           "_who": {(r["capacity"], r["party"])}, "sources": [], "reads": [r]})
    for g in COL.latest_aggs(db) or []:
        if g["election"] != election:
            continue
        k = {"national": ("national",), "state": ("state", COL._norm(g["state"])), "lga": ("lga", COL._norm(g["state"]), COL._norm(g["lga"])),
             "ward": ("ward", COL._norm(g["state"]), COL._norm(g["lga"]), COL._norm(g["ward"]))}.get(g["level"])
        v = {OFFICIAL_ROWS[m]: g[m] for m in OFFICIAL_ROWS if g[m] is not None}
        v.update({p.upper(): x for p, x in json.loads(g["parties"] or "{}").items() if x is not None})
        if k in nodes and v:
            out.setdefault(k, []).append({"how": "inec", "rank": 1, "values": v, "at": g["seen_at"], "copies": 1, "_who": set(), "sources": ["INEC"], "reads": []})
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='rt_reports'").fetchone():
        byname = {(k[0],) + tuple(RT.norm_area(x) for x in list(n["names"]) + [""] * (3 - len(n["names"]))): k for k, n in nodes.items()}
        for key, rows in RT.by_area(db, election).items():
            k = byname.get(key[1:])
            if not k:
                continue
            for s in RT.figure_sets(RT.current(rows)[0]):
                kinds = {r["source_kind"] for r in s["rows"]}
                how, rank = ("official", 0) if kinds & set(RT.OFFICIAL) else ("heard", 2) if kinds & set(HEARD) else ("reported", 3)
                v = {OFFICIAL_ROWS.get(m, m.replace("votes for ", "").upper()): x for m, x in s["totals"].items()}
                out.setdefault(k, []).append({"how": how, "rank": rank, "values": v, "at": min(r["added_at"] for r in s["rows"]), "copies": len(RT.origins(s["rows"])), "_who": set(),
                                              "text": [r["source_sha256"] for r in s["rows"]], "sources": sorted({r["host"] for r in s["rows"] if r["source_kind"] not in ("party", "observer")}), "reads": []})
    for k, fs in out.items():
        for f in list(fs):
            if f["how"] == "heard":
                f["key"] = "heard:%s:%s:%s" % (election, nodes[k]["code"], hashlib.sha256(canon(f["values"])).hexdigest()[:16])
                said = heard_answer(db, f["key"])
                parties = [v for r, v in f["values"].items() if r not in OFFICIAL_ROWS.values()]
                f["checked"] = said == "yes" or f["copies"] >= 2 or bool(parties and f["values"].get(VALID) == sum(parties))
                if said == "no":
                    fs.remove(f)                                   # a person listened: this is not what was said
        fs.sort(key=lambda f: (f["rank"], f["at"]))
        for f in fs:
            who = f.pop("_who")
            f["rival_agents"] = len({p for c, p in who if c == "party_agent" and p}) >= 2       # which parties is never said
    return out


def heard_answer(db, key):
    try:
        r = db.execute("SELECT answer FROM hq_answers WHERE key=? ORDER BY id DESC LIMIT 1", ("announcement:" + key,)).fetchone()
    except Exception:                                             # nobody has been asked anything yet
        return None
    return r[0] if r else None


def recording_of(db, texts):
    for t in texts:
        try:
            r = db.execute("SELECT recording_sha256 FROM bl_found WHERE text_sha256=? AND recording_sha256!=''", (t,)).fetchone()
        except Exception:
            return ""
        if r:
            return r[0]
    return ""


def against(value, lo, hi):
    v_lo, v_hi = addup.parse(value)
    if v_hi is not None and v_hi < lo:
        return BREAKS
    if hi is not None and v_lo > hi:
        return BREAKS
    return FITS if hi is not None and lo == hi == v_lo == v_hi else WAITS


def step(d, db, env, key, nodes, sheets, areas, figs, gate, cap):
    """One area: its best figure against the polling unit sheets under it and against the figures of the step just below."""
    n, fs = nodes[key], figs.get(key) or []
    held = [u for u in n["units"] if u in sheets]
    out = {"level": key[0], "code": n["code"], "area": ", ".join(reversed(n["names"])) or "Nigeria", "units": len(n["units"]), "sheets": len(held),
           "sheets_from_photos": sum(1 for u in held if sheets[u]["from"] != "INEC upload"), "status": NONE, "rows": [], "how": None}
    if not fs:
        return out
    f = fs[0]
    out.update(how=f["how"], copies=f["copies"], rival_agents=f["rival_agents"], sources=f["sources"], obtained_at=f["at"],
               other_figures=sum(1 for g in fs[1:] if any(g["values"].get(r) is not None and g["values"][r] != v for r, v in f["values"].items())))
    kids = [(k, figs[k][0]) for k in n["children"] if figs.get(k)] if key[0] != "ward" else []
    worst, unheard = [], []
    for row, v in sorted(f["values"].items(), key=lambda x: (x[0] in OFFICIAL_ROWS.values(), x[0] != VALID, x[0])):
        checks = []
        if held:
            lo, hi, used, left = total(n["units"], sheets, areas, row)
            if used:
                got = against(v, lo, hi)
                if got == BREAKS and gate:
                    ok, why = (True, "") if not f["reads"] else A.confirm(d, db, env, f["reads"][0]["sha"], {row: v}, f["reads"][0]["models"])
                    skip = None
                    if ok:
                        skip, why = COL.confirm_area(d, db, env, {u: sheets[u]["reads"] for u in held}, n["units"], row, cap)
                    if skip is None:
                        got = CHECKING
                    elif skip:
                        lo, hi, used, left = total(n["units"], sheets, areas, row, skip)
                        got = against(v, lo, hi)
                checks.append({"below": "unit", "least": lo, "most": hi, "used": used, "of": len(n["units"]), "status": got})
        vals = [(k, g["values"].get(row)) for k, g in kids]
        have = [(k, x) for k, x in vals if x is not None]
        if have:
            rg = [addup.parse(x) for _, x in have]
            full = len(have) == len(n["children"])
            lo, hi = sum(a for a, _ in rg), sum(b for _, b in rg) if full and all(b is not None for _, b in rg) else None
            got = against(v, lo, hi)
            if got == BREAKS and gate:                             # the photographed sheets on both sides are re-read before anything is called out
                for r, x in [(f["reads"][0], v)] * bool(f["reads"]) + [(figs[k][0]["reads"][0], x) for k, x in have if figs[k][0]["reads"]]:
                    if not A.confirm(d, db, env, r["sha"], {row: x}, r["models"])[0]:
                        got = CHECKING
                        break
            checks.append({"below": nodes_level(n["children"][0]), "least": lo, "most": hi, "used": len(have), "of": len(n["children"]), "status": got})
        st = next((x for x in (BREAKS, CHECKING) if any(c["status"] == x for c in checks)), None) or (FITS if checks and all(c["status"] == FITS for c in checks) else WAITS)
        if st == BREAKS and f["how"] == "heard" and not f["checked"]:
            st = CHECKING                                          # a machine may have misheard it: a person listens first
            unheard.append(row)
        worst.append(st)
        out["rows"].append({"row": row, "figure": v, "status": st, "checks": checks})
    if unheard and gate:
        import human_queue as HQ
        c = next(c for r in out["rows"] if r["row"] == unheard[0] for c in r["checks"] if c["status"] == BREAKS)
        HQ.send(db, "announcement", "%s: heard as %s." % (out["area"], ", ".join("%s %s" % (r, A.fmt(v)) for r, v in f["values"].items())),
                "The %s figure does not fit the sheets under it (they give %s). The machine may have misheard it: listen to the recording." % (unheard[0], A.fmt(c["least"]) if c["least"] == c["most"] else "at least " + A.fmt(c["least"])),
                key=f["key"], place=out["area"], sha256=recording_of(db, f["text"]), url="")
    out["status"] = next((x for x in (BREAKS, CHECKING, WAITS, FITS) if x in worst), WAITS)
    return out


def nodes_level(k):
    return k[0]


def say(s):
    """One plain sentence for a step."""
    if s["status"] == NONE:
        return "Nobody has shown this figure yet."
    lead = {"sheet": "The sheet shows", "official": "The official copy shows", "inec": "INEC's total is", "heard": "The announced figure, from a recording, is", "reported": "Reported, not verified:"}[s["how"]]
    rows = [r for r in s["rows"] if r["status"] == s["status"]] or s["rows"]
    r = rows[0]
    c = next((c for c in r["checks"] if c["status"] == r["status"]), None)
    if not c:
        return "%s %s for %s. There is nothing below it to check it against yet." % (lead, A.fmt(r["figure"]), r["row"].lower() if r["row"] == VALID else r["row"])
    what = "%d of %d %s" % (c["used"], c["of"], {"unit": "polling unit sheets", "ward": "ward figures", "lga": "local government figures", "state": "state figures"}[c["below"]])
    sums = "add up to %s" % A.fmt(c["least"]) if c["most"] == c["least"] else "add up to at least %s%s" % (A.fmt(c["least"]), "" if c["most"] is None else " and allow at most %s" % A.fmt(c["most"]))
    more = " %d more line%s of the sheet %s not fit either." % (len(rows) - 1, "" if len(rows) == 2 else "s", "does" if len(rows) == 2 else "do") if len(rows) > 1 and s["status"] == BREAKS else ""
    return "%s %s for %s; %s %s.%s" % (lead, A.fmt(r["figure"]), r["row"].lower() if r["row"] == VALID else r["row"], what, sums, more)


# ------------------------------------------------------------------ sealed sums
def canon(o):
    return json.dumps(o, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def leaf(salt, payload):
    return hashlib.sha256(bytes.fromhex(salt) + canon(payload)).hexdigest()


def batch_id(leaves):
    return hashlib.sha256("\n".join(sorted(leaves)).encode()).hexdigest()


def ward_sum(node, sheets, areas, election):
    """The arithmetic for one ward: which sheets, which are missing, and the sum of what was clearly read on each."""
    held = [u for u in node["units"] if u in sheets]
    rows = sorted({r for u in held for x in sheets[u]["reads"] for r, v in x["values"].items() if v is not None})
    sums = {}
    for row in rows:
        lo, hi, used, left = total(held, sheets, areas, row)
        if used:
            sums[row] = {"sum": lo, "sheets_clear": len(held) - len(left), "exact": not left}
    return {"what": "arithmetic on the sheets listed here; not a result", "election": election, "ward": node["code"], "area": ", ".join(reversed(node["names"])), "sums": sums,
            "sheets_used": [[u, sorted({x["sha"][:16] for x in sheets[u]["reads"]}), sheets[u]["from"]] for u in held],
            "sheets_missing": [u for u in node["units"] if u not in sheets], "units_in_list": len(node["units"])}


def seal(d, db, election, nodes, sheets, areas, figs, now=None):
    """Fixes the sum of every ward that has sheets and no ward figure yet, when it is new or has changed. One public line per batch."""
    ensure(db)
    last = {r[0]: r[1] for r in db.execute("SELECT area, digest FROM ls_seals WHERE election=? AND id IN (SELECT MAX(id) FROM ls_seals WHERE election=? GROUP BY area)", (election, election))}
    new = []
    for k, n in sorted(nodes.items()):
        if k[0] != "ward" or figs.get(k) or not any(u in sheets for u in n["units"]):
            continue
        p = ward_sum(n, sheets, areas, election)
        if not p["sums"]:
            continue
        dg = hashlib.sha256(canon(p)).hexdigest()
        if last.get(n["code"]) != dg:
            salt = secrets.token_hex(16)
            new.append((n["code"], leaf(salt, p), salt, dg, p))
    if not new:
        return None
    b, at = batch_id([x[1] for x in new]), now or inv.now()
    n_sheets = sum(len(x[4]["sheets_used"]) for x in new)
    db.execute("INSERT INTO ls_batches VALUES(?,?,?,?,?)", (b, election, at, len(new), n_sheets))
    db.executemany("INSERT INTO ls_seals(batch,election,area,at,leaf,salt,digest,payload) VALUES(?,?,?,?,?,?,?,?)", [(b, election, c, at, l, s, dg, canon(p).decode()) for c, l, s, dg, p in new])
    A.publish(db, d, "ladder", "seal:" + b, "sealed_sums",
              "Sealed sums (%s): the arithmetic of %d ward(s) on %d polling unit sheet(s) was fixed before any total for those wards reached CivicLens. Batch fingerprint %s. "
              "The sums can be opened and recomputed by anyone. Arithmetic on named sheets, not a result; %s." % (election, len(new), n_sheets, b, A.NOT_CAUSE))
    return b


def write_batches(d, db, election, gate):
    """Fingerprints always; the sums themselves only once the reading test is passed. A file already open is not written again."""
    od = os.path.join(d, "public", "agents", "sealed")
    n = 0
    for b, at in db.execute("SELECT batch, at FROM ls_batches WHERE election=?", (election,)).fetchall():
        p = os.path.join(od, b[:32] + ".json")
        if os.path.exists(p):
            if not gate:
                continue
            with open(p, encoding="utf-8") as fh:
                if json.load(fh).get("open"):
                    continue
        rows = db.execute("SELECT area, leaf, salt, payload FROM ls_seals WHERE batch=? ORDER BY area", (b,)).fetchall()
        A.write_public(d, "sealed/%s.json" % b[:32], {"batch": b, "election": election, "sealed_at": at, "open": gate, "how_to_check": "python ladder.py verify THIS_FILE; the batch fingerprint must be in the public history",
                                                      "wards": [dict({"ward": r[0], "leaf": r[1]}, **({"salt": r[2], "sum": json.loads(r[3])} if gate else {})) for r in rows]})
        n += 1
    return n


def verify_batch(j):
    """Problems found in a batch file; an empty list means every opened sum matches its fingerprint and the fingerprints give the batch's."""
    bad = ["the ward fingerprints do not give the batch fingerprint"] if batch_id([w["leaf"] for w in j["wards"]]) != j["batch"] else []
    return bad + ["ward %s: the sum does not match its fingerprint" % w["ward"] for w in j["wards"] if "sum" in w and leaf(w["salt"], w["sum"]) != w["leaf"]]


def sealed_before(db, election, code, at):
    r = db.execute("SELECT at, batch, payload FROM ls_seals WHERE election=? AND area=? AND at<=? ORDER BY id DESC LIMIT 1", (election, code, at or "9")).fetchone()
    if not r:
        return None
    p = json.loads(r[2])
    return {"sealed_at": r[0], "batch": r[1], "sheets": len(p["sheets_used"]), "units": p["units_in_list"], "sums": {k: v["sum"] for k, v in p["sums"].items()}}


# ------------------------------------------------------------------ the agent
def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-") or "x"


def elections(d, db):
    els = set((A.config(d).get("capture") or {}).get("elections") or {})
    for q in ("SELECT DISTINCT election FROM machine_tally_latest", "SELECT DISTINCT election FROM pu_snapshots", "SELECT DISTINCT election FROM ai_form_reads_latest"):
        try:
            els |= {r[0] for r in db.execute(q) if r[0]}
        except Exception:
            pass
    return sorted(els)


def ladder(d, db, env, force=False):
    import lean
    c = A.acfg(d, "ladder")
    if not force and time.time() - LAST.get(d, 0) < float(c.get("every_seconds", 300)):
        return {"skipped": "not due"}
    LAST[d] = time.time()
    ensure(db)
    gate, res = A.gate_ok(d), {}
    for el in elections(d, db):
        areas = COL.unit_areas(db, el)
        sheets = unit_sheets(db, el)
        if not areas:
            continue
        for u in sheets:
            areas.setdefault(u, ("", "", "", None))
        areas = {u: a for u, a in areas.items() if a[0]}           # a sheet for a unit that is not in the list cannot be placed on the ladder; the gaps agent lists it
        nodes = tree(areas)
        figs = figures(db, el, nodes)
        if not sheets and not figs:
            continue
        batch = seal(d, db, el, nodes, sheets, areas, figs)
        write_batches(d, db, el, gate)
        steps = {k: step(d, db, env, k, nodes, sheets, areas, figs, gate, int(c.get("confirm_limit", 400))) for k in nodes}
        for k, s in steps.items():
            if k[0] == "ward":
                s["sealed"] = sealed_before(db, el, s["code"], s.get("obtained_at"))
            s["say"] = say(s)
        changes = lean.collect(db, el, sheets, steps, nodes, areas)
        out = summary(el, nodes, steps, gate)
        out["who_gains"] = lean.table(changes) if gate else None
        out["last_batch"] = (db.execute("SELECT batch, at, wards FROM ls_batches WHERE election=? ORDER BY rowid DESC LIMIT 1", (el,)).fetchone() or [None])[0]
        A.write_public(d, "ladder_%s.json" % slug(el), out)
        for k in nodes:
            if k[0] == "state":
                rows = [steps[x] for x in nodes if x[0] != "national" and x[1] == k[1]]
                A.write_public(d, "ladder/%s_%s.json" % (slug(el), slug(k[1])), {"election": el, "state": nodes[k]["names"][0], "steps": [public(s, gate) for s in sorted(rows, key=lambda s: (s["code"], s["level"]))]})
        if gate:
            lean.report(d, db, el, out["who_gains"])
        res[el] = {"breaks": len(out["breaks"]), "sealed": 1 if batch else 0}
    return res


def public(s, gate):
    """What may be shown. Before the reading test is passed: how much is held, never a figure read from a sheet."""
    keep = ("level", "code", "area", "units", "sheets", "sheets_from_photos", "how", "copies", "rival_agents", "sources", "obtained_at", "other_figures")
    o = {k: s[k] for k in keep if k in s}
    if gate:
        o.update(status=s["status"], say=s["say"], rows=s["rows"])
        if s.get("sealed"):
            o["sealed"] = s["sealed"]
    else:
        o.update(status=NONE if s["status"] == NONE else "held until the reading test is passed", say="")
        if s.get("sealed"):
            o["sealed"] = {k: s["sealed"][k] for k in ("sealed_at", "batch", "sheets", "units")}
    return o


def summary(el, nodes, steps, gate):
    levels = {}
    for lv in LEVELS:
        xs = [steps[k] for k in nodes if k[0] == lv]
        levels[lv] = {"areas": len(xs), "figure_obtained": sum(1 for s in xs if s["status"] != NONE), "not_obtained": sum(1 for s in xs if s["status"] == NONE)}
        if gate:
            levels[lv].update({FITS: sum(1 for s in xs if s["status"] == FITS), BREAKS: sum(1 for s in xs if s["status"] == BREAKS), WAITS: sum(1 for s in xs if s["status"] in (WAITS, CHECKING))})
    first, broken = [], {}
    if gate:
        for lv in LEVELS:                                          # lowest step first: a break higher up is listed as the first one only where nothing under it breaks
            for k in sorted(x for x in nodes if x[0] == lv):
                under = any(broken.get(c) for c in nodes[k]["children"])
                here = steps[k]["status"] == BREAKS
                broken[k] = under or here
                if here:
                    first.append(dict(public(steps[k], gate), first=not under))
    states = []
    for k in sorted(x for x in nodes if x[0] == "state"):
        w = [steps[x] for x in nodes if x[0] == "ward" and x[1] == k[1]]
        states.append(dict({"state": nodes[k]["names"][0], "file": slug(k[1]), "wards": len(w), "ward_figures": sum(1 for s in w if s["status"] != NONE), "no_ward_figure": sum(1 for s in w if s["status"] == NONE),
                            "units": steps[k]["units"], "sheets": steps[k]["sheets"]}, **({"breaks": sum(1 for s in w if s["status"] == BREAKS)} if gate else {})))
    return {"generated_at": inv.now(), "election": el, "reading_test_passed": gate, "levels": levels, "breaks": first[:1000], "states": states, "slug": slug(el),
            "note": "Sums of the sheets CivicLens holds, beside the figures obtained for each area. A figure that was not obtained means nobody could show it here; it does not show that anything is wrong."}


# ------------------------------------------------------------------ the page
E = html.escape
COLOUR = {FITS: "#14532d", BREAKS: "#b42318", WAITS: "#6b5b00", CHECKING: "#6b5b00", NONE: "#5b665f"}


def _load(d, name):
    try:
        with open(os.path.join(d, "public", "agents", name), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _badge(st):
    return "<b style='color:%s'>%s</b>" % (COLOUR.get(st, "#5b665f"), E(st[:1].upper() + st[1:]))


def _seal_line(s):
    z = s.get("sealed")
    if not z:
        return ""
    return "<div class=m>Our sum was sealed on %s with %d of %d sheets, %s <a href='/public/agents/sealed/%s.json'>Proof</a></div>" % (
        E(z["sealed_at"][:16].replace("T", " ")), z["sheets"], z["units"], "before this ward's figure reached us." if s.get("how") else "and waits for this ward's figure.", E(z["batch"][:32]))


def _how(s):
    if not s.get("how"):
        return "Nobody has shown it"
    t = {"sheet": "Photo of the sheet", "official": "Official copy", "inec": "INEC", "heard": "Recording of the announcement", "reported": "Reported, not verified"}[s["how"]]
    if s["how"] == "sheet" and s.get("copies", 1) > 1:
        t += ", %d matching copies%s" % (s["copies"], " including agents of rival parties" if s.get("rival_agents") else "")
    if s["how"] in ("heard", "reported") and s.get("sources"):
        t += " (%s)" % ", ".join(s["sources"][:3])
    return t


def _table(steps):
    css = ("<style>@media(max-width:640px){.lad tr:first-child{display:none}.lad,.lad tbody,.lad tr,.lad td{display:block;border:0;padding:1px 0}.lad tr{border:1px solid #d7ddd9;border-radius:8px;padding:10px;margin:0 0 10px}"
           ".lad td[data-l]:before{content:attr(data-l) ': ';color:#5b665f}}</style>")
    return css + "<table class=lad><tr><th>Area</th><th>Sheets held</th><th>Where the figure came from</th><th>Does it add up?</th></tr>%s</table>" % "".join(
        "<tr><td>%s<div class=m>%s %s</div></td><td data-l='Polling unit sheets held'>%d of %d</td><td data-l='Where the figure came from'>%s%s</td><td>%s<div>%s</div>%s</td></tr>" % (
            E(s["area"]), E(WORD[s["level"]]), E(s["code"]), s["sheets"], s["units"], E(_how(s)), "<div class=m>Another source gives a different figure.</div>" if s.get("other_figures") else "",
            _badge(s["status"]), E(s.get("say") or ""), _seal_line(s)) for s in steps)


def page(d, election="", state="", lga=""):
    import unitpage as UP
    names = (A.config(d).get("capture") or {}).get("elections") or {}
    have = {slug(k): v for k, v in names.items()}
    ad = os.path.join(d, "public", "agents")
    files = sorted(f[7:-5] for f in os.listdir(ad) if f.startswith("ladder_") and f.endswith(".json")) if os.path.isdir(ad) else []
    out = ["<h1>The collation ladder</h1><p>INEC does not put the ward, local government and state sheets online. This page puts every figure we could get beside the sum of the sheets under it, "
           "and shows the first step where they stop adding up.</p>"]
    el = slug(election) if election and slug(election) in files else (files[0] if files else "")
    if not el:
        return UP._wrap("The collation ladder", "".join(out) + "<p>Nothing to show yet. It fills up from polling day, as result sheets come in.</p>"
                        "<p>Were you at a collation centre? <a href='/capture?form=EC8B'>Send a photo of the ward sheet</a>.</p>")
    if len(files) > 1:
        out.append("<p>%s</p>" % " &middot; ".join(("<b>%s</b>" if f == el else "<a href='/ladder?e=" + E(f) + "'>%s</a>") % E(have.get(f, f)) for f in files))
    j = _load(d, "ladder_%s.json" % el) or {}
    gate = j.get("reading_test_passed")
    out.append("<h2>%s</h2>" % E(have.get(el, j.get("election") or el)))
    if not gate:
        out.append("<p><b>Figures are not shown yet.</b> The machine that reads the sheets has not passed its reading test. Until then this page shows only how much is held.</p>")
    if state:
        s = _load(d, "ladder/%s_%s.json" % (el, slug(state)))
        out.append("<p><a href='/ladder?e=%s'>All states</a></p>" % E(el))
        if not s:
            return UP._wrap("The collation ladder", "".join(out) + "<p>No such state.</p>")
        steps = s["steps"]
        top = [x for x in steps if x["level"] in ("state", "lga")]
        if lga:
            steps = [x for x in steps if x["code"] == lga or x["code"].startswith(lga + "/")]
            out.append("<p><a href='/ladder?e=%s&amp;s=%s'>%s</a></p>" % (E(el), E(urllib.parse.quote(slug(state))), E(s["state"])))
        else:
            out.append("<h2>%s</h2><p>Choose a local government to see its wards: %s</p>" % (E(s["state"]), ", ".join("<a href='/ladder?e=%s&amp;s=%s&amp;l=%s'>%s</a>" % (
                E(el), E(urllib.parse.quote(slug(state))), E(x["code"]), E(x["area"].split(",")[0])) for x in top if x["level"] == "lga")))
            steps = top
        return UP._wrap("The collation ladder", "".join(out) + _table(steps))
    lv = j.get("levels") or {}
    out.append("<table><tr><th>Step</th><th>Figures obtained</th>%s<th>Nobody could show</th></tr>%s</table>" % ("<th>Add up</th><th>Do not add up</th><th>Cannot be checked yet</th>" if gate else "", "".join(
        "<tr><td>%s</td><td>%s of %s</td>%s<td>%s</td></tr>" % (E(WORD[k].capitalize()), A.fmt(lv[k]["figure_obtained"]), A.fmt(lv[k]["areas"]),
            "<td>%s</td><td>%s</td><td>%s</td>" % tuple(A.fmt(lv[k][x]) for x in (FITS, BREAKS, WAITS)) if gate else "", A.fmt(lv[k]["not_obtained"])) for k in LEVELS if k in lv)))
    if gate:
        first = [b for b in j["breaks"] if b["first"]]
        out.append("<h2>First step that does not add up: %d place(s)</h2>" % len(first))
        out.append(_table(first[:100]) if first else "<p>None in what is held so far.</p>")
        out.append(gains(j.get("who_gains")))
    out.append("<h2>By state</h2><table><tr><th>State</th><th>Polling unit sheets</th><th>Ward figures obtained</th><th>Wards where nobody could show the figure</th></tr>%s</table>" % "".join(
        "<tr><td><a href='/ladder?e=%s&amp;s=%s'>%s</a></td><td>%s of %s</td><td>%s of %s</td><td>%s</td></tr>" % (E(el), E(x["file"]), E(x["state"]), A.fmt(x["sheets"]), A.fmt(x["units"]), A.fmt(x["ward_figures"]), A.fmt(x["wards"]), A.fmt(x["no_ward_figure"]))
        for x in j.get("states") or []))
    out.append("<p>Were you at a collation centre? <a href='/capture?form=EC8B'>Send a photo of the ward sheet</a>. If you cannot photograph it, a recording of the announcement helps too.</p>"
               "<p class=m>%s Updated %s UTC.</p>" % (E(j.get("note") or ""), E((j.get("generated_at") or "")[:16].replace("T", " "))))
    return UP._wrap("The collation ladder", "".join(out))


def gains(w):
    if not w or not w.get("changes"):
        return "<h2>Do the changes favour anyone?</h2><p>No changed sheet has been found so far.</p>"
    rows = "".join("<tr><td>%s</td><td>%d</td><td>%d</td><td>%s</td><td>%s</td></tr>" % (E(p["party"]), p["up"], p["down"], ("+" if p["net"] > 0 else "") + A.fmt(p["net"]), E(p["reading"])) for p in w["parties"])
    return ("<h2>Do the changes favour anyone?</h2><p>%s</p><table><tr><th>Party</th><th>Times its figure went up</th><th>Times it went down</th><th>Net votes</th><th>What that means</th></tr>%s</table>"
            "<p class=m>%s</p>" % (E(w["say"]), rows, E(w["method"])))


def main(argv=None):
    a = argv if argv is not None else sys.argv[1:]
    if len(a) == 2 and a[0] == "verify":
        with open(a[1], encoding="utf-8") as fh:
            j = json.load(fh)
        bad = verify_batch(j)
        print("\n".join(bad) if bad else "%d ward sum(s) match their fingerprints. Batch %s" % (len(j["wards"]), j["batch"]) + ("" if j.get("open") else " (still sealed: only the fingerprints were checked)"))
        return 1 if bad else 0
    if len(a) == 2 and a[0] == "run":
        db = A.open_db(a[1])
        print(json.dumps(ladder(a[1], db, os.environ, force=True), indent=1)); db.commit(); db.close()
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
