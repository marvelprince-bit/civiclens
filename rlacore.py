"""Risk-limiting audit core: standard library only, so the public verifier can re-run every number from published files.

Written for CivicLens from the published methods, not copied from any code base:
  * SHANGRLA (Stark, 2020, "Sets of Half-Average Nulls Generate Risk-Limiting Audits", arXiv:1911.10035): an outcome is checked through "assertions",
    each the claim that the mean of a list of bounded numbers (an "assorter") is above 1/2. The comparison assorter used here is Stark's.
  * ALPHA (Stark, 2023, Annals of Applied Statistics 17(1)) and betting martingales (Waudby-Smith and Ramdas, 2024, JRSS B): a nonnegative supermartingale
    under the null; by Ville's inequality the chance it ever reaches 1/alpha when the null is true is at most alpha. The bet size used here follows
    the "aGRAPA" rule of Waudby-Smith and Ramdas, truncated, which is predictable and so keeps the guarantee.
  * Batch-level comparison (Stark 2008 onward): the batches are polling units, drawn with probability proportional to a size bound fixed before the draw.

Nigerian setting. The reported record is INEC's per-unit figures (the published EC8A as read, or figures loaded from INEC). The audit evidence for a drawn unit
is the result form posted at the unit (a witness's photo) or INEC's certified true copy. The assertion tested is that party A's total exceeds party B's
in the sum of the reported unit figures. "Cards" are bounded per unit by N_p = max(registered voters, reported ballots used), fixed before drawing.
Per card, the plurality assorter is 1 for a vote for A, 0 for B, 1/2 otherwise; per unit its total is (N_p + votes_A - votes_B) / 2.
Conservative rules: a drawn unit with no evidence counts as the worst case (all its cards for B); an unclear digit takes the value worst for the
reported order; evidence showing more ballots used than N_p also counts as the worst case.
"""
import bisect
import hashlib
import math


def uniform(seed, i):
    """The i-th number in [0,1) from SHA-256(seed | i). Anyone can recompute it."""
    h = hashlib.sha256(("%s|%d" % (seed, i)).encode()).digest()
    return int.from_bytes(h[:8], "big") / 2.0 ** 64


def pps_draws(seed, units, n, start=0):
    """Draws with replacement, probability proportional to weight. units: list of (code, weight > 0) in a fixed published order."""
    cum, t = [], 0.0
    for _, w in units:
        t += w
        cum.append(t)
    out = []
    for i in range(start, start + n):
        k = bisect.bisect_right(cum, uniform(seed, i) * t)
        out.append(units[min(k, len(units) - 1)][0])
    return out


def margin(units):
    """units: list of dicts with N, rep_a, rep_b. Returns (v, N) where v is the reported assorter margin (sum A - sum B) / sum N."""
    n = sum(u["N"] for u in units)
    return (sum(u["rep_a"] for u in units) - sum(u["rep_b"] for u in units)) / n, n


def unit_value(u, v, act_a_low, act_b_high, act_used=None):
    """Comparison assorter value for one drawn unit, in [0, 2/(2-v)]. act_* None means no evidence (worst case)."""
    N = u["N"]
    if act_a_low is None or act_b_high is None or (act_used is not None and act_used > N):
        act_a_low, act_b_high = 0, N
    act_b_high = min(act_b_high, N)
    rep_total = (N + u["rep_a"] - u["rep_b"]) / 2.0
    act_total = (N + act_a_low - act_b_high) / 2.0
    e = (rep_total - act_total) / N          # overstatement per card, in [-1, 1]
    return (1.0 - e) / (2.0 - v)


def bets(xs, mu=0.5, upper=None, prior=None, d=20, c=0.9, prior_var=0.01):
    """Betting martingale path T_1..T_n for H0: mean <= mu, with every x >= 0. Returns (path, bets).
    Each bet uses only earlier draws (predictable) and lies in [0, c/mu] with c < 1, so every factor 1 + bet*(x - mu) stays positive."""
    T, path, lams = 1.0, [], []
    s, ss, k = 0.0, 0.0, 0
    m0 = prior if prior is not None else mu
    for x in xs:
        m = (d * m0 + s) / (d + k)
        sv = (ss / k - (s / k) ** 2) if k else 0.0
        var = max(1e-9, (d * prior_var + k * max(sv, 0.0)) / (d + k))
        lam = (m - mu) / (var + (m - mu) ** 2) if m > mu else 0.0
        lam = max(0.0, min(lam, c / mu))
        T *= 1.0 + lam * (x - mu)
        path.append(T); lams.append(lam)
        s += x; ss += x * x; k += 1
    return path, lams


def risk(path):
    return 1.0 if not path else min(1.0, 1.0 / max(max(path), 1e-300))


def expected_draws(v, alpha=0.05, c=0.9, limit=100000):
    """Draws needed if every drawn unit matches its report exactly (a floor; errors and missing evidence add more)."""
    if v <= 0:
        return None
    x0 = 1.0 / (2.0 - v)
    path, _ = bets([x0] * 2000, prior=x0, c=c)
    for i, t in enumerate(path, 1):
        if t >= 1.0 / alpha:
            return i
    g = 1.0 + (c / 0.5) * (x0 - 0.5)
    return min(limit, int(math.ceil(math.log(1.0 / alpha) / math.log(g))))


def audit(units, evidence, seed, n_draws, alpha=0.05, side=None):
    """units: published list of dicts {code, N, rep_a, rep_b} in fixed order. evidence: code -> (a_low, b_high, used) or None.
    Returns everything a verifier needs to recompute the result."""
    v, N = margin(units)
    if v <= 0:
        return {"error": "the reported margin is not positive for this assertion", "v": v}
    by = {u["code"]: u for u in units}
    draws = pps_draws(seed, [(u["code"], u["N"]) for u in units], n_draws)
    xs, rows = [], []
    for i, code in enumerate(draws):
        e = evidence.get(code)
        x = unit_value(by[code], v, *(e if e else (None, None, None)))
        xs.append(x)
        rows.append({"i": i, "code": code, "evidence": list(e) if e else None, "x": x})
    path, lams = bets(xs, prior=1.0 / (2.0 - v))
    for r, t, l in zip(rows, path, lams):
        r["T"], r["lambda"] = t, l
    rk = risk(path)
    return {"v": v, "cards": N, "upper": 2.0 / (2.0 - v), "alpha": alpha, "seed": seed, "draws": rows, "measured_risk": rk, "confirmed": rk <= alpha,
            "distinct_units": len(set(draws)), "missing_evidence": sorted({r["code"] for r in rows if r["evidence"] is None}),
            "expected_draws_if_no_errors": expected_draws(v, alpha)}
