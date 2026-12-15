#!/usr/bin/env python3
"""Released media 0.1: a reviewed photo or video from a submission goes live as the file itself, with the original fingerprint beside it.

    py media.py release WORKSPACE SUBMISSION_ID --file 0 --viewed --no-marked-ballot [--blur X,Y,W,H ...] [--note TEXT]
    py media.py withdraw WORKSPACE RELEASE_ID --reason TEXT
    py media.py list WORKSPACE

What it does: a person who has looked at the whole file releases it. The public copy has all hidden file data removed (location, device, time and name fields inside the file), so the person who
sent it cannot be traced from the file. Photos can have regions blurred (--blur X,Y,W,H in pixels, as many as needed). The original stays in the private archive, unchanged, and its fingerprint is
published beside the released copy, so a court or journalist can be given the original and anyone can see which original the public copy came from.

What it does not do, on purpose:
  * It will not release a file unless you confirm with --viewed that a person looked at all of it, and with --no-marked-ballot that nobody's marked ballot can be read in it. A voter's choice is secret
    by law and a picture of it can be used to pressure that voter.
  * Children: a vision provider looks for anyone who may be under 18, or whose age it cannot judge, and every such head is blurred automatically. If the check cannot be completed, or a video shows
    such a person, the file is HELD (recorded in media_holds, kept privately, still viewable by you) and nothing is released until a person looks and releases with --children-checked.
    The check is a machine's judgment of age from a picture. It will miss some. Voters and officials who appear to be adults are not blurred and are not named by CivicLens.
  * Anything showing a child in an illegal way must never be released or opened again; report it to the police and the platform host.
  * Video can have its hidden data stripped (needs ffmpeg) but cannot be blurred here. For a video that shows private people, redact it first with a video editor, then submit the result.
A fingerprint shows the file did not change after it was received. It does not show the picture or video is genuine, and the page says so. The release and any withdrawal stay in the public history.
"""
import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys

import investigator as inv
import intake
import results as R

SCHEMA = """CREATE TABLE IF NOT EXISTS media_release(id INTEGER PRIMARY KEY AUTOINCREMENT, submission_id INTEGER, original_sha256 TEXT, kind TEXT, public_name TEXT, public_sha256 TEXT,
  blurred INTEGER, note TEXT, released_at TEXT, status TEXT, withdrawn_at TEXT, withdrawn_reason TEXT, auto_blurred INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS media_holds(submission_id INTEGER, file_sha256 TEXT, reason TEXT, at TEXT);"""


class NeedsPerson(ValueError):
    """The automatic check for children could not be completed or found one it cannot blur. A person must look."""


PROMPT = ("Look at this picture. List every person who appears to be under 18, and every person whose age you cannot judge with confidence. For each, give a box around the whole head as fractions of the picture "
          'width and height: x and y of the top left corner, w and h, each between 0 and 1. Return only JSON: {"can_judge": true or false, "people": [{"x":0.1,"y":0.1,"w":0.1,"h":0.1,"confidence":"high or low"}]}. '
          'If the picture is too dark, too small or too blurred to examine, set can_judge to false.')


def _parse_scan(text):
    j = json.loads(text[text.index("{"): text.rindex("}") + 1])
    if not isinstance(j, dict) or not isinstance(j.get("can_judge"), bool) or not isinstance(j.get("people", []), list):
        raise ValueError("unreliable reply")
    for p in j.get("people", []):
        for k in ("x", "y", "w", "h"):
            v = p.get(k)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1:
                raise ValueError("unreliable reply")
    return j


def scan_children(d, jpeg):
    """Ask a vision provider for the head boxes of anyone who may be under 18. Returns {"ok": bool, "boxes": [(x,y,w,h) fractions], "reason": str}. ok is False whenever the check could not be completed."""
    try:
        import providers as PV
        conf = inv.load_config(d)
        gw = PV.Gateway(d, conf.get("reader") or {}, lambda p: PROMPT, _parse_scan)
        text, _, _ = gw.read(jpeg, "image/jpeg", 0)
        j = _parse_scan(text)
    except (Exception, SystemExit) as e:
        return {"ok": False, "boxes": [], "reason": "no provider could check this picture (%s)" % (str(e)[:120] or type(e).__name__)}
    if not j["can_judge"]:
        return {"ok": False, "boxes": [], "reason": "the provider said the picture cannot be examined"}
    return {"ok": True, "boxes": [(p["x"], p["y"], p["w"], p["h"]) for p in j["people"]], "reason": ""}


def _prepared(data):
    from PIL import Image, ImageOps
    im = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    return im


def _jpeg_for_scan(im):
    from PIL import Image
    t = im.copy()
    t.thumbnail((1600, 1600))
    b = io.BytesIO()
    t.save(b, "JPEG", quality=85)
    return b.getvalue()


def _frames(path, outdir, every=2, cap=30):
    if not shutil.which("ffmpeg"):
        return []
    pat = os.path.join(outdir, "fr_%03d.jpg")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", path, "-vf", "fps=1/%d,scale=1280:-2" % every, "-frames:v", str(cap), pat], capture_output=True, timeout=600)
    fs = sorted(x for x in os.listdir(outdir) if x.startswith("fr_"))
    out = [open(os.path.join(outdir, x), "rb").read() for x in fs]
    for x in fs:
        os.remove(os.path.join(outdir, x))
    return out


def open_db(d):
    db = R.open_results_db(d)
    db.executescript(SCHEMA)
    return db


def _blur_image(data, boxes):
    from PIL import ImageFilter
    im = _prepared(data)
    for (x, y, w, h) in boxes:
        box = (max(0, x), max(0, y), min(im.width, x + w), min(im.height, y + h))
        if box[2] <= box[0] or box[3] <= box[1]:
            raise ValueError("a blur region lies outside the picture")
        im.paste(im.crop(box).filter(ImageFilter.GaussianBlur(max(12, (box[2] - box[0]) // 6))), box)
    out = io.BytesIO()
    im.save(out, "JPEG", quality=90)  # a fresh encode carries none of the original's hidden fields
    return out.getvalue()


def _strip_video(path, ext, outdir):
    if not shutil.which("ffmpeg"):
        raise ValueError("ffmpeg is needed to remove hidden data from a video and was not found")
    tmp = os.path.join(outdir, "tmp_strip" + ext)
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", path, "-map_metadata", "-1", "-map_chapters", "-1", "-c", "copy", tmp], capture_output=True, timeout=600)
    if r.returncode != 0 or not os.path.exists(tmp):
        raise ValueError("the video could not be cleaned: " + r.stderr.decode("utf-8", "replace")[:200])
    data = open(tmp, "rb").read()
    os.remove(tmp)
    return data


def release(d, sid, file_index=0, viewed=False, no_marked_ballot=False, blurs=(), note="", publish=True, children_checked=False, scanner=None):
    if not viewed:
        raise ValueError("A person must look at the whole file first. Pass --viewed to confirm they did.")
    if not no_marked_ballot:
        raise ValueError("Confirm with --no-marked-ballot that nobody's marked ballot can be read in the file. If one can, blur it or do not release the file.")
    db = open_db(d)
    try:
        sub = db.execute("SELECT * FROM submissions WHERE id=?", (int(sid),)).fetchone()
        if not sub:
            raise ValueError("no such submission")
        if sub["status"] != "published":
            raise ValueError("Review the submission first (intake.py decide); only a reviewed record can have its file released.")
        files = json.loads(sub["files"])
        f = files[int(file_index)]
        if f["kind"] not in ("image", "video"):
            raise ValueError("Only photos and videos are released this way. Documents go through the press page.")
        src = os.path.join(d, "archive", "objects", f["sha256"] + f["ext"])
        data = open(src, "rb").read()
        od = os.path.join(d, "public", "media")
        os.makedirs(od, exist_ok=True)
        scan = scanner or scan_children
        boxes = [tuple(int(v) for v in b) for b in blurs]
        auto = 0

        def hold(reason):
            db.execute("INSERT INTO media_holds VALUES(?,?,?,?)", (int(sid), f["sha256"], reason, inv.now()))
            db.commit()
            raise NeedsPerson("Held for a person: %s. The file is kept privately and can be viewed. Look at it, then release with --children-checked (blur any child with --blur first)." % reason)
        if f["kind"] == "image":
            im = _prepared(data)
            if not children_checked:
                res = scan(d, _jpeg_for_scan(im))
                if not res["ok"]:
                    hold(res["reason"])
                for (x, y, w, h_) in res["boxes"]:
                    px, py, pw, ph = x * im.width, y * im.height, w * im.width, h_ * im.height
                    boxes.append((int(px - pw * 0.25), int(py - ph * 0.25), int(pw * 1.5) + 1, int(ph * 1.5) + 1))
                    auto += 1
            out, ext = _blur_image(data, boxes), ".jpg"
        else:
            if boxes:
                raise ValueError("Video cannot be blurred here. Redact it first, then submit the redacted file.")
            if not children_checked:
                frames = _frames(src, od)
                if not frames:
                    hold("the video could not be sampled for a check (ffmpeg missing or unreadable file)")
                for fr in frames:
                    res = scan(d, fr)
                    if not res["ok"]:
                        hold(res["reason"])
                    if res["boxes"]:
                        hold("someone who may be under 18 appears in the video and video cannot be blurred here")
            out, ext = _strip_video(src, f["ext"], od), f["ext"]
        h = hashlib.sha256(out).hexdigest()
        name = h[:32] + ext
        with open(os.path.join(od, name), "wb") as fh:
            fh.write(out)
        note = intake.clean_text(note, 300)
        db.execute("INSERT INTO media_release(submission_id,original_sha256,kind,public_name,public_sha256,blurred,note,released_at,status,auto_blurred) VALUES(?,?,?,?,?,?,?,?,'released',?)",
                   (int(sid), f["sha256"], f["kind"], name, h, len(boxes), note, inv.now(), auto))
        inv.event(db, "media_released", "A %s from submission %s was released. Original fingerprint %s; public copy fingerprint %s; hidden file data removed; %d region(s) blurred."
                  % (f["kind"], sid, f["sha256"], h, len(boxes)), author="operator")
        db.commit()
        if publish:
            inv.publish(db, d, "election", inv.load_config(d).get("publisher", "operator"))
        return {"public_file": "public/media/" + name, "original_sha256": f["sha256"], "public_sha256": h}
    finally:
        db.close()


def withdraw(d, rid, reason, publish=True):
    db = open_db(d)
    try:
        r = db.execute("SELECT * FROM media_release WHERE id=? AND status='released'", (int(rid),)).fetchone()
        if not r:
            raise ValueError("no such released item")
        p = os.path.join(d, "public", "media", r["public_name"])
        if os.path.exists(p):
            os.remove(p)
        db.execute("UPDATE media_release SET status='withdrawn', withdrawn_at=?, withdrawn_reason=? WHERE id=?", (inv.now(), intake.clean_text(reason, 300), int(rid)))
        inv.event(db, "media_withdrawn", "A released file (public copy fingerprint %s) was withdrawn. Reason: %s. The original stays in the private archive." % (r["public_sha256"], reason), author="operator")
        db.commit()
        if publish:
            inv.publish(db, d, "election", inv.load_config(d).get("publisher", "operator"))
    finally:
        db.close()


def read(d):
    if not os.path.exists(os.path.join(d, "ledger.sqlite")):
        return []
    db = open_db(d)
    try:
        return [dict(r) for r in db.execute("SELECT m.*, s.pu_code, s.election, s.category FROM media_release m LEFT JOIN submissions s ON s.id=m.submission_id ORDER BY m.id").fetchall()]
    except Exception:
        return []
    finally:
        db.close()


def page(d, base, title, wrap, E):
    rows = read(d)
    intro = ("<h1>Released photos and videos</h1><div class=box>These files were sent in by the public and released after a person at CivicLens looked at them. Hidden data inside each file (location, device, time) "
             "has been removed. Anyone who appears to be under 18 is blurred automatically; where the check could not be completed, a person looked first. <b>A fingerprint shows the file did not change after it was received. It does not show that a picture or video is genuine "
             "or that it shows what its sender says.</b> The original is kept privately and its fingerprint is listed so a court or journalist can be given it and anyone can check it. A withdrawn file is marked here with the reason.</div>")
    cards = ""
    for r in rows:
        if r["status"] == "released":
            tag = ("<img src=\"data/media/%s\" alt=\"Released photo for unit %s\" style=\"max-width:100%%\">" if r["kind"] == "image" else "<video controls src=\"data/media/%s\" style=\"max-width:100%%\"></video>") % (E(r["public_name"]), E(r["pu_code"] or ""))
        else:
            tag = "<p><b>Withdrawn %s.</b> Reason: %s</p>" % (E((r["withdrawn_at"] or "")[:10]), E(r["withdrawn_reason"] or ""))
        cards += ("<div class=box>%s<p>Unit %s · %s · released %s%s</p><p class=mono>Original SHA-256 %s<br>This copy SHA-256 %s</p>%s</div>" % (
            tag, E(r["pu_code"] or ""), E(r["category"] or ""), E((r["released_at"] or "")[:10]), (" · %d region(s) blurred" % r["blurred"]) if r["blurred"] else "", E(r["original_sha256"]), E(r["public_sha256"]),
            ("<p>%s</p>" % E(r["note"])) if r["note"] else ""))
    return {"media.html": wrap("Released photos and videos", "Public submissions released after review.", intro + (cards or "<p>Nothing has been released yet.</p>"), "", base, "media.html", title)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("release"); a.add_argument("dir"); a.add_argument("id", type=int); a.add_argument("--file", type=int, default=0); a.add_argument("--viewed", action="store_true")
    a.add_argument("--children-checked", action="store_true"); a.add_argument("--no-marked-ballot", action="store_true"); a.add_argument("--blur", action="append", default=[]); a.add_argument("--note", default="")
    b = sub.add_parser("withdraw"); b.add_argument("dir"); b.add_argument("id", type=int); b.add_argument("--reason", required=True)
    c = sub.add_parser("list"); c.add_argument("dir")
    x = ap.parse_args(argv)
    try:
        if x.cmd == "release":
            print(json.dumps(release(x.dir, x.id, x.file, x.viewed, x.no_marked_ballot, [b.split(",") for b in x.blur], x.note, children_checked=x.children_checked), indent=1))
        elif x.cmd == "withdraw":
            withdraw(x.dir, x.id, x.reason)
            print("withdrawn")
        else:
            for r in read(x.dir):
                print("%d | %s | %s | %s" % (r["id"], r["status"], r["public_name"], r["pu_code"]))
    except NeedsPerson as e:
        print(str(e))
        return 3
    except ValueError as e:
        print("Not done: %s" % e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
