"""Which items belong on the main page and in the daily posts until the 2027 elections are over, and which go first.

tier    "2027"     mentions the 2027 elections, or is a figure the 2027 vote depends on (register, cards, polling units, INEC readiness for 2027)
        "baseline" an election figure from an earlier election; kept on the investigations page, not the main page
        "archive"  everything else (general budgets, procurement, promises, unrelated news): kept and collected, not shown first
priority  0 to 1 from three things: how large the difference is in votes or voters, how strong the evidence is, and whether the same metric differs in other places too
These are fixed rules that anyone can read; a person can override a tier in settings (relevance.pin_2027 / relevance.pin_archive: lists of case ids).
"""
import math
import re

ELECTION_METRICS = {"registered_voters", "collected_pvcs", "uncollected_pvcs", "polling_units", "accredited_voters", "votes_cast", "valid_votes", "rejected_votes", "party_votes", "devices"}
VOTE_METRICS = {"registered_voters", "collected_pvcs", "uncollected_pvcs", "accredited_voters", "votes_cast", "valid_votes", "rejected_votes", "party_votes"}
TERMS_2027 = re.compile(r"\b2027\b|\bgeneral elections? 2027|\b16 jan(?:uary)? 2027|\b6 feb(?:ruary)? 2027", re.I)
TERMS_ELECTION = re.compile(r"\binec\b|independent national electoral|\bpolling units?\b|\bec8a\b|\birev\b|\bbvas\b|\bpvcs?\b|permanent voter|voter register|registered voters|"
                            r"\bgovernorship\b|\bnational assembly\b|\bstate assembly\b|\bpresidential\b|\belection\b|\bcampaign (?:finance|spending|funds?)\b|\bparty primar", re.I)
STATUS_STRENGTH = {"published": 1.0, "verified": 0.8, "lead": 0.3, "challenged": 0.2, "open": 0.15, "seeking": 0.1}


def years_in(text):
    return {int(y) for y in re.findall(r"\b(19[89]\d|20[0-3]\d)\b", text or "")}


def tier(text, metric=None):
    t = text or ""
    if TERMS_2027.search(t):
        return "2027"
    ys = years_in(t)
    election_like = (metric in ELECTION_METRICS) or bool(TERMS_ELECTION.search(t))
    if not election_like:
        return "archive"
    if ys and max(ys) < 2027 and not (metric in ("registered_voters", "collected_pvcs", "uncollected_pvcs", "polling_units") and max(ys) >= 2025):
        return "baseline"
    return "2027"


def difference(evidence):
    vals = [e.get("value") for e in evidence if isinstance(e.get("value"), (int, float))]
    return abs(vals[1] - vals[0]) if len(vals) == 2 else (max(vals) if vals else 0)


def evidence_strength(c):
    s = STATUS_STRENGTH.get(c.get("status"), 0.1)
    ev = c.get("evidence") or []
    if ev and any((e.get("read_by") or "") == "pdf-two-readings" for e in ev):
        s *= 0.6                                         # private PDF figures can start a lead but cannot be re-opened by the verify step
    if ev and all(e.get("url") for e in ev):
        s = min(1.0, s + 0.1)
    return s


def priority(c, same_metric_cases):
    """c: an exported case dict. same_metric_cases: how many other live cases concern the same metric."""
    scale = 0.0
    if c.get("metric") in VOTE_METRICS:
        scale = min(1.0, math.log10(1 + difference(c.get("evidence") or [])) / 7.0)
    rep = min(max(same_metric_cases, 0), 5) / 5.0
    return round(0.4 * scale + 0.35 * evidence_strength(c) + 0.25 * rep, 4)


def classify_cases(cases, cfg=None):
    """Adds tier and priority to each case dict and returns them ranked: 2027 first, then by priority. Withdrawn cases are ranked last and keep tier 'archive'."""
    cfg = cfg or {}
    pin27, pinar = set(cfg.get("pin_2027") or []), set(cfg.get("pin_archive") or [])
    live = [c for c in cases if c.get("status") != "withdrawn"]
    per_metric = {}
    for c in live:
        per_metric[c.get("metric")] = per_metric.get(c.get("metric"), 0) + 1
    for c in cases:
        text = " ".join([c.get("question") or "", c.get("subject") or ""] + [(e.get("sentence") or "") + " " + str((e.get("key") or {}).get("years") or "") for e in c.get("evidence") or []])
        c["tier"] = "2027" if c["id"] in pin27 else "archive" if c["id"] in pinar else tier(text, c.get("metric"))
        c["priority"] = 0.0 if c.get("status") == "withdrawn" else priority(c, per_metric.get(c.get("metric"), 1) - 1)
        if c.get("status") == "withdrawn":
            c["tier"] = "archive"
    order = {"2027": 0, "baseline": 1, "archive": 2}
    return sorted(cases, key=lambda c: (order[c["tier"]], -c["priority"]))
