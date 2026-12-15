#!/usr/bin/env python3
"""Load test for capture.py: many phones each uploading one photo and submitting, at a fixed concurrency. Reports measured throughput and latency.

    py capture_load.py URL --captures 400 --concurrency 16 [--photo-kb 400]

Point it only at a test server with a test workspace (it creates real captures). Each capture uses a unique synthetic JPEG of about --photo-kb.
"""
import argparse
import concurrent.futures as cf
import hashlib
import io
import json
import os
import secrets
import statistics
import sys
import time
import urllib.request


def photo(i, kb):
    from PIL import Image
    side = int((kb * 1024 / 0.35) ** 0.5)
    im = Image.effect_noise((side, side), 40 + (i % 50)).convert("RGB")
    b = io.BytesIO(); im.save(b, "JPEG", quality=85); return b.getvalue()


def one(url, i, kb):
    b = photo(i, kb)
    b = b[:-2] + secrets.token_bytes(16) + b[-2:]  # unique file each time
    sha = hashlib.sha256(b).hexdigest()
    t0 = time.time()
    r = urllib.request.Request(url + "/api/blob", data=b, headers={"X-Content-SHA256": sha, "X-Role": "form"}, method="POST")
    urllib.request.urlopen(r, timeout=120).read()
    t1 = time.time()
    m = {"receipt_code": secrets.token_urlsafe(18), "election": "pres2027", "pu_code": "%d/%d/%d/%d" % (1 + i % 37, 1 + i % 20, 1 + i % 12, 1 + i % 500),
         "how_seen": "posted", "notes": "", "phone_time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "files": [{"sha256": sha, "role": "form"}]}
    r = urllib.request.Request(url + "/api/submit", data=json.dumps(m).encode(), headers={"Content-Type": "application/json"}, method="POST")
    json.loads(urllib.request.urlopen(r, timeout=120).read())["receipt"]
    t2 = time.time()
    return t1 - t0, t2 - t1, len(b)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("url"); ap.add_argument("--captures", type=int, default=400); ap.add_argument("--concurrency", type=int, default=16); ap.add_argument("--photo-kb", type=int, default=400)
    a = ap.parse_args(argv)
    t = time.time(); res, errs = [], 0
    with cf.ThreadPoolExecutor(a.concurrency) as ex:
        for f in cf.as_completed([ex.submit(one, a.url.rstrip("/"), i, a.photo_kb) for i in range(a.captures)]):
            try:
                res.append(f.result())
            except Exception:
                errs += 1
    el = time.time() - t
    def pct(xs, p):
        xs = sorted(xs); return xs[min(len(xs) - 1, int(p * len(xs)))] if xs else None
    up, sub = [r[0] for r in res], [r[1] for r in res]
    out = {"captures_ok": len(res), "errors": errs, "seconds": round(el, 1), "captures_per_second": round(len(res) / el, 2), "concurrency": a.concurrency,
           "avg_photo_kb": round(statistics.mean(r[2] for r in res) / 1024) if res else None,
           "upload_s": {"p50": round(pct(up, .5), 3), "p95": round(pct(up, .95), 3)} if res else None,
           "submit_s": {"p50": round(pct(sub, .5), 3), "p95": round(pct(sub, .95), 3)} if res else None}
    print(json.dumps(out, indent=1))
    return 0 if not errs else 1


if __name__ == "__main__":
    sys.exit(main())
