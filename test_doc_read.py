import shutil
import tempfile
import json, os, shutil, sqlite3, tempfile, unittest
import doc_read as DR
from PIL import Image, ImageDraw, ImageFont
from reportlab.pdfgen import canvas


def text_pdf(path, lines):
    c = canvas.Canvas(path)
    y = 800
    for ln in lines:
        c.setFont("Helvetica", 14); c.drawString(60, y, ln); y -= 28
    c.save()


def image_pdf(path, lines):
    im = Image.new("RGB", (1240, 1754), "white")
    dr = ImageDraw.Draw(im)
    try:
        f = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 40)
    except OSError:
        f = ImageFont.load_default()
    y = 120
    for ln in lines:
        dr.text((100, y), ln, fill="black", font=f); y += 80
    im.save(path, "PDF", resolution=150)


class Official(unittest.TestCase):
    def setUp(self):
        self.src = tempfile.mkdtemp(); self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.src, True); self.addCleanup(shutil.rmtree, self.d, True)

    def nums(self):
        db = DR.open_db(self.d)
        try:
            return {(r["value"], r["status"]) for r in db.execute("SELECT value, status FROM dr_numbers")}
        finally:
            db.close()

    def test_numbers_both_readings_give_are_agreed_and_a_one_sided_number_is_held(self):
        rows = DR.compare("APC 1,234 votes\nPDP 567\nTotal 1,801", "APC 1,234 votes\nPDP 587\nTotal 1,801")
        got = {(v, s) for v, s, *_ in rows}
        self.assertIn((1234, "agreed"), got); self.assertIn((1801, "agreed"), got)
        self.assertIn((567, "disputed"), got); self.assertIn((587, "disputed"), got)       # a misread digit is never used

    def test_repeated_numbers_are_counted_not_merged(self):
        rows = {v: (s, a, b) for v, s, a, b, _ in DR.compare("10\n10\n10", "10\n10")}
        self.assertEqual(rows[10][0], "disputed")                                            # one reading saw it three times, the other twice

    def test_a_pdf_with_a_text_layer_is_read_twice_independently(self):
        text_pdf(os.path.join(self.src, "sheet.pdf"), ["Registered voters 4,521,300", "Valid votes 1,234,567", "Rejected votes 8,910"])
        s = DR.ingest(self.src, self.d, "official", workers=1)
        self.assertEqual(s["processed"], 1)
        n = self.nums()
        self.assertIn((1234567, "agreed"), n); self.assertIn((4521300, "agreed"), n)
        db = DR.open_db(self.d)
        readers = {r[0] for r in db.execute("SELECT reader FROM dr_pages")}
        weak = db.execute("SELECT MAX(weakly_independent) FROM dr_pages").fetchone()[0]
        db.close()
        self.assertEqual(readers, {"layer", "ocr"}); self.assertEqual(weak, 0)

    def test_a_scan_without_a_text_layer_is_marked_weakly_independent(self):
        image_pdf(os.path.join(self.src, "scan.pdf"), ["Valid votes 1,234,567", "Rejected votes 8,910"])
        DR.ingest(self.src, self.d, "official", workers=1)
        db = DR.open_db(self.d)
        weak = db.execute("SELECT MAX(weakly_independent) FROM dr_pages").fetchone()[0]
        db.close()
        self.assertEqual(weak, 1)
        self.assertEqual(DR.export(DR.open_db(self.d), self.d)["pages_with_only_weakly_independent_readings"], 1)

    def test_idempotent_write_once_and_verifiable(self):
        text_pdf(os.path.join(self.src, "a.pdf"), ["Total 9,999"])
        DR.ingest(self.src, self.d, "official", workers=1)
        s2 = DR.ingest(self.src, self.d, "official", workers=1)
        self.assertEqual(s2["processed"], 0)
        db = DR.open_db(self.d)
        with self.assertRaises(sqlite3.DatabaseError):
            db.execute("UPDATE dr_numbers SET value=1")
        with self.assertRaises(sqlite3.DatabaseError):
            db.execute("DELETE FROM dr_pages")
        db.close()
        self.assertEqual(DR.verify(self.d, self.src), [])
        with open(os.path.join(self.src, "a.pdf"), "ab") as fh:
            fh.write(b"\n%tampered")
        self.assertTrue(DR.verify(self.d, self.src))

    def test_a_broken_pdf_is_reported_not_fatal_and_the_rest_continue(self):
        open(os.path.join(self.src, "bad.pdf"), "wb").write(b"not a pdf")
        text_pdf(os.path.join(self.src, "ok.pdf"), ["Total 42,000"])
        s = DR.ingest(self.src, self.d, "official", workers=1)
        self.assertEqual(s["processed"] + len(s["failed"]), 2)
        self.assertIn((42000, "agreed"), self.nums())


class Observer(unittest.TestCase):
    def test_sentences_with_a_count_and_a_topic_are_indexed_and_nothing_private_is_exported(self):
        src, d = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, src, True); self.addCleanup(shutil.rmtree, d, True)
        text_pdf(os.path.join(src, "rep.pdf"), ["Turnout was 27 percent of 93 million registered voters in the election.", "The mission thanks the staff.", "BVAS failed at 1,200 polling units."])
        DR.ingest(src, d, "observer", workers=1)
        db = DR.open_db(d)
        topics = {r[0] for r in db.execute("SELECT topic FROM dr_statements")}
        db.close()
        self.assertTrue({"turnout", "registered_voters", "technology", "polling_units"} <= topics)
        out = json.load(open(os.path.join(d, "public", "documents_summary.json")))
        self.assertNotIn("registered voters in the election", json.dumps(out))              # counts only, never the third-party sentence
        self.assertEqual(out["observer_reports_read"], 1)

class Recompute(unittest.TestCase):
    def test_old_readings_are_rescored_with_the_current_parser_and_the_old_db_is_untouched(self):
        a, b = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, a, True); self.addCleanup(shutil.rmtree, b, True)
        db = DR.open_db(a)
        db.execute("INSERT INTO dr_docs VALUES('s','x.pdf','official',1,1,'t','')")
        for reader, text in (("layer", "N582, 000 awarded"), ("ocr", "N582, 000 awarded")):
            db.execute("INSERT INTO dr_pages VALUES('s',1,?,?,?,?,0)", (reader, len(text), DR.sha_bytes(text.encode()), text))
        db.execute("INSERT INTO dr_numbers(sha256,page,value,status,layer_count,ocr_count,context) VALUES('s',1,0,'agreed',1,1,'N582, 000 awarded')")
        db.commit(); db.close()
        out = DR.recompute(a, b)
        self.assertEqual((out["agreed_zero_before"], out["agreed_zero_after"], out["agreed_values_dropped"], out["agreed_values_new"]), (1, 0, 1, 1))
        old = DR.open_db(a)
        self.assertEqual(old.execute("SELECT value FROM dr_numbers").fetchall()[0][0], 0)     # the old table is kept as it was
        new = DR.open_db(b)
        self.assertEqual([r[0] for r in new.execute("SELECT value FROM dr_numbers WHERE status='agreed'")], [582000])


class BrokenGroups(unittest.TestCase):
    def test_a_thousands_group_split_by_a_space_is_one_number_not_zero(self):
        for text in ("N582, 000 spent", "N582,000 spent", "\u20a6582 , 000"):
            self.assertEqual([v for v, _ in DR.numbers(text)], [582000], text)
        self.assertEqual([v for v, _ in DR.numbers("N1, 234, 567")], [1234567])
        self.assertEqual([v for v, _ in DR.numbers("total 9, 000, 000")], [9000000])
        self.assertEqual([v for v, _ in DR.numbers("valid votes 2000, the officer announced")], [2000])         # a figure followed by a comma is still a figure
        self.assertEqual([v for v, _ in DR.numbers("450 votes, 2000 valid")], [450, 2000])

    def test_a_bare_zero_fragment_is_never_counted_as_a_figure(self):
        self.assertEqual(DR.numbers("582 000"), [])                              # could be 582,000 or two numbers: nothing is guessed
        self.assertEqual(DR.numbers("total 1, 234, 567"), [])                  # "12, 345" without a currency mark or 000: two numbers or one, so neither is used
        self.assertEqual(DR.numbers("10, 250 units"), [])

    def test_the_two_readings_agree_on_the_real_value_and_not_on_zero(self):
        rows = DR.compare("N582,000 awarded", "N582, 000 awarded")
        self.assertEqual([(r[0], r[1]) for r in rows], [(582000, "agreed")])
        self.assertNotIn(0, [r[0] for r in rows])


if __name__ == "__main__":
    unittest.main()