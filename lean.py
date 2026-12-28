"""Do changed figures favour someone? The question the Malawi study asked: careless mistakes push figures both ways; changes that keep helping one party do not look like carelessness.

Three kinds of change are counted, only where both figures were read clearly:
    replaced   INEC's upload for a unit was replaced and the figures differ (earlier -> later)
    posted     INEC's upload differs from a photo of the sheet posted or handed over at the unit (photo -> upload)
    collated   a ward sheet or official ward total differs from the sum of a complete set of polling unit sheets (sum -> ward)
For each party: how often its figure went up, how often down, and the net votes. If mistakes are careless, up and down are equally likely.

The strength of a one-sided pattern is an e-value, the uniform-mixture likelihood ratio 2^n * B(up+1, down+1), divided by the number of parties looked at. It may be looked at after every new sheet
without raising false alarms: under careless mistakes the chance that it EVER passes 100 is at most 1 in 100.
A single sheet can never be labelled this way; only many together can. A one-sided pattern is a reason to look, not proof of who did it or why, so it goes to a person before a line is published.
Limits: slips are not always even-handed (dropping a digit lowers big totals more than small ones), and machine reading errors are in the count too.
"""
import json
import math

import addup
import agents as A

NOT_PARTY = {"REGISTERED", "ACCREDITED", "BALLOTS ISSUED", "UNUSED", "SPOILED", "REJECTED", "TOTAL VALID VOTES", "TOTAL USED"}
MIN, LINE = 10, 100.0
METHOD = ("Careless mistakes push a figure up as often as down. The more one-sided the changes are, the less they look like carelessness. The test allows for looking again after every new sheet. "
          "It cannot say who made a change or why, and it says nothing about any single sheet.")


def exact(v):
    lo, hi = addup.parse(v)
    return lo if lo == hi else None


def moves(a, b):
    out = {}
    for p in set(a) & set(b) - NOT_PARTY:
        x, y = exact(a[p]), exact(b[p])
        if x is not None and y is not None and x != y:
            out[p] = y - x
    return out


def collect(db, election, sheets, steps, nodes, areas):
    import autoread as AR
    import ladder as L
    import read_recovery as RR
    out = []
    vers = {}
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='machine_tally_latest'").fetchone():
        cfg = RR.config(db)
        for r in db.execute("SELECT pu_code, version, record, checks FROM machine_tally_latest WHERE status='read' AND election=? ORDER BY pu_code, version", (election,)):
            if RR.valid(r[2], cfg) and not AR.identity_mismatch(json.loads(r[3] or "[]")):
                vers.setdefault(r[0], []).append({k: v.get("FIGURE") for k, v in json.loads(r[2])["values"].items()})
    for pu, vs in vers.items():
        m = moves(vs[0], vs[-1]) if len(vs) > 1 else {}            # first against last, so a sheet swapped back and forth is not counted twice
        if m:
            out.append(("replaced", pu, m))
    photos = {}
    for r in A.readings(db, election):
        photos.setdefault(r["pu_code"], []).append(r["values"])
    for pu, ps in photos.items():
        if pu in vers and all(not moves(ps[0], x) for x in ps[1:]):
            m = moves(ps[0], vers[pu][-1])
            if m:
                out.append(("posted", pu, m))
    for k, s in steps.items():
        if k[0] != "ward" or s.get("how") not in ("sheet", "official", "inec"):
            continue
        sums = {}
        for r in s["rows"]:
            lo, hi, used, left = L.total(nodes[k]["units"], sheets, areas, r["row"])
            if not left:
                sums[r["row"]] = lo
        m = moves(sums, {r["row"]: r["figure"] for r in s["rows"]})
        if m:
            out.append(("collated", s["code"], m))
    return out


def evidence(up, down):
    n = up + down
    lg = n * math.log(2) + math.lgamma(up + 1) + math.lgamma(down + 1) - math.lgamma(n + 2)
    return math.exp(min(lg, 700))


def table(changes):
    ps = sorted({p for _, _, m in changes for p in m})
    rows = []
    for p in ps:
        v = [m[p] for _, _, m in changes if p in m]
        up, down = sum(1 for x in v if x > 0), sum(1 for x in v if x < 0)
        e = evidence(up, down) / len(ps)
        one = up + down >= MIN and e >= LINE
        rows.append({"party": p, "up": up, "down": down, "net": sum(v), "evidence": round(e, 2), "one_sided": one,
                     "reading": "Too few to say" if up + down < MIN else ("Far more one-sided than careless mistakes would be" if one else "Looks like ordinary mistakes")})
    rows.sort(key=lambda r: (-r["evidence"], r["party"]))
    kinds = {k: sum(1 for x in changes if x[0] == k) for k in ("replaced", "posted", "collated")}
    many = [r for r in rows if r["up"] + r["down"] >= MIN]
    say = ("%d changed sheet(s) so far: %d replaced uploads, %d uploads that differ from the posted sheet, %d ward figures that differ from their polling units. " % (len(changes), kinds["replaced"], kinds["posted"], kinds["collated"]) +
           ("There are too few to say whether they favour anyone." if not many else
            "For at least one party the changes go one way far more often than careless mistakes would." if any(r["one_sided"] for r in rows) else
            "So far they go both ways, as careless mistakes do."))
    return {"changes": len(changes), "kinds": kinds, "parties": rows, "say": say, "method": METHOD}


def report(d, db, election, t):
    """A one-sided pattern waits for a person (agent_held feeds the Waiting for you list). Once per party and direction."""
    for r in (t or {}).get("parties") or []:
        if r["one_sided"]:
            A.hold(db, "ladder", "lean:%s:%s:%s" % (election, r["party"], "up" if r["up"] > r["down"] else "down"), "changes_one_sided",
                   "%s: in %d changed sheets the figure for %s went up %d time(s) and down %d time(s), net %+d votes. %s." % (election, r["up"] + r["down"], r["party"], r["up"], r["down"], r["net"], A.NOT_CAUSE),
                   "The pattern is too one-sided for careless mistakes. Look at the sheets behind it before anything is said about it.")
