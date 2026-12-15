import csv
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

import investigator as inv
import intake as N
import irev as I
import verify_chain
import civiclens_site as site

JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 40 + b"jpeg-bytes-one"
JPG2 = b"\xff\xd8\xff\xe0" + b"\x00" * 40 + b"jpeg-bytes-two"
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 40
FIELDS = {"election": "ekiti-governorship-2026", "pu_code": "13/02/03/005", "category": "form_differs", "description": "The form on the portal has a different total from the one I photographed."}


def multipart(fields, files, boundary="XBOUNDARYX"):
    b = b""
    for k, v in fields.items():
        b += ("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" % (boundary, k, v)).encode()
    for i, data in enumerate(files):
        b += ("--%s\r\nContent-Disposition: form-data; name=\"files\"; filename=\"f%d.bin\"\r\nContent-Type: application/octet-stream\r\n\r\n" % (boundary, i)).encode() + data + b"\r\n"
    b += ("--%s--\r\n" % boundary).encode()
    return b, "multipart/form-data; boundary=%s" % boundary


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        with open(os.path.join(os.path.dirname(__file__), "sources.starter.json"), encoding="utf-8") as fh:
            conf = json.load(fh)
        with open(os.path.join(self.d, "sources.json"), "w", encoding="utf-8") as fh:
            json.dump(conf, fh)

    def db(self):
        return N.open_db(self.d)

    def rows(self, sql, *a):
        db = self.db()
        try:
            return [dict(r) for r in db.execute(sql, a)]
        finally:
            db.close()


class Receive(Base):
    def test_sniff_goes_by_content_not_name(self):
        self.assertEqual(N.sniff(JPG), (".jpg", "image"))
        self.assertEqual(N.sniff(MP4), (".mp4", "video"))
        self.assertEqual(N.sniff(b"\x89PNG\r\n\x1a\n" + b"0" * 20), (".png", "image"))
        self.assertEqual(N.sniff(b"%PDF-1.7 x"), (".pdf", "document"))
        self.assertIsNone(N.sniff(b"MZ\x90\x00 program"))
        self.assertIsNone(N.sniff(b"<html><script>"))

    def test_stored_unchanged_fingerprinted_and_only_the_fingerprint_enters_the_history(self):
        receipt, fp = N.receive(self.d, dict(FIELDS), [JPG, MP4])
        self.assertTrue(os.path.exists(os.path.join(self.d, "archive", "objects", inv.sha_bytes(JPG) + ".jpg")))
        with open(os.path.join(self.d, "archive", "objects", inv.sha_bytes(MP4) + ".mp4"), "rb") as fh:
            self.assertEqual(fh.read(), MP4)
        with open(os.path.join(self.d, "public", "changelog.jsonl"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn(fp, text)
        self.assertNotIn("13/02/03/005", text)
        self.assertNotIn("different total", text)
        self.assertTrue(verify_chain.check(text)["ok"])
        self.assertEqual(self.rows("SELECT status FROM submissions")[0]["status"], "received")

    def test_receipt_proves_the_submission_and_only_its_hash_is_stored(self):
        receipt, fp = N.receive(self.d, dict(FIELDS), [JPG])
        s = N.receipt_status(self.d, receipt)
        self.assertEqual(s["fingerprint"], fp)
        self.assertEqual(s["status"], "received")
        self.assertIsNone(N.receipt_status(self.d, "not-a-code"))
        blob = json.dumps(self.rows("SELECT * FROM submissions"))
        self.assertNotIn(receipt, blob)

    def test_refusals_have_plain_reasons(self):
        bad = [({**FIELDS, "pu_code": "abc"}, [JPG]), ({**FIELDS, "category": "x"}, [JPG]), ({**FIELDS, "election": ""}, [JPG]), (dict(FIELDS), []),
               (dict(FIELDS), [b"MZ\x90\x00program"]), (dict(FIELDS), [JPG] * 6)]
        for f, files in bad:
            with self.assertRaises(ValueError):
                N.receive(self.d, f, files)
        self.assertEqual(self.rows("SELECT COUNT(*) c FROM submissions")[0]["c"], 0)

    def test_personal_data_in_the_description_is_removed(self):
        N.receive(self.d, {**FIELDS, "description": "Call me on +234 803 123 4567 or mail me at a.person@example.com"}, [JPG])
        d = self.rows("SELECT description FROM submissions")[0]["description"]
        self.assertNotIn("803 123", d)
        self.assertNotIn("a.person@example.com", d)


class Links(Base):
    def test_a_link_to_a_public_post_can_be_sent_with_or_without_files_and_is_never_fetched(self):
        receipt, fp = N.receive(self.d, {**FIELDS, "source_url": "https://social.example/user/status/123"}, [])
        self.assertEqual(N.receipt_status(self.d, receipt)["files"], [])
        N.receive(self.d, {**FIELDS, "source_url": "https://social.example/user/status/124"}, [JPG])
        self.assertEqual([r["source_url"] for r in self.rows("SELECT source_url FROM submissions ORDER BY id")],
                         ["https://social.example/user/status/123", "https://social.example/user/status/124"])

    def test_bad_links_and_empty_submissions_are_refused(self):
        for bad in ("javascript:alert(1)", "ftp://x.example/a", "https://a b.example", "social.example/post", "https://x.example/" + "a" * 400):
            with self.assertRaises(ValueError):
                N.receive(self.d, {**FIELDS, "source_url": bad}, [JPG])
        with self.assertRaises(ValueError):
            N.receive(self.d, dict(FIELDS), [])

    def test_the_link_is_part_of_the_fingerprint_and_is_published_only_after_review(self):
        _, fp1 = N.receive(self.d, {**FIELDS, "source_url": "https://social.example/a"}, [JPG])
        with open(os.path.join(self.d, "public", "changelog.jsonl"), encoding="utf-8") as fh:
            self.assertNotIn("social.example", fh.read())
        N.decide(self.d, 1, "publish")
        with open(os.path.join(self.d, "public", "results", "submissions.csv"), encoding="utf-8") as fh:
            row = list(csv.DictReader(fh))[0]
        self.assertEqual(row["source_url"], "https://social.example/a")
        site.build(self.d, today="2026-12-11")
        with open(os.path.join(self.d, "site", "submissions.html"), encoding="utf-8") as fh:
            self.assertIn("not fetched or checked by CivicLens", fh.read())


class Review(Base):
    def setUp(self):
        super().setUp()
        N.receive(self.d, dict(FIELDS), [JPG])
        N.receive(self.d, {**FIELDS, "pu_code": "13/02/03/006"}, [JPG2])

    def test_pending_then_publish_shows_the_record_never_the_files(self):
        self.assertEqual(len(N.pending(self.d)), 2)
        self.assertEqual(N.decide(self.d, 1, "publish", description="The total on the portal form differs from my photo."), "published")
        with open(os.path.join(self.d, "public", "results", "submissions.csv"), encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["pu_code"], "13/02/03/005")
        self.assertIn("Preliminary", rows[0]["level"])
        self.assertEqual(rows[0]["description"], "The total on the portal form differs from my photo.")
        self.assertIn(inv.sha_bytes(JPG), rows[0]["files"])
        self.assertEqual(len(N.pending(self.d)), 1)
        with open(os.path.join(self.d, "public", "changelog.jsonl"), encoding="utf-8") as fh:
            self.assertTrue(verify_chain.check(fh.read())["ok"])
        pub = os.path.join(self.d, "public")
        for root, _, names in os.walk(pub):
            for n in names:
                self.assertFalse(n.endswith((".jpg", ".mp4")), n)

    def test_hold_and_reject_do_not_publish(self):
        N.decide(self.d, 1, "hold", note="need to check")
        N.decide(self.d, 2, "reject")
        with open(os.path.join(self.d, "public", "results", "submissions.csv"), encoding="utf-8") as fh:
            self.assertEqual(list(csv.DictReader(fh)), [])
        self.assertEqual([r["id"] for r in N.pending(self.d)], [1])
        self.assertEqual(self.rows("SELECT status FROM submissions ORDER BY id")[1]["status"], "rejected")

    def test_show_lists_the_files_and_the_published_form_for_comparison(self):
        r = N.show(self.d, 1)
        self.assertEqual(r["files"][0]["sha256"], inv.sha_bytes(JPG))
        self.assertTrue(os.path.exists(r["stored_at"][0]))
        self.assertIsNone(r["published_form"])

    def test_two_separate_submissions_are_counted_not_trusted(self):
        N.receive(self.d, dict(FIELDS), [JPG2])
        N.decide(self.d, 1, "publish")
        N.decide(self.d, 3, "publish")
        lv = N.read_published(self.d)[0]["level"]
        self.assertTrue(lv.startswith("Preliminary: 2 separate"))

    def test_same_form_twice_is_established_only_when_inecs_own_listing_shows_it(self):
        text = {"success": True, "election": {"full_name": "Governorship election - 2026-06-20 - EKITI"}, "data": []}
        for code, pid in (("13/02/03/005", 36922), ("13/02/03/001", 36918)):
            text["data"].append({"polling_unit_id": pid, "pu_code": code, "name": "X", "polling_unit": {"lga": {"name": "EFON"}, "ward": {"name": "EFON III"}},
                                 "document": {"_id": "a" + str(pid), "url": "https://inc-s3-cache.incportals.com/cached/express/results/2985/13/244/2812/36912/same.jpg", "updated_at": "2026-06-20T10:00:00.000Z"}})
        f = os.path.join(self.d, "w.txt")
        with open(f, "w", encoding="utf-8") as fh:
            json.dump(text, fh)
        with open(os.path.join(self.d, "sources.json"), encoding="utf-8") as fh:
            conf = json.load(fh)
        conf["results"]["form_hosts"] = ["inc-s3-cache.incportals.com"]
        with open(os.path.join(self.d, "sources.json"), "w", encoding="utf-8") as fh:
            json.dump(conf, fh)
        I.ingest(self.d, [f], "ekiti-governorship-2026")
        N.receive(self.d, {**FIELDS, "category": "same_form_twice"}, [JPG])
        N.decide(self.d, 3, "publish")
        self.assertTrue(N.read_published(self.d)[0]["level"].startswith("Established"))


class SitePage(Base):
    def test_page_shows_published_records_and_never_a_file_or_unreviewed_item(self):
        N.receive(self.d, dict(FIELDS), [JPG])
        N.receive(self.d, {**FIELDS, "pu_code": "13/02/03/006"}, [JPG2])
        N.decide(self.d, 1, "publish", description="Total differs from my photo.")
        site.build(self.d, today="2026-12-11")
        out = os.path.join(self.d, "site")
        with open(os.path.join(out, "submissions.html"), encoding="utf-8") as fh:
            html = fh.read()
        self.assertIn("13/02/03/005", html)
        self.assertIn("Total differs from my photo.", html)
        self.assertNotIn("13/02/03/006", html)
        self.assertIn("not open yet", html)
        for root, _, names in os.walk(out):
            for n in names:
                self.assertFalse(n.endswith((".jpg", ".mp4")), n)
        with open(os.path.join(out, "changes.html"), encoding="utf-8") as fh:
            self.assertIn("submission", fh.read().lower())

    def test_page_exists_with_nothing_submitted(self):
        db = N.open_db(self.d)
        try:
            inv.publish(db, self.d, "election", "operator")
        finally:
            db.close()
        site.build(self.d, today="2026-12-11")
        with open(os.path.join(self.d, "site", "submissions.html"), encoding="utf-8") as fh:
            self.assertIn("No submissions have been published yet", fh.read())


class Http(Base):
    def setUp(self):
        super().setUp()
        self.srv = N.Server(("127.0.0.1", 0), self.d)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.base = "http://127.0.0.1:%d" % self.srv.server_address[1]

    def post(self, path, body, ctype):
        req = urllib.request.Request(self.base + path, data=body, headers={"Content-Type": ctype}, method="POST")
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.read().decode("utf-8"), r.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8"), e.headers

    def get(self, path):
        try:
            with urllib.request.urlopen(self.base + path) as r:
                return r.status, r.read().decode("utf-8"), r.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8"), e.headers

    def test_form_page_and_safe_headers(self):
        code, body, h = self.get("/")
        self.assertEqual(code, 200)
        self.assertIn("Send evidence", body)
        self.assertIn("default-src 'none'", h["Content-Security-Policy"])
        self.assertEqual(h["X-Content-Type-Options"], "nosniff")
        self.assertIn("no-store", h["Cache-Control"])

    def test_a_person_can_send_files_and_check_the_receipt(self):
        b, ct = multipart(FIELDS, [JPG, MP4])
        code, body, _ = self.post("/submit", b, ct)
        self.assertEqual(code, 200)
        self.assertIn("Received", body)
        receipt = [row for row in self.rows("SELECT fingerprint FROM submissions")][0]["fingerprint"]
        self.assertIn(receipt, body)
        import re
        code_text = re.search(r"font-size:20px'>([A-Za-z0-9_-]+)<", body).group(1)
        c2, body2, _ = self.post("/receipt", ("code=%s" % code_text).encode(), "application/x-www-form-urlencoded")
        self.assertIn("received", body2)
        self.assertIn("Files are never published", body2)

    def test_a_refusal_keeps_what_the_person_typed_and_says_why(self):
        b, ct = multipart({**FIELDS, "pu_code": "oops"}, [JPG])
        code, body, _ = self.post("/submit", b, ct)
        self.assertEqual(code, 400)
        self.assertIn("polling unit code must look like", body)
        self.assertIn("ekiti-governorship-2026", body)

    def test_html_in_fields_is_escaped(self):
        b, ct = multipart({**FIELDS, "pu_code": "<script>alert(1)</script>"}, [JPG])
        code, body, _ = self.post("/submit", b, ct)
        self.assertNotIn("<script>alert(1)</script>", body)

    def test_too_large_is_refused(self):
        with open(os.path.join(self.d, "sources.json"), encoding="utf-8") as fh:
            conf = json.load(fh)
        conf["intake"] = {"max_total_mb": 1}
        with open(os.path.join(self.d, "sources.json"), "w", encoding="utf-8") as fh:
            json.dump(conf, fh)
        b, ct = multipart(FIELDS, [JPG + b"0" * (2 * 1024 * 1024)])
        code, _, _ = self.post("/submit", b, ct)
        self.assertEqual(code, 413)

    def test_daily_limit_per_connection(self):
        with open(os.path.join(self.d, "sources.json"), encoding="utf-8") as fh:
            conf = json.load(fh)
        conf["intake"] = {"max_per_ip_per_day": 2}
        with open(os.path.join(self.d, "sources.json"), "w", encoding="utf-8") as fh:
            json.dump(conf, fh)
        codes = []
        for i in range(3):
            b, ct = multipart(FIELDS, [JPG + bytes([i])])
            codes.append(self.post("/submit", b, ct)[0])
        self.assertEqual(codes, [200, 200, 429])

    def test_no_address_serves_a_stored_file_and_no_network_address_is_stored(self):
        b, ct = multipart(FIELDS, [JPG])
        self.post("/submit", b, ct)
        sha = inv.sha_bytes(JPG)
        for p in ("/archive/objects/%s.jpg" % sha, "/%s.jpg" % sha, "/ledger.sqlite", "/sources.json"):
            self.assertEqual(self.get(p)[0], 404, p)
        with open(os.path.join(self.d, "ledger.sqlite"), "rb") as fh:
            self.assertNotIn(b"127.0.0.1", fh.read())


if __name__ == "__main__":
    unittest.main()
