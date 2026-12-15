"""Agent `bulletin`: the daily public summary an editor would write, done by AI under rules a machine can check.

For each finished day (UTC) on which agents published lines, it writes public/agents/bulletin/<date>.md and .json, once, and a line in the public history.
If a writer model is configured (agents.bulletin.writer), it drafts the summary from the day's published lines. The draft is used only if:
  * every number in it appears in those lines (or is one of the counts given to the writer), so nothing is invented or computed;
  * it uses none of the banned words and says the findings are not a statement about cause;
  * it is under the length limit.
Otherwise the fixed template is used: counts by kind, then every published line in full. The .json file keeps the source lines, the draft, the check result and the model.
A running file for today (today.md) is rewritten every round and is not recorded as a bulletin.
"""
import json
import re

import agents as A
import investigator as inv
import providers as PV

BSCHEMA = """
CREATE TABLE IF NOT EXISTS agent_bulletins(day TEXT PRIMARY KEY, at TEXT, lines INTEGER, method TEXT, model TEXT, path TEXT);
CREATE TRIGGER IF NOT EXISTS agent_bulletins_no_update BEFORE UPDATE ON agent_bulletins BEGIN SELECT RAISE(ABORT,'bulletins are write-once'); END;
"""
LABEL = {"form_check": "result forms whose figures do not add up", "witness_photos_differ": "units where two witnesses' photos differ",
         "photo_differs_from_inec_form": "units where a witness photo differs from INEC's form", "collation_bound": "collated totals that cannot be reconciled with photographed forms",
         "reported_figure_differs": "reported figures that differ from INEC's", "claim_check": "circulating images checked", "challenge_outcome": "readings re-read after a challenge",
         "finding_withdrawn": "findings withdrawn", "sample_drawn": "random samples drawn", "sample_rate": "sample rates published"}
PROMPT = """Write a short public summary (at most 250 words, plain English, no headings) of the published records below from CivicLens, a public election-evidence project for Nigeria.
Rules: use only numbers that appear in the records or in the counts; do not add, subtract or compute; name polling units and places exactly as written; never say anyone won, leads,
cheated, rigged or committed fraud, and never guess at causes; end with the sentence "These are records of arithmetic and comparisons, not a statement about cause."

COUNTS: %s

RECORDS:
%s
"""


def numbers(text):
    return {n.replace(",", "") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text)}


def check_draft(draft, lines, counts, limit=2500):
    allowed = set()
    for l in lines:
        allowed |= numbers(l)
    allowed |= {str(v) for v in counts.values()} | {str(len(lines))}
    bad = sorted(numbers(draft) - allowed - {"0", "1", "2"})
    problems = []
    if bad:
        problems.append("numbers not in the records: " + ", ".join(bad[:10]))
    try:
        A.guard(draft)
    except ValueError as e:
        problems.append(str(e))
    if A.NOT_CAUSE not in draft.lower():
        problems.append("does not say it is not a statement about cause")
    if len(draft) > limit:
        problems.append("too long")
    return problems


def template(day, rows, counts):
    out = ["# CivicLens daily record, %s" % day, "", "%d line(s) were published by CivicLens's automatic agents on this day." % len(rows), ""]
    for k, v in sorted(counts.items()):
        out.append("* %s: %d" % (LABEL.get(k, k.replace("_", " ")), v))
    out += ["", "## Every line, as published", ""]
    out += ["%d. %s" % (i + 1, r["text"]) for i, r in enumerate(rows)]
    out += ["", "These are records of arithmetic and comparisons, not a statement about cause."]
    return "\n".join(out) + "\n"


def compose(d, env, day, rows):
    counts = {}
    for r in rows:
        counts[r["kind"]] = counts.get(r["kind"], 0) + 1
    lines = [r["text"] for r in rows]
    w = A.acfg(d, "bulletin").get("writer")
    meta = {"day": day, "source_lines": rows, "counts": counts, "method": "template", "model": None, "draft": None, "draft_problems": None}
    body = template(day, rows, counts)
    if w and rows:
        try:
            p = PV.Provider(w, env)
            raw, _, _ = p.call(None, None, PROMPT % (json.dumps({LABEL.get(k, k): v for k, v in counts.items()}), "\n".join("- " + l for l in lines[:300])), max_tokens=1200)
            draft = raw.strip()
            probs = check_draft(draft, lines, counts)
            meta.update(draft=draft, draft_problems=probs, model=p.model)
            if not probs:
                meta["method"] = "ai draft, checked"
                body = "# CivicLens daily record, %s\n\n%s\n\n## Every line, as published\n\n%s\n" % (day, draft, "\n".join("%d. %s" % (i + 1, l) for i, l in enumerate(lines)))
        except Exception as e:
            meta["draft_problems"] = ["writer failed: %s" % str(e)[:200]]
    A.guard(body)
    return body, meta


def bulletin(d, db, env):
    db.executescript(BSCHEMA)
    today = inv.now()[:10]
    days = [r[0] for r in db.execute("SELECT DISTINCT substr(at,1,10) FROM agent_published WHERE kind<>'bulletin' ORDER BY 1")]
    done = {r[0] for r in db.execute("SELECT day FROM agent_bulletins")}
    n = {"bulletins": 0}
    for day in days:
        rows = [dict(kind=r[0], text=r[1], key=r[2]) for r in db.execute("SELECT kind, text, key FROM agent_published WHERE substr(at,1,10)=? AND kind<>'bulletin' ORDER BY at, key", (day,))]
        body, meta = compose(d, env, day, rows) if (day == today or day not in done) else (None, None)
        if day == today:
            A.write_public(d, "bulletin/today.md", body)
            continue
        if day in done:
            continue
        path = A.write_public(d, "bulletin/%s.md" % day, body)
        A.write_public(d, "bulletin/%s.json" % day, meta)
        db.execute("INSERT INTO agent_bulletins VALUES(?,?,?,?,?,?)", (day, inv.now(), len(rows), meta["method"], meta["model"], path))
        A.publish(db, d, "bulletin", "bulletin:" + day, "bulletin", "Daily record for %s published: %d line(s) from the automatic agents (%s). %s." % (day, len(rows), meta["method"], A.NOT_CAUSE.capitalize()))
        n["bulletins"] += 1
    return n
