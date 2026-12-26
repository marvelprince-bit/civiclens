import io, json, os, unittest
from PIL import Image
import partners as N
import reported_totals as RT
import test_reported_totals as TR


def img(path, shade=0, size=(64, 64)):
    im = Image.new("L", size, 128)
    for x in range(size[0]):
        for y in range(size[1]):
            im.putpixel((x, y), (x * 4 + y * 2 + shade) % 256 if x > y else (x * y + shade) % 256)
    im.save(path)


class Posts(TR.Base):
    def setUp(self):
        super().setUp(); self.cn = N.open_db(self.d)
        self.a, self.b, self.c = [os.path.join(self.d, n) for n in ("a.png", "b.png", "c.png")]
        img(self.a); img(self.b); Image.new("L", (64, 64), 10).save(self.c)

    def test_the_same_photo_with_another_place_is_flagged_and_counted_once(self):
        r1 = N.add_post(self.cn, self.d, {"election": "pres2027", "url": "https://x.com/u/1", "image_path": self.a, "state": "Benue", "lga": "Gboko", "ward": "Ward A", "date": "2027-01-16"})
        self.assertEqual((r1["flag"], r1["copy_of"]), ("", None))
        r2 = N.add_post(self.cn, self.d, {"election": "pres2027", "url": "https://x.com/u/2", "image_path": self.b, "state": "Kano", "lga": "Fagge", "ward": "Ward Z", "date": "2027-01-16"})
        self.assertIn("different place", r2["flag"]); self.assertEqual(r2["copy_of"], 1)
        N.export(self.cn, self.d)
        s = json.load(open(os.path.join(self.d, "public", "intake_summary.json")))["channels"][0]
        self.assertEqual((s["items"], s["distinct_after_removing_copies"], s["flagged_for_a_person_to_look_at"]), (2, 1, 1))

    def test_every_ward_of_a_sheet_is_filed(self):
        self.units(); db = N.open_db(self.d)
        n = N.add_partner_sheet(db, self.d, "pres2027", "Some Party", "party", "state,lga,ward,APC,LP,valid\nBenue,Gboko,Ward A,450,300,900\nBenue,Gboko,Ward B,410,310,800\n")
        self.assertEqual((n["filed"], n["refused"]), (2, []))

    def test_a_different_photo_is_not_flagged_and_logins_are_refused(self):
        N.add_post(self.cn, self.d, {"election": "pres2027", "url": "https://x.com/u/1", "image_path": self.a, "state": "Benue"})
        r = N.add_post(self.cn, self.d, {"election": "pres2027", "url": "https://x.com/u/3", "image_path": self.c, "state": "Kano"})
        self.assertEqual((r["flag"], r["copy_of"]), ("", None))
        with self.assertRaises(Exception): N.add_post(self.cn, self.d, {"election": "pres2027", "url": "https://x.com/login?next=1"})
        with self.assertRaises(Exception): N.add_post(self.cn, self.d, {"election": "pres2027", "url": "ftp://x.com/a"})

    def test_a_party_sheet_is_filed_as_reported_with_no_party_name_public_and_bad_rows_are_listed(self):
        db = self.units()
        db = N.open_db(self.d)
        n = N.add_partner_sheet(db, self.d, "pres2027", "Some Party", "party", "state,lga,ward,APC,LP,valid\nBenue,Gboko,Ward A,450,300,900\nBenue,Gboko,Ward B,x,3,4\n")
        self.assertEqual((n["rows"], n["filed"], len(n["refused"])), (2, 1, 1))
        s = RT.status(db, "pres2027", "ward", "Benue", "Gboko", "Ward A")
        self.assertEqual(s["status"], "reported"); self.assertEqual(s["sets"][0]["totals"]["votes for APC"], 450)
        N.export(db, self.d)
        pub = open(os.path.join(self.d, "public", "intake_summary.json")).read()
        self.assertNotIn("Some Party", pub)
        self.assertTrue(all("Some Party" not in str(r) for r in db.execute("SELECT url FROM rt_reports").fetchall()))


if __name__ == "__main__":
    unittest.main()


class Pages(unittest.TestCase):
    def test_election_night_page_reads_the_twin_and_escapes_text_and_the_notice_and_rigger_pages_render(self):
        import tempfile, shutil
        import civiclens_site as S
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d, True)
        json.dump({"elections": {"pres2027": {"coverage_overall": {"units_in_list": 3, "units_with_inec_form": 2}, "missing_form_clock": {"note": "1 unit has no form"},
                                                "wards": [{"area": "Benue / Gboko / A<b>", "uncertainty": "partial", "prediction": {"kind": "range", "valid_lower": 400, "valid_upper": 900}}]}}}, open(d + "/twin.json", "w"))
        h = S.election_night_body(d)
        self.assertIn("2 of 3", h); self.assertIn("at least 400 valid votes, at most 900", h); self.assertIn("A&lt;b&gt;", h); self.assertNotIn("<b>", h)
        self.assertIn("Every sheet will be checked", S.NOTICE_BODY)
        json.dump({"generated": "2027-01-01T00:00:00Z", "probes": 5, "escapes": [{"probe": "x", "attack": "y"}]}, open(d + "/rigger.json", "w"))
        self.assertIn("1 got through", S.rigger_body(d))
