import io, json, os, sqlite3, tempfile, unittest
from unittest.mock import patch
from types import SimpleNamespace
from PIL import Image
import ai_reader as AI
import formvision as FV
import intake, reading_queue, refset


def make(fmt="PNG", **kwargs):
    buf = io.BytesIO()
    Image.new("RGB", (72, 120), "white").save(buf, fmt, **kwargs)
    return buf.getvalue()


class Vision(unittest.TestCase):
    def test_formats(self):
        for fmt in ("JPEG", "PNG", "WEBP", "HEIF", "AVIF", "TIFF", "BMP", "GIF", "PDF"):
            with self.subTest(fmt=fmt):
                b = make(fmt)
                self.assertIsNotNone(intake.sniff(b))
                data, mime = FV.prepare(b)
                self.assertIn(mime, ("image/png", "image/jpeg"))
                Image.open(io.BytesIO(data)).verify()

    def test_orientation(self):
        ex = Image.Exif()
        ex[274] = 6
        data, _ = FV.prepare(make("JPEG", exif=ex))
        self.assertEqual(Image.open(io.BytesIO(data)).size, (120, 72))

    def test_no_silent_first_page(self):
        for fmt in ("TIFF", "PDF"):
            with self.assertRaises(ValueError):
                FV.prepare(make(fmt, save_all=True, append_images=[Image.new("RGB",(60,60))]))

    def test_corrupt(self):
        with self.assertRaises(OSError):
            FV.prepare(b"not an image")

    def test_retry_accepts_only_agreement_without_a_contrary_digit(self):
        readers = [SimpleNamespace(model=m,name=m) for m in "ab"]
        task = dict(title="test", cols=["V"], rows=list("ABCDE"), total="E")
        keys = AI._keys(task)
        def read(p, image, mime, task, keys=None):
            orig = ([None, 14, 17, 11, None] if p.model=="a" else [None, 15, 17, 12, None])
            vals = orig if keys is None else [42, 14, 99, 12, 1 if p.model=="a" else 2]
            return dict(zip(AI._keys(task), vals)), "raw", "prompt"
        data = make("TIFF")
        with patch.object(AI, "providers_from", return_value=(readers,None)), patch.object(AI, "read_cells",read):
            rec = AI.run(data, "image/tiff", task, {"enhanced_retry":True}, table_checks=False)
        self.assertEqual(rec["enhanced_retry"]["recovered"], ["A|V"])
        self.assertEqual(rec["values"]["C"]["V"],17)
        self.assertEqual(rec["unresolved"], ["B|V","D|V","E|V"])
        self.assertEqual(rec["image_sha256"], FV.digest(data))

    def test_queue(self):
        db = sqlite3.connect(":memory:")
        db.executescript("CREATE TABLE machine_tally(form_sha256,election,pu_code,status,record,checks); INSERT INTO machine_tally VALUES('f','e','p','failed',NULL,NULL)")
        self.assertEqual(next(reading_queue.exceptions(db))["reasons"],["failed"])

    def test_human_comparison_counts_blanks(self):
        ref = {"1":{"A":{"FIGURE":5},"B":{"FIGURE":9}}}
        with tempfile.TemporaryDirectory() as d:
            for name, obj in [("reference",dict(values=ref)),("blind_predictions",dict(values={"1":{"A":{"FIGURE":6}}},reference_hash=refset.reference_hash(ref)))]:
                with open(os.path.join(d,name+".json"),"w") as f:
                    json.dump(obj,f)
            p = os.path.join(d,"blind.csv")
            with open(p,"w") as f:
                f.write("id,A,B\n1,5,9\n")
            scores = refset.compare_blind(d,p)
            self.assertEqual(scores["AI"],dict(correct=0,wrong=1,unread=1,perfect_forms=0))
            self.assertEqual(scores["human"]["perfect_forms"],1)
