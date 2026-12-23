#!/usr/bin/env python3
"""CivicLens structured election record: historical baselines, ingested once, compared by key (never by text), investigated on their own.

    python election_data.py ingest DIR ARCHIVE_ROOT     read the historical archive's data files into DIR/elections.db (safe to repeat; nothing is overwritten)
    python election_data.py analyse DIR                 run the five investigations on what is stored
    python election_data.py show DIR                    what is stored and what was found

What is stored (DIR/elections.db, every table write-once)
  ed_sources   one row per source file: category, file name, SHA-256, size, note. Categories keep apart: official_statistical (NBS reproduction of INEC tables), independent_research
               (Nigeria 2.0, CCIJ), secondary_grouped (Stears, minor parties grouped), secondary_compilation (historical compilation), directory (polling unit lists), observer.
  ed_obs       one observation = country, level (national, state, lga), state, lga, election type, year, metric, party, value, unit, quality, and the row it came from (file:line).
  ed_pu        one row per polling unit of the 2023 presidential election as reported by an independent research dataset: place, code, registered, accredited, four party tallies,
               sheet condition flags, and whether that project validated, flagged or could not find the result sheet. Public polling-unit forms only; no voter-level data.
  ed_pu_doc    a second, independent list of polling units with the condition of the result sheet image (CCIJ).
  ed_cases     one investigated question, with its structured key: kind, country, level, state, lga, ward, polling unit, election, year, metric, the two values and their two sources.
  ed_steps     what was done to each case, in order. Never edited.

The five investigations (each opens a case only when two figures are about the SAME place, election, year and metric)
  turnout_change       a state's total votes changing between elections far more than the other states, compared with how the country as a whole changed
  level_totals         polling units added up to an LGA, LGAs to a state, states to the country, against the figure published at that level
  arithmetic           figures that cannot all be true together on one form or in one table (party votes above accredited voters, accredited above registered, valid plus rejected not equal to total)
  sheets               result sheets that one index lists and another does not, and local areas with unusually many corrected, invalid or missing sheets
  dataset_vs_announced two independent datasets, or a dataset and an announced figure, giving different numbers for the same quantity

What a case means: two numbers that should agree do not, or a pattern is unusual compared with the rest. Sources here are secondary or research copies, so every case is a
candidate for checking against the original result sheet. None is a statement about cause. Missing is never read as zero. Grouped parties are never read as zero.
"""
import argparse
import csv
import hashlib
import io
import json
import math
import os
import re
import sqlite3
import sys
import zipfile

import investigator as inv

SCHEMA = """
CREATE TABLE IF NOT EXISTS ed_sources(source_id TEXT PRIMARY KEY, category TEXT, name TEXT, path TEXT, sha256 TEXT, bytes INTEGER, note TEXT, ingested_at TEXT);
CREATE TABLE IF NOT EXISTS ed_obs(id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT, country TEXT, level TEXT, state TEXT, lga TEXT, etype TEXT, year INTEGER, metric TEXT, party TEXT,
  value REAL, unit TEXT, quality TEXT, ref TEXT, UNIQUE(source_id, level, state, lga, etype, year, metric, party));
CREATE INDEX IF NOT EXISTS ed_obs_k ON ed_obs(etype, year, metric, level, state);
CREATE TABLE IF NOT EXISTS ed_pu(source_id TEXT, country TEXT, state TEXT, lga TEXT, ward TEXT, pu_code TEXT, pu_name TEXT, etype TEXT, year INTEGER, status TEXT,
  registered INTEGER, accredited INTEGER, apc INTEGER, lp INTEGER, pdp INTEGER, nnpp INTEGER, sheet_found INTEGER, stamped INTEGER, corrected INTEGER, invalid INTEGER, unclear INTEGER,
  unsigned INTEGER, ref TEXT, PRIMARY KEY(source_id, pu_code, pu_name, status));
CREATE INDEX IF NOT EXISTS ed_pu_k ON ed_pu(state, lga, pu_code);
CREATE TABLE IF NOT EXISTS ed_pu_doc(source_id TEXT, state TEXT, lga TEXT, ward TEXT, pu_code TEXT, pu_name TEXT, status TEXT, lat REAL, lng REAL, ref TEXT, PRIMARY KEY(source_id, pu_code, pu_name));
CREATE INDEX IF NOT EXISTS ed_pu_doc_k ON ed_pu_doc(pu_code);
CREATE TABLE IF NOT EXISTS ed_cases(id TEXT PRIMARY KEY, kind TEXT, opened_at TEXT, country TEXT, level TEXT, state TEXT, lga TEXT, ward TEXT, pu_code TEXT, etype TEXT, year INTEGER,
  period TEXT, metric TEXT, party TEXT, value_a REAL, value_b REAL, source_a TEXT, source_b TEXT, ref_a TEXT, ref_b TEXT, question TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS ed_steps(id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, at TEXT, step TEXT, status TEXT, text TEXT, data TEXT);
CREATE INDEX IF NOT EXISTS ed_steps_c ON ed_steps(case_id);
"""
WRITE_ONCE = ("ed_sources", "ed_obs", "ed_pu", "ed_pu_doc", "ed_cases", "ed_steps")
NOTE = "not a statement about cause"
STATES = ["ABIA", "ADAMAWA", "AKWA IBOM", "ANAMBRA", "BAUCHI", "BAYELSA", "BENUE", "BORNO", "CROSS RIVER", "DELTA", "EBONYI", "EDO", "EKITI", "ENUGU", "FCT", "GOMBE", "IMO", "JIGAWA",
          "KADUNA", "KANO", "KATSINA", "KEBBI", "KOGI", "KWARA", "LAGOS", "NASARAWA", "NIGER", "OGUN", "ONDO", "OSUN", "OYO", "PLATEAU", "RIVERS", "SOKOTO", "TARABA", "YOBE", "ZAMFARA"]
STATE_ALIAS = {"ABUJA": "FCT", "FCT ABUJA": "FCT", "ABUJA FCT": "FCT", "FEDERAL CAPITAL TERRITORY": "FCT", "FEDERAL CAPITAL TERRITORY FCT": "FCT", "ABUJA FEDERAL CAPITAL TERRITORY": "FCT", "FCT ABUJA": "FCT", "NASSARAWA": "NASARAWA", "AKWA-IBOM": "AKWA IBOM", "CROSS-RIVER": "CROSS RIVER"}
ETYPES = {"president": "president", "senate": "senate", "house_of_representatives": "house_of_representatives", "governor": "governor", "state_house_of_assembly": "state_house_of_assembly"}
PARTY_COLS = {"People's Democratic Party": "PDP", "All Progressives Congress": "APC", "New Nigeria People's Party": "NNPP", "Labour Party": "LP", "Other Parties": "OTHER_GROUPED"}
NG_LAT, NG_LNG = (4.0, 14.0), (2.6, 14.8)


# ------------------------------------------------------------------ small helpers
def now():
    return inv.now()


def canon_state(s):
    t = re.sub(r"^\s*\d+\s*[.)]\s*", "", str(s or ""))
    t = re.sub(r"[^A-Za-z ]", " ", t.replace("-", " ")).upper()
    t = re.sub(r"\s+", " ", t).strip()
    t = STATE_ALIAS.get(t, t)
    return t if t in STATES else ""


def canon_name(s):
    t = re.sub(r"[^A-Za-z0-9 ]", " ", str(s or "").replace("&", " AND ")).upper()
    t = re.sub(r"\b(LGA|LOCAL GOVERNMENT AREA|AREA COUNCIL)\b", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def canon_pu(s):
    p = [x for x in re.split(r"[^0-9]+", str(s or "")) if x != ""]
    return "-".join(x.zfill(3 if i == 3 else 2) for i, x in enumerate(p)) if len(p) >= 4 else ""


def to_int(s):
    """A whole number from a printed figure; (value, quality). 'repaired' when a separator typo was fixed (85.829 -> 85829, '8, 442' -> 8442). (None, 'unreadable') otherwise."""
    t = str(s if s is not None else "").strip()
    if t == "":
        return None, "missing"
    if re.fullmatch(r"-?\d+", t):
        return int(t), "as_printed"
    if re.fullmatch(r"\d{1,3}(,\d{3})+", t):
        return int(t.replace(",", "")), "as_printed"
    if re.fullmatch(r"\d{1,3}(\s*,\s*\d{3})+", t):
        return int(re.sub(r"[\s,]", "", t)), "repaired"
    if re.fullmatch(r"\d{1,3}(\.\d{3})+", t):
        return int(t.replace(".", "")), "repaired"
    return None, "unreadable"


def to_float(s):
    try:
        return float(str(s).replace(",", "").replace("%", "").strip())
    except ValueError:
        return None


def sha_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def open_db(d):
    db = sqlite3.connect(os.path.join(d, "elections.db"), timeout=60)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(SCHEMA)
    for t in WRITE_ONCE:
        db.executescript("CREATE TRIGGER IF NOT EXISTS %s_no_update BEFORE UPDATE ON %s BEGIN SELECT RAISE(ABORT,'%s is write-once'); END;"
                         "CREATE TRIGGER IF NOT EXISTS %s_no_delete BEFORE DELETE ON %s BEGIN SELECT RAISE(ABORT,'%s is write-once'); END;" % (t, t, t, t, t, t))
    return db


def add_source(db, sid, category, path, note="", root=None):
    full = os.path.join(root, path) if root else path
    sha = sha_file(full) if os.path.isfile(full) else ""
    db.execute("INSERT OR IGNORE INTO ed_sources VALUES(?,?,?,?,?,?,?,?)", (sid, category, os.path.basename(path), path, sha, os.path.getsize(full) if sha else 0, note, now()))


def obs(db, sid, level, state, etype, year, metric, value, unit, quality, ref, party="", lga="", country="NG"):
    db.execute("INSERT OR IGNORE INTO ed_obs(source_id,country,level,state,lga,etype,year,metric,party,value,unit,quality,ref) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (sid, country, level, state, lga, etype, year, metric, party, value, unit, quality, ref))


# ------------------------------------------------------------------ ingest: one function per file kind
def rows_of(path):
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as f:
        return list(csv.reader(f))


def ingest_nbs_2011(db, root):
    rel = "05_Ready_to_Import/2011_NBS_state_election_baseline.csv"
    add_source(db, "nbs2011", "official_statistical", rel, "NBS reproduction of INEC 2011 state tables (parsed). Compare transcription to the original pages; flags are candidates for reinspection.", root)
    n = 0
    for i, r in enumerate(csv.DictReader(open(os.path.join(root, rel), encoding="utf-8-sig")), 2):
        st, et = canon_state(r["state"]), ETYPES.get(r["office"])
        if not st or not et:
            continue
        ref = "%s:%d (pdf p.%s)" % (rel, i, r["pdf_page"])
        for m, k in (("registered", "registered"), ("valid", "valid"), ("rejected", "rejected"), ("total_cast", "reported_total")):
            v, q = to_int(r[k])
            if v is not None:
                obs(db, "nbs2011", "state", st, et, 2011, m, v, "votes" if m != "registered" else "voters", "official_statistical", ref)
                n += 1
        t = to_float(r["reported_turnout_pct"])
        if t is not None:
            obs(db, "nbs2011", "state", st, et, 2011, "turnout_pct", t, "percent", "official_statistical", ref)
    return n


def ingest_stears_maps(db, root):
    n = 0
    for y in (2015, 2019, 2023):
        rel = "03_Secondary_Datasets/Stears/nigeria-map-%d.csv" % y
        sid = "stears%d" % y
        add_source(db, sid, "secondary_grouped", rel, "Stears state results; minor parties are grouped (OTHER_GROUPED). A grouped or zero cell is not proof of no votes.", root)
        head = None
        for i, r in enumerate(rows_of(os.path.join(root, rel)), 1):
            if i == 1:
                head = r
                continue
            st = canon_state(r[0])
            if not st:
                continue
            for j, col in enumerate(head[2:], 2):
                v, q = to_int(r[j]) if j < len(r) else (None, "missing")
                if v is None or col not in PARTY_COLS:
                    continue
                obs(db, sid, "state", st, "president", y, "party_votes", v, "votes", "secondary_grouped" if col == "Other Parties" else "secondary", "%s:%d" % (rel, i), party=PARTY_COLS[col])
                n += 1
    return n


def ingest_eg(db, root):
    n = 0
    rel = "03_Secondary_Datasets/Electoral_Geography/2015_table_1.csv"
    add_source(db, "eg2015", "secondary_compilation", rel, "Electoral Geography table of 2015 presidential results by state (Total, Buhari, Jonathan).", root)
    for i, r in enumerate(rows_of(os.path.join(root, rel)), 1):
        st = canon_state(r[0]) if i > 1 else ""
        if not st:
            continue
        ref = "%s:%d" % (rel, i)
        for m, j, party in (("valid", 1, ""), ("party_votes", 2, "APC"), ("party_votes", 4, "PDP")):
            v, q = to_int(r[j]) if j < len(r) else (None, "missing")
            if v is not None:
                obs(db, "eg2015", "state", st, "president", 2015, m, v, "votes", "secondary", ref, party=party)
                n += 1
    rel = "03_Secondary_Datasets/Electoral_Geography/2011_table_1.csv"
    add_source(db, "eg2011", "secondary_compilation", rel, "Electoral Geography 2011 presidential vote shares by state (percent only).", root)
    head = None
    for i, r in enumerate(rows_of(os.path.join(root, rel)), 1):
        if i == 1:
            head = r
            continue
        st = canon_state(r[0])
        if not st:
            continue
        for j in range(1, min(len(r), len(head))):
            m = re.match(r"(\w+) \((\w+)\)", head[j])
            v = to_float(r[j])
            if m and v is not None:
                obs(db, "eg2011", "state", st, "president", 2011, "vote_share_pct", v, "percent", "secondary", "%s:%d" % (rel, i), party=m.group(2))
                n += 1
    return n


def ingest_national(db, root):
    n = 0
    rel = "03_Secondary_Datasets/Historical_presidential_national_1979_2019.csv"
    add_source(db, "natcomp", "secondary_compilation", rel, "Incomplete secondary compilation of national presidential results 1979 to 2019; 1993 annulled; not certified.", root)
    for i, r in enumerate(rows_of(os.path.join(root, rel)), 1):
        if i == 1 or len(r) < 6:
            continue
        v, q = to_int(r[3].replace(" ", ""))
        if v is None or not r[0].isdigit():
            continue
        obs(db, "natcomp", "national", "", "president", int(r[0]), "party_votes", v, "votes", "secondary", "%s:%d" % (rel, i), party=r[5].strip().upper() or r[1])
        n += 1
    rel = "03_Secondary_Datasets/Stears/nigeria-voter-metrics.csv"
    add_source(db, "voter_metrics", "secondary_compilation", rel, "Stears national registered voters and votes recorded (sources: INEC report, Wikipedia).", root)
    for i, r in enumerate(rows_of(os.path.join(root, rel)), 1):
        if i == 1 or not r or not r[0].isdigit():
            continue
        for m, j in (("registered", 1), ("total_cast", 3)):
            v, q = to_int(r[j])
            if v is not None:
                obs(db, "voter_metrics", "national", "", "president", int(r[0]), m, v, "voters" if m == "registered" else "votes", "secondary", "%s:%d" % (rel, i))
                n += 1
    return n


def ingest_ccij_lga(db, root):
    rel = "04_2023_Polling_Unit_Research/CCIJ/LGALevelResult.csv"
    add_source(db, "ccij_lga", "independent_research", rel, "CCIJ 2023 presidential LGA tallies (four parties) from the INEC response and its own work. Check the CCIJ method note.", root)
    n = bad = 0
    for i, r in enumerate(csv.DictReader(open(os.path.join(root, rel), encoding="utf-8-sig")), 2):
        st, lg = canon_state(r["State"]), canon_name(r["LGA"])
        if not st or not lg:
            continue
        for p in ("APC", "LP", "PDP", "NNPP"):
            v, q = to_int(r[p])
            if v is None:
                bad += 1
                continue
            obs(db, "ccij_lga", "lga", st, "president", 2023, "party_votes", v, "votes", "independent" if q == "as_printed" else "repaired", "%s:%d" % (rel, i), party=p, lga=lg)
            n += 1
    return n


def ingest_nigeria2(db, root):
    zp = os.path.join(root, "04_2023_Polling_Unit_Research/data-ng-election-2023.zip")
    add_source(db, "nigeria2", "independent_research", "04_2023_Polling_Unit_Research/data-ng-election-2023.zip",
               "Nigeria 2.0 crosscheck of 2023 presidential polling-unit sheets against IReV: validated by that project, not by CivicLens.", root)
    add_source(db, "nigeria2_announced", "independent_research", "04_2023_Polling_Unit_Research/data-ng-election-2023.zip",
               "Nigeria 2.0 copy of the presidential results as announced by INEC, by state (printed figures; separator typos repaired and marked).", root)
    z = zipfile.ZipFile(zp)
    n = 0
    for name in sorted(z.namelist()):
        m = re.search(r"2023_data/(.+)_(crosschecked|unsure|notfound)\.csv$", name)
        if not m:
            continue
        status = m.group(2)
        for i, r in enumerate(csv.DictReader(io.StringIO(z.read(name).decode("utf-8-sig", "replace"))), 2):
            st = canon_state(r["State"])
            code = canon_pu(r["PU-Code"])
            if not st:
                continue

            def num(k):
                v, q = to_int(r.get(k))
                return v

            def flag(k):
                v = str(r.get(k, "")).strip().upper()
                return 1 if v in ("TRUE", "1") else 0 if v in ("FALSE", "0") else None
            db.execute("INSERT OR IGNORE INTO ed_pu VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       ("nigeria2", "NG", st, canon_name(r["LGA"]), canon_name(r["Ward"]), code, r["PU-Name"].strip(), "president", 2023, status, num("Registered_Voters"), num("Accredited_Voters"),
                        num("APC") if status != "notfound" else None, num("LP") if status != "notfound" else None, num("PDP") if status != "notfound" else None, num("NNPP") if status != "notfound" else None,
                        flag("Results_Found"), flag("Result_Sheet_Stamped"), flag("Result_Sheet_Corrected"), flag("Result_Sheet_Invalid"), flag("Result_Sheet_Unclear"), flag("Result_Sheet_Unsigned"),
                        "%s:%d" % (os.path.basename(name), i)))
            n += 1
    ann = [x for x in z.namelist() if x.endswith("presidential-elections-results-inec-announced.csv")]
    k = 0
    if ann:
        head = None
        for i, r in enumerate(csv.reader(io.StringIO(z.read(ann[0]).decode("utf-8-sig", "replace"))), 1):
            if i == 1:
                head = r
                continue
            st = canon_state(r[0])
            if not st:
                continue
            for j, p in enumerate(head[1:], 1):
                v, q = to_int(r[j]) if j < len(r) else (None, "missing")
                if v is not None:
                    obs(db, "nigeria2_announced", "state", st, "president", 2023, "party_votes", v, "votes", "announced" if q == "as_printed" else "announced_repaired", "%s:%d" % (os.path.basename(ann[0]), i), party=p.strip().upper())
                    k += 1
    return n, k


def ingest_ccij_docs(db, root):
    rel = "04_2023_Polling_Unit_Research/CCIJ/AllPollingUnitsInfo.csv"
    add_source(db, "ccij_docs", "independent_research", rel, "CCIJ index of IReV result sheet images per polling unit with a status of the image (exists, blurred, not uploaded, wrong election...). No vote counts.", root)
    n = 0
    for i, r in enumerate(csv.DictReader(open(os.path.join(root, rel), encoding="utf-8-sig")), 2):
        st = canon_state(r["state_name"])
        if not st:
            continue
        db.execute("INSERT OR IGNORE INTO ed_pu_doc VALUES(?,?,?,?,?,?,?,?,?,?)", ("ccij_docs", st, canon_name(r["lga_name"]), canon_name(r["ward_name"]), canon_pu(r["polling_unit_code"]), r["unit_name"].strip(),
                                                                                      r["status"].strip(), to_float(r["lat"]), to_float(r["lng"]), "%s:%d" % (rel, i)))
        n += 1
    return n


def ingest_directory(db, root):
    rel = "03_Secondary_Datasets/Geography/Historical_polling_unit_directory.csv"
    add_source(db, "pu_directory", "directory", rel, "Polling unit directory (names, wards, LGAs, coordinates). Some coordinates fall outside Nigeria; the directory is not an INEC publication.", root)
    per_state, per_lga, off = {}, {}, 0
    for r in csv.DictReader(open(os.path.join(root, rel), encoding="utf-8-sig")):
        st = canon_state(r["state_name"])
        if not st:
            continue
        per_state[st] = per_state.get(st, 0) + 1
        k = (st, canon_name(r["local_government_name"]))
        per_lga[k] = per_lga.get(k, 0) + 1
        la, lo = to_float(r["location.latitude"]), to_float(r["location.longitude"])
        if la is not None and lo is not None and not (NG_LAT[0] <= la <= NG_LAT[1] and NG_LNG[0] <= lo <= NG_LNG[1]):
            off += 1
    for st, c in per_state.items():
        obs(db, "pu_directory", "state", st, "", 0, "polling_units", c, "units", "directory", rel)
    for (st, lg), c in per_lga.items():
        obs(db, "pu_directory", "lga", st, "", 0, "polling_units", c, "units", "directory", rel, lga=lg)
    obs(db, "pu_directory", "national", "", "", 0, "coordinates_outside_nigeria", off, "units", "directory", rel)
    return sum(per_state.values())


def register_inventory(db, root):
    p = os.path.join(root, "file_inventory.csv")
    n = 0
    if os.path.exists(p):
        for r in csv.DictReader(open(p, encoding="utf-8-sig")):
            cat = "observer" if "02_Observer" in r["path"] else "official_document_pending_transcription" if "01_Official" in r["path"] else "other"
            db.execute("INSERT OR IGNORE INTO ed_sources VALUES(?,?,?,?,?,?,?,?)", ("file:" + r["sha256"][:16], cat, os.path.basename(r["path"]), r["path"], r["sha256"], int(r["bytes"] or 0),
                                                                                    "Inventoried only: PDF pages need OCR and blind double transcription before any figure is used.", now()))
            n += 1
    return n


def derive_counts(db):
    """Polling unit counts per state from the two polling-unit lists, stored as observations so they can be compared like any other figure."""
    for st, c in db.execute("SELECT state, COUNT(*) FROM ed_pu WHERE source_id='nigeria2' GROUP BY state").fetchall():
        obs(db, "nigeria2", "state", st, "", 0, "polling_units", c, "units", "independent", "ed_pu count")
    for st, c in db.execute("SELECT state, COUNT(*) FROM ed_pu_doc GROUP BY state").fetchall():
        obs(db, "ccij_docs", "state", st, "", 0, "polling_units", c, "units", "independent", "ed_pu_doc count")


def ingest(d, root):
    os.makedirs(d, exist_ok=True)
    db = open_db(d)
    out = {}
    try:
        for name, fn in (("nbs2011", ingest_nbs_2011), ("stears", ingest_stears_maps), ("electoral_geography", ingest_eg), ("national", ingest_national), ("ccij_lga", ingest_ccij_lga),
                         ("nigeria2", ingest_nigeria2), ("ccij_docs", ingest_ccij_docs), ("pu_directory", ingest_directory)):
            out[name] = fn(db, root)
        derive_counts(db)
        out["inventory"] = register_inventory(db, root)
        db.commit()
        out["observations"] = db.execute("SELECT COUNT(*) FROM ed_obs").fetchone()[0]
        out["polling_units"] = db.execute("SELECT COUNT(*) FROM ed_pu").fetchone()[0]
        return out
    finally:
        db.close()


# ------------------------------------------------------------------ cases
def case_id(kind, *key):
    return kind + ":" + hashlib.sha256("|".join(str(k) for k in (kind,) + key).encode()).hexdigest()[:16]


def step(db, cid, name, status, text, data=None):
    db.execute("INSERT INTO ed_steps(case_id,at,step,status,text,data) VALUES(?,?,?,?,?,?)", (cid, now(), name, status, text, json.dumps(data or {}, default=str)))


def status_of(db, cid):
    r = db.execute("SELECT status FROM ed_steps WHERE case_id=? ORDER BY id DESC LIMIT 1", (cid,)).fetchone()
    return r[0] if r else None


def fmt(v):
    return ("{:,.0f}".format(v) if abs(v - round(v)) < 1e-9 else "{:,.2f}".format(v))


def open_case(db, kind, key, question, text, **f):
    """Inserts a case once. key identifies it; f holds the structured fields (country, level, state, lga, ward, pu_code, etype, year, period, metric, party, value_a, value_b, source_a, source_b, ref_a, ref_b, detail)."""
    cid = case_id(kind, *key)
    if db.execute("SELECT 1 FROM ed_cases WHERE id=?", (cid,)).fetchone():
        return None
    row = {k: f.get(k) for k in ("country", "level", "state", "lga", "ward", "pu_code", "etype", "year", "period", "metric", "party", "value_a", "value_b", "source_a", "source_b", "ref_a", "ref_b")}
    row["country"] = row["country"] or "NG"
    db.execute("INSERT INTO ed_cases VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (cid, kind, now(), row["country"], row["level"], row["state"], row["lga"], row["ward"], row["pu_code"], row["etype"], row["year"], row["period"], row["metric"], row["party"],
                row["value_a"], row["value_b"], row["source_a"], row["source_b"], row["ref_a"], row["ref_b"], question, json.dumps(f.get("detail") or {}, default=str)))
    step(db, cid, "connect", "open", text, f.get("detail"))
    return cid


def get(db, source, level, state, etype, year, metric, party="", lga=""):
    r = db.execute("SELECT value, ref FROM ed_obs WHERE source_id=? AND level=? AND state=? AND lga=? AND etype=? AND year=? AND metric=? AND party=?", (source, level, state, lga, etype, year, metric, party)).fetchone()
    return (r[0], r[1]) if r else (None, None)


def label(source):
    return {"stears2015": "Stears 2015", "stears2019": "Stears 2019", "stears2023": "Stears 2023", "eg2015": "Electoral Geography 2015", "nigeria2": "Nigeria 2.0 polling-unit data",
            "nigeria2_announced": "the announced figures copied by Nigeria 2.0", "ccij_lga": "CCIJ LGA tallies", "nbs2011": "NBS 2011 tables", "natcomp": "the national compilation",
            "voter_metrics": "Stears national voter metrics", "pu_directory": "the polling unit directory", "ccij_docs": "the CCIJ sheet index"}.get(source, source)


def where(state="", lga="", pu=""):
    return ", ".join(x for x in (("polling unit " + pu) if pu else "", (lga.title() + " LGA") if lga else "", sname(state) if state else "Nigeria") if x)


def sname(st):
    return "FCT" if st == "FCT" else st.title()


def etype_name(e):
    return {"president": "presidential", "senate": "Senate", "house_of_representatives": "House of Representatives", "governor": "governorship", "state_house_of_assembly": "State Assembly"}.get(e, e or "")


# ------------------------------------------------------------------ 5. dataset vs announced
def compare_pairs(db, a, b, level, etype, year, metric, kind="dataset_vs_announced", parties=None):
    n = 0
    q = "SELECT a.state, a.lga, a.party, a.value AS va, b.value AS vb, a.ref AS ra, b.ref AS rb FROM ed_obs a JOIN ed_obs b ON b.source_id=? AND b.level=a.level AND b.state=a.state AND b.lga=a.lga AND b.etype=a.etype AND b.year=a.year AND b.metric=a.metric AND b.party=a.party WHERE a.source_id=? AND a.level=? AND a.etype=? AND a.year=? AND a.metric=?"
    for r in db.execute(q, (b, a, level, etype, year, metric)).fetchall():
        if parties and r["party"] not in parties:
            continue
        if r["va"] == r["vb"]:
            continue
        diff = r["vb"] - r["va"]
        who = where(r["state"], r["lga"])
        party = (" for %s" % r["party"]) if r["party"] else ""
        what = ("polling units" if metric == "polling_units" else "%s %d" % (etype_name(etype), year))
        text = "%s lists %s%s in %s (%s), and %s lists %s (difference %s)." % (label(a), fmt(r["va"]), party, who, what, label(b), fmt(r["vb"]), fmt(diff))
        text = text[0].upper() + text[1:]
        if open_case(db, kind, (a, b, level, r["state"], r["lga"], etype, year, metric, r["party"]),
                     "Two sources give different %s%s for %s%s. Which matches the original records?" % (metric.replace("_", " "), party, who, (", %s %d" % (etype_name(etype), year)) if etype else ""), text,
                     country="NG", level=level, state=r["state"], lga=r["lga"], etype=etype, year=year, period=str(year), metric=metric, party=r["party"], value_a=r["va"], value_b=r["vb"],
                     source_a=a, source_b=b, ref_a=r["ra"], ref_b=r["rb"], detail={"difference": diff}):
            n += 1
    return n


def dataset_vs_announced(db):
    n = {}
    n["2023 state: Stears vs announced copy"] = compare_pairs(db, "stears2023", "nigeria2_announced", "state", "president", 2023, "party_votes")
    n["2015 state: Stears vs Electoral Geography (valid)"] = compare_pairs(db, "stears2015", "eg2015", "state", "president", 2015, "party_votes")
    # 2015 total: Stears has no total; compare the sum of its parties with the Electoral Geography total
    k = 0
    for st in STATES:
        s = db.execute("SELECT SUM(value), COUNT(*) FROM ed_obs WHERE source_id='stears2015' AND level='state' AND state=? AND metric='party_votes'", (st,)).fetchone()
        v, ref = get(db, "eg2015", "state", st, "president", 2015, "valid")
        if s[1] == 5 and v is not None and s[0] != v:
            if open_case(db, "dataset_vs_announced", ("sum2015", st), "Stears 2015 parties add up to a different total than the Electoral Geography total for %s. Which matches the sheets?" % sname(st),
                         "Stears 2015 party figures add up to %s in %s (presidential 2015); Electoral Geography lists a total of %s (difference %s)." % (fmt(s[0]), sname(st), fmt(v), fmt(v - s[0])),
                         level="state", state=st, etype="president", year=2015, period="2015", metric="valid", value_a=s[0], value_b=v, source_a="stears2015", source_b="eg2015", ref_a="sum of 5 party columns", ref_b=ref, detail={"difference": v - s[0]}):
                k += 1
    n["2015 state totals: Stears sum vs Electoral Geography"] = k
    # states added to the nation against the national compilation and the national votes recorded
    k = 0
    for y, (pa, pb) in {2015: ("APC", "APC"), 2019: ("APC", "APC")}.items():
        pass
    for y in (2015, 2019):
        for sp, np_ in (("APC", "APC"), ("PDP", "PDP")):
            s = db.execute("SELECT SUM(value), COUNT(*) FROM ed_obs WHERE source_id=? AND level='state' AND metric='party_votes' AND party=?", ("stears%d" % y, sp)).fetchone()
            nv, ref = get(db, "natcomp", "national", "", "president", y, "party_votes", np_)
            if nv is None or s[1] < len(STATES):
                continue
            if s[0] != nv:
                if open_case(db, "dataset_vs_announced", ("nat", y, sp), "States added up differ from the national figure for %s in %d. Which is right?" % (sp, y),
                             "Stears %d state figures for %s add up to %s (%d jurisdictions); the national compilation lists %s (difference %s)." % (y, sp, fmt(s[0]), s[1], fmt(nv), fmt(nv - s[0])),
                             level="national", etype="president", year=y, period=str(y), metric="party_votes", party=sp, value_a=s[0], value_b=nv, source_a="stears%d" % y, source_b="natcomp", ref_a="sum of %d states" % s[1], ref_b=ref, detail={"difference": nv - s[0], "states": s[1]}):
                    k += 1
    n["states added up vs national compilation"] = k
    k = 0
    for y in (2015, 2019, 2023):
        s = db.execute("SELECT SUM(value), COUNT(DISTINCT state) FROM ed_obs WHERE source_id=? AND level='state' AND metric='party_votes'", ("stears%d" % y,)).fetchone()
        cv, ref = get(db, "voter_metrics", "national", "", "president", y, "total_cast")
        if cv is not None and s[1] >= len(STATES) and s[0] > cv:
            if open_case(db, "dataset_vs_announced", ("cast", y), "Valid votes added up across states exceed the national votes recorded for %d. Which figure is wrong?" % y,
                         "Stears %d state figures add up to %s, which is more than the %s votes recorded nationally by %s (difference %s)." % (y, fmt(s[0]), fmt(cv), label("voter_metrics"), fmt(s[0] - cv)),
                         level="national", etype="president", year=y, period=str(y), metric="total_cast", value_a=s[0], value_b=cv, source_a="stears%d" % y, source_b="voter_metrics", ref_a="sum of %d states" % s[1], ref_b=ref, detail={"difference": cv - s[0]}):
                k += 1
    n["states added up above national votes recorded"] = k
    n["polling unit counts: Nigeria 2.0 vs directory"] = compare_pairs(db, "nigeria2", "pu_directory", "state", "", 0, "polling_units")
    n["polling unit counts: CCIJ sheet index vs directory"] = compare_pairs(db, "ccij_docs", "pu_directory", "state", "", 0, "polling_units")
    return n


# ------------------------------------------------------------------ 2. level totals
def level_totals(db):
    n = {"lga": 0, "state": 0, "unmatched_lgas": 0, "compared_lgas": 0}
    cover = {}
    for r in db.execute("SELECT state, lga, COUNT(*) AS n, SUM(status='crosschecked') AS ok FROM ed_pu WHERE source_id='nigeria2' GROUP BY state, lga"):
        cover[(r["state"], r["lga"])] = (r["n"], r["ok"] or 0)
    sums = {}
    for r in db.execute("SELECT state, lga, SUM(apc) a, SUM(lp) l, SUM(pdp) p, SUM(nnpp) n FROM ed_pu WHERE source_id='nigeria2' AND status='crosschecked' GROUP BY state, lga"):
        sums[(r["state"], r["lga"])] = {"APC": r["a"], "LP": r["l"], "PDP": r["p"], "NNPP": r["n"]}
    ccij = {}
    for r in db.execute("SELECT state, lga, party, value, ref FROM ed_obs WHERE source_id='ccij_lga' AND metric='party_votes'"):
        ccij.setdefault((r["state"], r["lga"]), {})[r["party"]] = (r["value"], r["ref"])
    for k, parties in ccij.items():
        if k not in sums:
            n["unmatched_lgas"] += 1
            continue
        n["compared_lgas"] += 1
        tot, ok = cover[k]
        for p, (v, ref) in parties.items():
            lo = sums[k][p] or 0
            full = ok == tot
            if lo > v or (full and lo != v):
                kind = "lower_exceeds_upper" if lo > v else "level_mismatch"
                txt = ("Polling units added up for %s in %s give %s votes (%d of %d sheets validated by Nigeria 2.0); %s lists %s for the LGA (difference %s)."
                       % (p, where(k[0], k[1]), fmt(lo), ok, tot, label("ccij_lga"), fmt(v), fmt(v - lo)))
                if open_case(db, "level_totals", (k[0], k[1], p), "Polling units added up exceed or differ from the LGA figure for %s in %s. Which is right?" % (p, where(k[0], k[1])), txt,
                             level="lga", state=k[0], lga=k[1], etype="president", year=2023, period="2023", metric="party_votes", party=p, value_a=lo, value_b=v, source_a="nigeria2", source_b="ccij_lga",
                             ref_a="sum of %d polling units" % ok, ref_b=ref, detail={"kind": kind, "difference": v - lo, "polling_units_validated": ok, "polling_units_indexed": tot, "complete": full}):
                    n["lga"] += 1
    # LGAs of a state added up against the state figures
    for src in ("stears2023", "nigeria2_announced"):
        for st in STATES:
            lg = db.execute("SELECT party, SUM(value) s, COUNT(DISTINCT lga) c FROM ed_obs WHERE source_id='ccij_lga' AND state=? AND metric='party_votes' GROUP BY party", (st,)).fetchall()
            known = {x[0] for x in db.execute("SELECT DISTINCT lga FROM ed_pu WHERE source_id='nigeria2' AND state=?", (st,))}
            for r in lg:
                v, ref = get(db, src, "state", st, "president", 2023, "party_votes", r["party"])
                if v is None or r["c"] < len(known) * 0.98:      # not all LGAs present: not comparable, no case
                    continue
                if r["s"] != v:
                    if open_case(db, "level_totals", ("state", src, st, r["party"]), "LGA figures added up differ from the state figure for %s in %s. Which is right?" % (r["party"], sname(st)),
                                 "CCIJ LGA tallies for %s add up to %s in %s (%d LGAs); %s lists %s for the state (difference %s)." % (r["party"], fmt(r["s"]), sname(st), r["c"], label(src), fmt(v), fmt(v - r["s"])),
                                 level="state", state=st, etype="president", year=2023, period="2023", metric="party_votes", party=r["party"], value_a=r["s"], value_b=v, source_a="ccij_lga", source_b=src,
                                 ref_a="sum of %d LGAs" % r["c"], ref_b=ref, detail={"difference": v - r["s"], "lgas": r["c"]}):
                        n["state"] += 1
    # polling units added up against the state figure: only a lower total that is larger than the upper one is a case
    for st in STATES:
        for p, col in (("APC", "apc"), ("LP", "lp"), ("PDP", "pdp"), ("NNPP", "nnpp")):
            s = db.execute("SELECT SUM(%s), COUNT(*) FROM ed_pu WHERE source_id='nigeria2' AND status='crosschecked' AND state=?" % col, (st,)).fetchone()
            v, ref = get(db, "nigeria2_announced", "state", st, "president", 2023, "party_votes", p)
            if v is not None and s[0] and s[0] > v:
                if open_case(db, "level_totals", ("pu_state", st, p), "Polling units added up exceed the announced state figure for %s in %s. Which is right?" % (p, sname(st)),
                             "Validated polling unit sheets add up to %s for %s in %s (%s sheets); the announced figure copied by Nigeria 2.0 is %s (difference %s)." % (fmt(s[0]), p, sname(st), fmt(s[1]), fmt(v), fmt(v - s[0])),
                             level="state", state=st, etype="president", year=2023, period="2023", metric="party_votes", party=p, value_a=s[0], value_b=v, source_a="nigeria2", source_b="nigeria2_announced",
                             ref_a="sum of %d polling units" % s[1], ref_b=ref, detail={"difference": v - s[0]}):
                    n["state"] += 1
    return n


# ------------------------------------------------------------------ 3. arithmetic
def arithmetic(db):
    n = {"nbs_total": 0, "nbs_turnout": 0, "pu_votes_above_accredited": 0, "pu_accredited_above_registered": 0, "pu_ignored_zero_rows": 0}
    for r in db.execute("SELECT v.state, v.etype, v.value AS valid, r.value AS rej, c.value AS cast, v.ref FROM ed_obs v JOIN ed_obs r ON r.source_id=v.source_id AND r.state=v.state AND r.etype=v.etype AND r.metric='rejected' "
                        "JOIN ed_obs c ON c.source_id=v.source_id AND c.state=v.state AND c.etype=v.etype AND c.metric='total_cast' WHERE v.source_id='nbs2011' AND v.metric='valid'"):
        if r["valid"] + r["rej"] != r["cast"]:
            if open_case(db, "arithmetic", ("nbs_total", r["state"], r["etype"]), "Valid plus rejected differs from the reported total in the 2011 %s table for %s. Is it the table or the transcription?" % (etype_name(r["etype"]), sname(r["state"])),
                         "In the NBS 2011 %s table for %s, valid votes %s plus rejected %s equal %s, but the reported total is %s (difference %s)." % (etype_name(r["etype"]), sname(r["state"]), fmt(r["valid"]), fmt(r["rej"]), fmt(r["valid"] + r["rej"]), fmt(r["cast"]), fmt(r["cast"] - r["valid"] - r["rej"])),
                         level="state", state=r["state"], etype=r["etype"], year=2011, period="2011", metric="total_cast", value_a=r["valid"] + r["rej"], value_b=r["cast"], source_a="nbs2011", source_b="nbs2011",
                         ref_a=r["ref"], ref_b=r["ref"], detail={"difference": r["cast"] - r["valid"] - r["rej"]}):
                n["nbs_total"] += 1
    for r in db.execute("SELECT c.state, c.etype, c.value AS cast, g.value AS reg, t.value AS pct, c.ref FROM ed_obs c JOIN ed_obs g ON g.source_id=c.source_id AND g.state=c.state AND g.etype=c.etype AND g.metric='registered' "
                        "JOIN ed_obs t ON t.source_id=c.source_id AND t.state=c.state AND t.etype=c.etype AND t.metric='turnout_pct' WHERE c.source_id='nbs2011' AND c.metric='total_cast'"):
        calc = 100.0 * r["cast"] / r["reg"] if r["reg"] else None
        if calc is not None and abs(calc - r["pct"]) > 0.05:
            if open_case(db, "arithmetic", ("nbs_turnout", r["state"], r["etype"]), "The turnout percentage in the 2011 %s table for %s does not match its own counts. Is it the table or the transcription?" % (etype_name(r["etype"]), sname(r["state"])),
                         "In the NBS 2011 %s table for %s, %s votes of %s registered is %.2f percent, but the table prints %.2f percent." % (etype_name(r["etype"]), sname(r["state"]), fmt(r["cast"]), fmt(r["reg"]), calc, r["pct"]),
                         level="state", state=r["state"], etype=r["etype"], year=2011, period="2011", metric="turnout_pct", value_a=round(calc, 4), value_b=r["pct"], source_a="nbs2011", source_b="nbs2011", ref_a=r["ref"], ref_b=r["ref"],
                         detail={"difference": r["pct"] - calc}):
                n["nbs_turnout"] += 1
    # polling units: four listed parties are only some of the parties, so their total can never exceed the accredited voters; accredited can never exceed registered
    for r in db.execute("SELECT * FROM ed_pu WHERE source_id='nigeria2' AND status IN ('crosschecked','unsure') AND accredited IS NOT NULL AND registered IS NOT NULL"):
        if not r["pu_code"]:
            continue
        if (r["accredited"] or 0) == 0 and (r["registered"] or 0) == 0:
            n["pu_ignored_zero_rows"] += 1
            continue
        tot = sum(x or 0 for x in (r["apc"], r["lp"], r["pdp"], r["nnpp"]))
        key = (r["pu_code"], r["pu_name"])
        if r["accredited"] and tot > r["accredited"]:
            if open_case(db, "arithmetic", ("pu_votes", r["state"], r["pu_code"], r["pu_name"]), "Party votes exceed accredited voters on the sheet of polling unit %s (%s). What does the original form show?" % (r["pu_code"], where(r["state"], r["lga"])),
                         "At polling unit %s (%s), the four listed parties' votes add up to %s but accredited voters are %s (difference %s). Other parties would only add to the votes." % (r["pu_code"], where(r["state"], r["lga"]), fmt(tot), fmt(r["accredited"]), fmt(tot - r["accredited"])),
                         level="pu", state=r["state"], lga=r["lga"], ward=r["ward"], pu_code=r["pu_code"], etype="president", year=2023, period="2023", metric="party_votes_vs_accredited", value_a=tot, value_b=r["accredited"],
                         source_a="nigeria2", source_b="nigeria2", ref_a=r["ref"], ref_b=r["ref"], detail={"status": r["status"], "pu_name": r["pu_name"], "difference": tot - r["accredited"], "key": key}):
                n["pu_votes_above_accredited"] += 1
        if r["registered"] and r["accredited"] and r["accredited"] > r["registered"]:
            if open_case(db, "arithmetic", ("pu_reg", r["state"], r["pu_code"], r["pu_name"]), "Accredited voters exceed registered voters at polling unit %s (%s). What does the original form show?" % (r["pu_code"], where(r["state"], r["lga"])),
                         "At polling unit %s (%s), accredited voters are %s but registered voters are %s (difference %s)." % (r["pu_code"], where(r["state"], r["lga"]), fmt(r["accredited"]), fmt(r["registered"]), fmt(r["accredited"] - r["registered"])),
                         level="pu", state=r["state"], lga=r["lga"], ward=r["ward"], pu_code=r["pu_code"], etype="president", year=2023, period="2023", metric="accredited_vs_registered", value_a=r["accredited"], value_b=r["registered"],
                         source_a="nigeria2", source_b="nigeria2", ref_a=r["ref"], ref_b=r["ref"], detail={"status": r["status"], "pu_name": r["pu_name"], "difference": r["accredited"] - r["registered"]}):
                n["pu_accredited_above_registered"] += 1
    return n


# ------------------------------------------------------------------ 1. turnout change (robust comparison with the other states)
def robust_z(values):
    xs = sorted(values)
    med = xs[len(xs) // 2] if len(xs) % 2 else (xs[len(xs) // 2 - 1] + xs[len(xs) // 2]) / 2
    dev = sorted(abs(x - med) for x in xs)
    mad = dev[len(dev) // 2] if len(dev) % 2 else (dev[len(dev) // 2 - 1] + dev[len(dev) // 2]) / 2
    scale = 1.4826 * mad if mad else None
    return med, scale


def turnout_change(db, threshold=3.5):
    n = {"state_change": 0, "state_turnout_2011": 0}
    totals = {}
    for y in (2015, 2019, 2023):
        for r in db.execute("SELECT state, SUM(value) s, COUNT(*) c FROM ed_obs WHERE source_id=? AND level='state' AND metric='party_votes' GROUP BY state", ("stears%d" % y,)):
            if r["c"] == 5:
                totals[(r["state"], y)] = r["s"]
    for y0, y1 in ((2015, 2019), (2019, 2023)):
        ch = {st: math.log(totals[(st, y1)] / totals[(st, y0)]) for st in STATES if totals.get((st, y0)) and totals.get((st, y1))}
        if len(ch) < len(STATES) - 2:
            continue
        med, scale = robust_z(list(ch.values()))
        if not scale:
            continue
        for st, c in ch.items():
            z = (c - med) / scale
            if abs(z) >= threshold:
                a, b = totals[(st, y0)], totals[(st, y1)]
                if open_case(db, "turnout_change", (st, y0, y1), "The number of valid votes in %s changed far more between %d and %d than in other states. Is that real, or a data problem?" % (sname(st), y0, y1),
                             "Valid votes in %s (presidential, Stears) went from %s in %d to %s in %d, a change of %+.1f percent; across the states the middle change was %+.1f percent, and this one is %.1f typical spreads away from it."
                             % (sname(st), fmt(a), y0, fmt(b), y1, 100 * (b / a - 1), 100 * (math.exp(med) - 1), abs(z)),
                             level="state", state=st, etype="president", year=y1, period="%d to %d" % (y0, y1), metric="valid_votes_change", value_a=a, value_b=b, source_a="stears%d" % y0, source_b="stears%d" % y1,
                             ref_a="sum of 5 party columns", ref_b="sum of 5 party columns", detail={"robust_z": round(z, 2), "median_log_change": med, "spread": scale, "states_compared": len(ch)}):
                    n["state_change"] += 1
    pct = {}
    for r in db.execute("SELECT state, value FROM ed_obs WHERE source_id='nbs2011' AND etype='president' AND metric='turnout_pct'"):
        pct[r["state"]] = r["value"]
    if len(pct) >= 30:
        med, scale = robust_z(list(pct.values()))
        for st, v in pct.items():
            z = (v - med) / scale if scale else 0
            if abs(z) >= threshold:
                if open_case(db, "turnout_change", ("t2011", st), "Reported 2011 presidential turnout in %s is far from the other states. Is it real, or a data problem?" % sname(st),
                             "Reported turnout for the 2011 presidential election in %s is %.2f percent, while the middle state is at %.2f percent (%.1f typical spreads away)." % (sname(st), v, med, abs(z)),
                             level="state", state=st, etype="president", year=2011, period="2011", metric="turnout_pct", value_a=med, value_b=v, source_a="nbs2011", source_b="nbs2011", ref_a="median of states", ref_b="NBS table",
                             detail={"robust_z": round(z, 2), "states_compared": len(pct)}):
                    n["state_turnout_2011"] += 1
    return n


# ------------------------------------------------------------------ 4. result sheets
def sheets(db):
    n = {"index_contradiction": 0, "lga_outlier": 0, "ambiguous_codes_skipped": 0}
    dup2 = {r[0] for r in db.execute("SELECT pu_code FROM ed_pu WHERE source_id='nigeria2' AND pu_code!='' GROUP BY pu_code HAVING COUNT(*)>1")}
    dupc = {r[0] for r in db.execute("SELECT pu_code FROM ed_pu_doc WHERE pu_code!='' GROUP BY pu_code HAVING COUNT(*)>1")}
    n["ambiguous_codes_skipped"] = len(dup2 | dupc)
    q = ("SELECT p.state, p.lga, p.ward, p.pu_code, p.pu_name, p.status AS s2, p.ref AS r2, d.status AS s3, d.ref AS r3 FROM ed_pu p JOIN ed_pu_doc d ON d.pu_code=p.pu_code AND d.state=p.state "
         "WHERE p.source_id='nigeria2' AND p.pu_code!=''")
    for r in db.execute(q).fetchall():
        if r["pu_code"] in dup2 or r["pu_code"] in dupc:
            continue
        a_none, b_none = r["s2"] == "notfound", r["s3"] == "not uploaded"
        a_has, b_has = r["s2"] == "crosschecked", r["s3"] == "exist and not blur"
        if (a_none and b_has) or (a_has and b_none):
            sa = "no sheet found" if a_none else "a sheet validated"
            sb = "lists the sheet as not uploaded" if b_none else "lists a clear sheet image"
            if open_case(db, "sheets", ("contra", r["pu_code"]), "Two independent indexes disagree about whether a result sheet exists for polling unit %s (%s). Which is right?" % (r["pu_code"], where(r["state"], r["lga"])),
                         "For polling unit %s (%s), Nigeria 2.0 records %s, while the CCIJ sheet index %s." % (r["pu_code"], where(r["state"], r["lga"]), sa, sb),
                         level="pu", state=r["state"], lga=r["lga"], ward=r["ward"], pu_code=r["pu_code"], etype="president", year=2023, period="2023", metric="sheet_available", value_a=0 if a_none else 1, value_b=0 if b_none else 1,
                         source_a="nigeria2", source_b="ccij_docs", ref_a=r["r2"], ref_b=r["r3"], detail={"nigeria2": r["s2"], "ccij": r["s3"], "pu_name": r["pu_name"]}):
                n["index_contradiction"] += 1
    for col, name in (("corrected", "corrected"), ("invalid", "marked invalid"), ("unsigned", "unsigned")):
        rows = db.execute("SELECT state, lga, COUNT(*) c, SUM(%s) f FROM ed_pu WHERE source_id='nigeria2' AND status IN ('crosschecked','unsure') AND %s IS NOT NULL GROUP BY state, lga HAVING c>=30" % (col, col)).fetchall()
        if len(rows) < 50:
            continue
        sh = [r["f"] / r["c"] for r in rows]
        med, scale = robust_z(sh)
        if not scale:
            continue
        for r in rows:
            share = r["f"] / r["c"]
            z = (share - med) / scale
            if z >= 5 and r["f"] >= 10:
                if open_case(db, "sheets", ("lga", col, r["state"], r["lga"]), "An unusually large share of result sheets in %s are %s. Why?" % (where(r["state"], r["lga"]), name),
                             "In %s, %d of %d result sheets (%.1f percent) are %s in Nigeria 2.0's records; the middle local area is at %.1f percent." % (where(r["state"], r["lga"]), r["f"], r["c"], 100 * share, name, 100 * med),
                             level="lga", state=r["state"], lga=r["lga"], etype="president", year=2023, period="2023", metric="sheets_%s_share" % col, value_a=med, value_b=share, source_a="nigeria2", source_b="nigeria2",
                             ref_a="median of local areas", ref_b="%d of %d sheets" % (r["f"], r["c"]), detail={"robust_z": round(z, 2), "flagged": r["f"], "sheets": r["c"], "areas_compared": len(rows)}):
                    n["lga_outlier"] += 1
    # missing sheets by area: share not found
    rows = db.execute("SELECT state, lga, COUNT(*) c, SUM(status='notfound') f FROM ed_pu WHERE source_id='nigeria2' GROUP BY state, lga HAVING c>=30").fetchall()
    if len(rows) >= 50:
        med, scale = robust_z([r["f"] / r["c"] for r in rows])
        for r in rows:
            share = r["f"] / r["c"]
            z = (share - med) / scale if scale else 0
            if z >= 5 and r["f"] >= 10:
                if open_case(db, "sheets", ("lga", "notfound", r["state"], r["lga"]), "An unusually large share of result sheets could not be found in %s. Why?" % where(r["state"], r["lga"]),
                             "In %s, no result sheet was found for %d of %d polling units (%.1f percent) in Nigeria 2.0's index; the middle local area is at %.1f percent. A missing sheet is not a zero."
                             % (where(r["state"], r["lga"]), r["f"], r["c"], 100 * share, 100 * med),
                             level="lga", state=r["state"], lga=r["lga"], etype="president", year=2023, period="2023", metric="sheets_notfound_share", value_a=med, value_b=share, source_a="nigeria2", source_b="nigeria2",
                             ref_a="median of local areas", ref_b="%d of %d polling units" % (r["f"], r["c"]), detail={"robust_z": round(z, 2), "flagged": r["f"], "sheets": r["c"], "areas_compared": len(rows)}):
                    n["lga_outlier"] += 1
    return n


# ------------------------------------------------------------------ verify and publish
def recompute(db, c):
    """Re-derives a case's two numbers from the stored rows by a separate path; True only if both agree with what the case recorded."""
    k = c["kind"]
    try:
        if k == "arithmetic" and c["level"] == "pu":
            r = db.execute("SELECT * FROM ed_pu WHERE source_id='nigeria2' AND pu_code=? AND ref=?", (c["pu_code"], c["ref_a"])).fetchone()
            if not r:
                return False, "polling unit row not found"
            if c["metric"] == "party_votes_vs_accredited":
                t = sum(x or 0 for x in (r["apc"], r["lp"], r["pdp"], r["nnpp"]))
                return (t == c["value_a"] and r["accredited"] == c["value_b"] and t > r["accredited"]), "votes %s, accredited %s" % (t, r["accredited"])
            return (r["accredited"] == c["value_a"] and r["registered"] == c["value_b"] and r["accredited"] > r["registered"]), "accredited %s, registered %s" % (r["accredited"], r["registered"])
        if k == "arithmetic":
            if c["metric"] == "total_cast":
                v = db.execute("SELECT SUM(value) FROM ed_obs WHERE source_id='nbs2011' AND state=? AND etype=? AND metric IN ('valid','rejected')", (c["state"], c["etype"])).fetchone()[0]
                t = get(db, "nbs2011", "state", c["state"], c["etype"], 2011, "total_cast")[0]
                return (v == c["value_a"] and t == c["value_b"] and v != t), "valid plus rejected %s, total %s" % (v, t)
            reg = get(db, "nbs2011", "state", c["state"], c["etype"], 2011, "registered")[0]
            cast = get(db, "nbs2011", "state", c["state"], c["etype"], 2011, "total_cast")[0]
            pct = get(db, "nbs2011", "state", c["state"], c["etype"], 2011, "turnout_pct")[0]
            calc = 100.0 * cast / reg
            return (abs(round(calc, 4) - c["value_a"]) < 1e-6 and pct == c["value_b"] and abs(calc - pct) > 0.05), "computed %.4f, printed %s" % (calc, pct)
        if k in ("dataset_vs_announced", "level_totals") and c["level"] in ("state", "lga", "national") and c["ref_a"] and not str(c["ref_a"]).startswith("sum of") and c["metric"] != "valid_votes_change":
            a = get(db, c["source_a"], c["level"], c["state"], c["etype"] or "", c["year"] or 0, c["metric"], c["party"] or "", c["lga"] or "")[0]
            b = get(db, c["source_b"], c["level"], c["state"], c["etype"] or "", c["year"] or 0, c["metric"], c["party"] or "", c["lga"] or "")[0]
            return (a == c["value_a"] and b == c["value_b"] and a != b), "%s and %s" % (a, b)
        if k == "level_totals" and c["level"] == "lga":
            s = db.execute("SELECT SUM(%s) FROM ed_pu WHERE source_id='nigeria2' AND status='crosschecked' AND state=? AND lga=?" % {"APC": "apc", "LP": "lp", "PDP": "pdp", "NNPP": "nnpp"}[c["party"]], (c["state"], c["lga"])).fetchone()[0]
            b = get(db, "ccij_lga", "lga", c["state"], "president", 2023, "party_votes", c["party"], c["lga"])[0]
            return (s == c["value_a"] and b == c["value_b"]), "sum %s, LGA figure %s" % (s, b)
        if k == "level_totals" and c["level"] == "state" and c["source_a"] == "ccij_lga":
            s = db.execute("SELECT SUM(value) FROM ed_obs WHERE source_id='ccij_lga' AND state=? AND metric='party_votes' AND party=?", (c["state"], c["party"])).fetchone()[0]
            b = get(db, c["source_b"], "state", c["state"], "president", 2023, "party_votes", c["party"])[0]
            return (s == c["value_a"] and b == c["value_b"] and s != b), "sum %s, state figure %s" % (s, b)
        if k == "level_totals" and c["source_a"] == "nigeria2":
            s = db.execute("SELECT SUM(%s) FROM ed_pu WHERE source_id='nigeria2' AND status='crosschecked' AND state=?" % {"APC": "apc", "LP": "lp", "PDP": "pdp", "NNPP": "nnpp"}[c["party"]], (c["state"],)).fetchone()[0]
            b = get(db, "nigeria2_announced", "state", c["state"], "president", 2023, "party_votes", c["party"])[0]
            return (s == c["value_a"] and b == c["value_b"] and s > b), "sum %s, announced %s" % (s, b)
        if k == "dataset_vs_announced":
            if c["metric"] == "valid" and c["year"] == 2015:
                s = db.execute("SELECT SUM(value) FROM ed_obs WHERE source_id='stears2015' AND state=? AND metric='party_votes'", (c["state"],)).fetchone()[0]
                v = get(db, "eg2015", "state", c["state"], "president", 2015, "valid")[0]
                return (s == c["value_a"] and v == c["value_b"] and s != v), "sum %s, total %s" % (s, v)
            if c["level"] == "national" and c["metric"] == "party_votes":
                s = db.execute("SELECT SUM(value) FROM ed_obs WHERE source_id=? AND level='state' AND metric='party_votes' AND party=?", (c["source_a"], c["party"])).fetchone()[0]
                v = get(db, "natcomp", "national", "", "president", c["year"], "party_votes", c["party"])[0]
                return (s == c["value_a"] and v == c["value_b"] and s != v), "sum %s, national %s" % (s, v)
            if c["metric"] == "total_cast":
                s = db.execute("SELECT SUM(value) FROM ed_obs WHERE source_id=? AND level='state' AND metric='party_votes'", (c["source_a"],)).fetchone()[0]
                v = get(db, "voter_metrics", "national", "", "president", c["year"], "total_cast")[0]
                return (s == c["value_a"] and v == c["value_b"] and s > v), "sum %s, recorded %s" % (s, v)
        if k == "turnout_change":
            if c["metric"] == "turnout_pct":
                v = get(db, "nbs2011", "state", c["state"], "president", 2011, "turnout_pct")[0]
                return v == c["value_b"], "turnout %s" % v
            a = db.execute("SELECT SUM(value) FROM ed_obs WHERE source_id=? AND state=? AND metric='party_votes'", (c["source_a"], c["state"])).fetchone()[0]
            b = db.execute("SELECT SUM(value) FROM ed_obs WHERE source_id=? AND state=? AND metric='party_votes'", (c["source_b"], c["state"])).fetchone()[0]
            return (a == c["value_a"] and b == c["value_b"]), "totals %s and %s" % (a, b)
        if k == "sheets" and c["level"] == "pu":
            p = db.execute("SELECT status FROM ed_pu WHERE source_id='nigeria2' AND pu_code=? AND ref=?", (c["pu_code"], c["ref_a"])).fetchone()
            d = db.execute("SELECT status FROM ed_pu_doc WHERE pu_code=? AND ref=?", (c["pu_code"], c["ref_b"])).fetchone()
            return bool(p and d and ((p[0] == "notfound" and d[0] == "exist and not blur") or (p[0] == "crosschecked" and d[0] == "not uploaded"))), "%s and %s" % (p and p[0], d and d[0])
        if k == "sheets":
            col = {"corrected": "corrected", "invalid": "invalid", "unsigned": "unsigned", "notfound": None}[c["metric"].split("_")[1]]
            if col:
                r = db.execute("SELECT COUNT(*), SUM(%s) FROM ed_pu WHERE source_id='nigeria2' AND status IN ('crosschecked','unsure') AND %s IS NOT NULL AND state=? AND lga=?" % (col, col), (c["state"], c["lga"])).fetchone()
            else:
                r = db.execute("SELECT COUNT(*), SUM(status='notfound') FROM ed_pu WHERE source_id='nigeria2' AND state=? AND lga=?", (c["state"], c["lga"])).fetchone()
            return (r[0] > 0 and abs((r[1] or 0) / r[0] - c["value_b"]) < 1e-9), "%s of %s" % (r[1], r[0])
    except Exception as e:                         # a case that cannot be re-derived is not published
        return False, "could not recompute: %s" % e
    return False, "no recomputation for this kind"


def verify_all(db):
    n = {"verified": 0, "failed": 0}
    for c in db.execute("SELECT * FROM ed_cases").fetchall():
        if status_of(db, c["id"]) != "open":
            continue
        ok, why = recompute(db, dict(c))
        if ok:
            step(db, c["id"], "verify", "verified", "Both figures were re-derived from the stored rows by a separate calculation and agree with the case (%s). The original sheet has not been checked by CivicLens." % why)
            n["verified"] += 1
        else:
            step(db, c["id"], "verify", "failed", "Re-derivation did not reproduce the case (%s); it is not published." % why)
            n["failed"] += 1
    return n


def publishable(c, d):
    det = json.loads(c["detail"] or "{}")
    return det


RATE_KINDS = ("turnout_change", "sheets")
LARGE_GAP = 0.25


def gap_share(c):
    a, b = c["value_a"], c["value_b"]
    if a is None or b is None or max(abs(a), abs(b)) == 0:
        return 0.0
    return abs(b - a) / max(abs(a), abs(b))


def caveat(c):
    if c["kind"] in RATE_KINDS:
        return "The index or source may be incomplete or out of date."
    return "Either figure may hold a transcription error."


PU_WORDS = {"party_votes_vs_accredited": "the four listed parties' votes add up to more than the accredited voters",
            "accredited_vs_registered": "accredited voters exceed registered voters",
            "sheet_available": "two independent sheet indexes disagree about whether a result sheet exists"}


def publish(d, per_kind=3):
    """Publishes through agents.publish (banned words refused, halted history respected). Individual polling units are summarised per state, not listed. A figure gap larger than a quarter of the
    larger figure is held for reinspection instead, because that size usually means a table or form was misread, not that two true figures differ. Everything ends 'not a statement about cause'."""
    import investigate as iv
    import agents as A
    edb, db = open_db(d), iv.open_db(d)
    out = {"published": 0, "held": 0, "held_for_reinspection": 0}
    try:
        for kind in ("arithmetic", "level_totals", "dataset_vs_announced", "turnout_change", "sheets"):
            cs = [c for c in edb.execute("SELECT * FROM ed_cases WHERE kind=? ORDER BY opened_at, id", (kind,)).fetchall() if status_of(edb, c["id"]) == "verified"]
            pu = [c for c in cs if c["level"] == "pu" and json.loads(c["detail"] or "{}").get("status", "crosschecked") == "crosschecked"]
            other = []
            for c in cs:
                if c["level"] == "pu":
                    continue
                if kind not in RATE_KINDS and gap_share(c) > LARGE_GAP:
                    step(edb, c["id"], "hold", "held_for_reinspection", "The two figures differ by more than a quarter of the larger one. A gap that size usually means a table, form or index was misread, so it is not published until the original is looked at.")
                    out["held_for_reinspection"] += 1
                    continue
                other.append(c)

            def size(c):
                det = json.loads(c["detail"] or "{}")
                return abs(det.get("difference", det.get("robust_z", 0)) or 0)
            other.sort(key=lambda c: -size(c))
            for c in other[:per_kind]:
                text = "%s %s This is a candidate for checking against the original result sheets, %s." % (edb.execute("SELECT text FROM ed_steps WHERE case_id=? AND step='connect'", (c["id"],)).fetchone()[0], caveat(c), NOTE)
                try:
                    if A.publish(db, d, "elections", "ed:" + c["id"], "structured_difference", text):
                        step(edb, c["id"], "publish", "published", "Published as a structured difference with both sources.")
                        out["published"] += 1
                except Exception as e:
                    A.hold(db, "elections", "ed:" + c["id"], "structured_difference", text, str(e))
                    out["held"] += 1
            by = {}
            for c in pu:
                by.setdefault((c["state"], c["metric"]), []).append(c)
            for (st, metric), lst in sorted(by.items(), key=lambda x: -len(x[1]))[:per_kind]:
                text = ("In %s (presidential 2023), %s polling unit records differ in a way that cannot all be true together: %s. The polling unit codes are in public/structured_cases.json. "
                        "Either index or form may hold an error, and each is a candidate for checking against the original EC8A form, %s." % (sname(st), fmt(len(lst)), PU_WORDS.get(metric, metric), NOTE))
                key = "ed:pu:%s:%s:%d" % (st, metric, len(lst) // 10)
                try:
                    if A.publish(db, d, "elections", key, "structured_difference", text):
                        for c in lst:
                            step(edb, c["id"], "publish", "published", "Included in a published state summary of polling unit records.")
                        out["published"] += 1
                except Exception as e:
                    A.hold(db, "elections", key, "structured_difference", text, str(e))
                    out["held"] += 1
        edb.commit()
        db.commit()
        return out
    finally:
        edb.close()
        db.close()


# ------------------------------------------------------------------ run, export, CLI
def export(db, d):
    cases = []
    for c in db.execute("SELECT * FROM ed_cases ORDER BY opened_at DESC, id LIMIT 5000"):
        steps = [dict(s) for s in db.execute("SELECT at, step, status, text FROM ed_steps WHERE case_id=? ORDER BY id", (c["id"],))]
        cases.append({"id": c["id"], "kind": c["kind"], "opened": c["opened_at"], "country": c["country"], "level": c["level"], "state": c["state"], "lga": c["lga"], "ward": c["ward"], "polling_unit": c["pu_code"],
                      "election": c["etype"], "year": c["year"], "period": c["period"], "metric": c["metric"], "party": c["party"], "value_a": c["value_a"], "value_b": c["value_b"],
                      "source_a": label(c["source_a"]), "source_b": label(c["source_b"]), "ref_a": c["ref_a"], "ref_b": c["ref_b"], "question": c["question"], "status": steps[-1]["status"] if steps else "open", "steps": steps})
    counts = {}
    for c in cases:
        counts.setdefault(c["kind"], {}).setdefault(c["status"], 0)
        counts[c["kind"]][c["status"]] += 1
    srcs = [dict(r) for r in db.execute("SELECT source_id, category, name, sha256, bytes, note FROM ed_sources WHERE source_id NOT LIKE 'file:%' ORDER BY source_id")]
    inv_n = db.execute("SELECT COUNT(*) FROM ed_sources WHERE source_id LIKE 'file:%'").fetchone()[0]
    pub = os.path.join(d, "public")
    os.makedirs(pub, exist_ok=True)
    inv.write_file(os.path.join(pub, "structured_cases.json"), json.dumps({"generated": now(), "note": "Each case compares two figures about the same place, election, year and metric, or an area against the others. Sources are secondary or research copies; every case is a candidate for checking against original result sheets, " + NOTE + ".",
                                                                           "counts": counts, "cases": cases}, indent=1, default=str))
    summary = {"generated": now(), "sources": srcs, "inventoried_files": inv_n, "observations": db.execute("SELECT COUNT(*) FROM ed_obs").fetchone()[0], "polling_unit_records": db.execute("SELECT COUNT(*) FROM ed_pu").fetchone()[0],
               "sheet_index_records": db.execute("SELECT COUNT(*) FROM ed_pu_doc").fetchone()[0], "cases_by_kind": counts}
    inv.write_file(os.path.join(pub, "election_data_summary.json"), json.dumps(summary, indent=1))
    return summary


def analyse(d, publish_findings=True):
    if not os.path.exists(os.path.join(d, "elections.db")):
        return {"skipped": "no historical data ingested yet"}
    db = open_db(d)
    try:
        out = {"dataset_vs_announced": dataset_vs_announced(db), "level_totals": level_totals(db), "arithmetic": arithmetic(db), "turnout_change": turnout_change(db), "sheets": sheets(db)}
        out["verify"] = verify_all(db)
        db.commit()
        export(db, d)
    finally:
        db.close()
    if publish_findings:
        out["publish"] = publish(d)
        db = open_db(d)
        try:
            export(db, d)
        finally:
            db.close()
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = ap.add_subparsers(dest="cmd", required=True)
    i = s.add_parser("ingest")
    i.add_argument("dir")
    i.add_argument("archive")
    s.add_parser("analyse").add_argument("dir")
    s.add_parser("show").add_argument("dir")
    a = ap.parse_args(argv)
    if a.cmd == "ingest":
        print(json.dumps(ingest(a.dir, a.archive), indent=1))
    elif a.cmd == "analyse":
        print(json.dumps(analyse(a.dir), indent=1))
    else:
        db = open_db(a.dir)
        print(json.dumps(export(db, a.dir)["cases_by_kind"], indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
