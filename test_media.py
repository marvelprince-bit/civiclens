import io
import os

import intake as N
import media as MD
from PIL import Image
from test_intake import Base, FIELDS


def photo_with_hidden_data():
    im = Image.new("RGB", (200, 100), (200, 30, 30))
    for x in range(100, 140):
        for y in range(20, 60):
            im.putpixel((x, y), (0, 0, 0) if (x + y) % 2 else (255, 255, 255))
    ex = Image.Exif()
    ex[0x010F] = "SecretPhoneMaker"
    ex[0x0132] = "2027:01:16 09:30:00"
    b = io.BytesIO()
    im.save(b, "JPEG", exif=ex)
    return b.getvalue()


NONE = lambda d, jpeg: {"ok": True, "boxes": [], "reason": ""}


class Release(Base):
    def submit(self, data, publish=True):
        N.receive(self.d, dict(FIELDS), [data])
        if publish:
            N.decide(self.d, 1, "publish")

    def test_released_photo_has_no_hidden_data_and_keeps_the_original_fingerprint(self):
        raw = photo_with_hidden_data()
        self.assertIn(b"SecretPhoneMaker", raw)
        self.submit(raw)
        r = MD.release(self.d, 1, 0, viewed=True, no_marked_ballot=True, blurs=[(100, 20, 40, 40)], scanner=NONE)
        out = open(os.path.join(self.d, r["public_file"]), "rb").read()
        self.assertNotIn(b"SecretPhoneMaker", out)
        self.assertEqual(Image.open(io.BytesIO(out)).getexif().get(0x010F), None)
        self.assertNotEqual(out, raw)
        # the blurred region is no longer the checkerboard
        im = Image.open(io.BytesIO(out)).convert("L")
        vals = {im.getpixel((x, 40)) for x in range(105, 135)}
        self.assertGreater(len(vals), 1)
        self.assertLess(max(vals) - min(vals), 200)
        self.assertEqual(len(r["original_sha256"]), 64)
        self.assertTrue(os.path.exists(os.path.join(self.d, "archive", "objects", r["original_sha256"] + ".jpg")))

    def test_it_refuses_without_the_two_confirmations_or_before_review(self):
        self.submit(photo_with_hidden_data(), publish=False)
        with self.assertRaises(ValueError):
            MD.release(self.d, 1, 0, viewed=True, no_marked_ballot=True)
        N.decide(self.d, 1, "publish")
        with self.assertRaises(ValueError):
            MD.release(self.d, 1, 0, viewed=False, no_marked_ballot=True)
        with self.assertRaises(ValueError):
            MD.release(self.d, 1, 0, viewed=True, no_marked_ballot=False)
        with self.assertRaises(ValueError):
            MD.release(self.d, 1, 0, viewed=True, no_marked_ballot=True, blurs=[(900, 900, 5, 5)], scanner=NONE)

    def test_page_shows_the_file_and_a_withdrawal_leaves_a_trace(self):
        self.submit(photo_with_hidden_data())
        r = MD.release(self.d, 1, 0, viewed=True, no_marked_ballot=True, scanner=NONE)
        wrap = lambda t, ds, b, root, base, p, st, **k: b
        html = MD.page(self.d, "", "T", wrap, lambda x: str(x))["media.html"]
        self.assertIn("data/media/", html)
        self.assertIn("does not show that a picture or video is genuine", html)
        self.assertIn(r["original_sha256"], html)
        MD.withdraw(self.d, 1, "sent in error")
        self.assertFalse(os.path.exists(os.path.join(self.d, r["public_file"])))
        html = MD.page(self.d, "", "T", wrap, lambda x: str(x))["media.html"]
        self.assertIn("Withdrawn", html)
        self.assertIn("sent in error", html)
        self.assertTrue(os.path.exists(os.path.join(self.d, "archive", "objects", r["original_sha256"] + ".jpg")))


class Children(Base):
    def submit(self):
        N.receive(self.d, dict(FIELDS), [photo_with_hidden_data()])
        N.decide(self.d, 1, "publish")

    def test_a_child_found_by_the_scan_is_blurred_automatically(self):
        self.submit()
        r = MD.release(self.d, 1, 0, viewed=True, no_marked_ballot=True, scanner=lambda d, j: {"ok": True, "boxes": [(0.5, 0.2, 0.2, 0.4)], "reason": ""})
        out = open(os.path.join(self.d, r["public_file"]), "rb").read()
        im = Image.open(io.BytesIO(out)).convert("L")
        vals = {im.getpixel((x, 40)) for x in range(105, 135)}
        self.assertLess(max(vals) - min(vals), 200)
        row = MD.read(self.d)[0]
        self.assertEqual(row["auto_blurred"], 1)

    def test_when_the_check_cannot_be_completed_the_file_is_held_not_released_and_stays_viewable(self):
        self.submit()
        with self.assertRaises(MD.NeedsPerson):
            MD.release(self.d, 1, 0, viewed=True, no_marked_ballot=True, scanner=lambda d, j: {"ok": False, "boxes": [], "reason": "no provider could check this picture"})
        self.assertEqual(MD.read(self.d), [])
        db = MD.open_db(self.d)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM media_holds").fetchone()[0], 1)
        db.close()
        self.assertTrue(os.listdir(os.path.join(self.d, "archive", "objects")))
        # a person looks and releases
        r = MD.release(self.d, 1, 0, viewed=True, no_marked_ballot=True, children_checked=True)
        self.assertTrue(os.path.exists(os.path.join(self.d, r["public_file"])))

    def test_with_no_provider_configured_the_real_scan_holds_the_file(self):
        self.submit()
        res = MD.scan_children(self.d, b"\xff\xd8\xff")
        self.assertFalse(res["ok"])
