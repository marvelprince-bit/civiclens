import http.server
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import unittest

import investigator as inv
import irev as I
import verify_chain
import civiclens_site as site

# The ten units of Efon III ward (Ekiti governorship 2026) exactly as INEC's portal listed them in the file the operator saved:
# (polling_unit_id, code, name, document id, file path number, file code, uploaded at)
UNITS = [
    (36922, "13/02/03/005", "FRONT OF AJE IJOFI - IJOFI", "6a37022424ae14113457e81d", 36912, "1774baf8-1335-4478-aba6-7a530f892c68", "2026-06-20T21:12:04.766Z"),
    (36918, "13/02/03/001", "IN FRONT OF EGBEKUNLE'S HOUSE - APARE", "6a36f78a24ae14113457d2c8", 36908, "f7eecaad-5193-429a-88ac-0c00054c1316", "2026-06-20T20:26:50.897Z"),
    (36926, "13/02/03/009", "FRONT OF BELLO'S HOUSE - IDAGBA   II", "6a36f76d24ae14113457d198", 36916, "b4a7f4ad-f238-4016-b03c-1701a7f08aa6", "2026-06-20T20:26:21.674Z"),
    (36921, "13/02/03/004", "FRONT OF OLA'S HOUSE - OGBONTITUN", "6a36cf7e24ae1411345798f2", 36911, "6e4c0a37-a8af-4e14-ae57-58154b26dd90", "2026-06-20T17:35:58.353Z"),
    (36919, "13/02/03/002", "ST. PATRICK'S SCH.   I - ISAJA", "6a36cf5224ae141134578d5c", 36909, "94ea9e75-4e83-4f96-b33e-00633d99b794", "2026-06-20T17:35:14.759Z"),
    (36923, "13/02/03/006", "FRONT OF OLOBO'S HOUSE - ITAOSUN", "6a36cf4024ae141134578789", 36913, "0fece48e-c241-4cd7-b86a-10576678a06e", "2026-06-20T17:34:56.474Z"),
    (36924, "13/02/03/007", "FRONT OF OLADAPO'S HOUSE - WALEMISORO", "6a36cf2724ae141134577fe3", 36914, "d8de0ee1-0bfc-4c1b-9f2e-919ec8b4b364", "2026-06-20T17:34:31.683Z"),
    (36927, "13/02/03/010", "FRONT OF GBADA'S HOUSE - IDAGBA   III", "6a36cf0d24ae141134577b2a", 36917, "6ed1e57b-3a98-4d78-bd4d-b9c3d79e596b", "2026-06-20T17:34:05.255Z"),
    (36920, "13/02/03/003", "ST. PATRICK'S SCH.  II - ISAJA", "6a36ced224ae1411345767a3", 36910, "b0901e54-cc95-487f-acdb-3535f0c771cb", "2026-06-20T17:33:06.093Z"),
    (36925, "13/02/03/008", "MOTOR PARK - IDAGBA  I", "6a36b36424ae141134573127", 36915, "5d3f9f64-7988-4cf8-bf00-4d9feeca4860", "2026-06-20T15:36:04.824Z"),
]
HOST = "https://inc-s3-cache.incportals.com"


def ward_file(units=UNITS, host=HOST, drop_doc=()):
    data = []
    for pid, code, name, doc, num, fcode, up in units:
        item = {"polling_unit_id": pid, "pu_code": code, "name": name,
                "polling_unit": {"name": name, "pu_code": code, "lga": {"name": "EFON", "code": "02"}, "ward": {"name": "EFON    III", "code": "03"}},
                "ward": {"name": "EFON    III"}, "lga": "5f0f398a4d89fc3a883de1b3"}
        if code not in drop_doc:
            item["document"] = {"external": True, "status": 1, "_id": doc, "url": "%s/cached/express/results/2985/13/244/2812/%d/%s.jpg" % (host, num, fcode), "updated_at": up}
        data.append(item)
    return json.dumps({"success": True, "request_time": 1797034633702, "data": data,
                       "election": {"full_name": "Governorship election - 2026-06-20 - EKITI", "election_id": 5001}})


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        with open(os.path.join(os.path.dirname(__file__), "sources.starter.json"), encoding="utf-8") as fh:
            conf = json.load(fh)
        conf["results"]["form_hosts"] = ["inc-s3-cache.incportals.com"]
        with open(os.path.join(self.d, "sources.json"), "w", encoding="utf-8") as fh:
            json.dump(conf, fh)
        self.f = os.path.join(self.d, "ward1.txt")
        self.put(self.f, ward_file())

    def put(self, path, text):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def db(self):
        db = I.open_db(self.d)
        return db


class Ingest(Base):
    def test_reads_every_unit_and_keeps_the_saved_file_unchanged(self):
        s = I.ingest(self.d, [self.f], "ekiti-gov-2026")
        self.assertEqual((s["files"], s["units_new"], s["entries_rejected"]), (1, 10, 0))
        with open(self.f, "rb") as fh:
            sha = inv.sha_bytes(fh.read())
        self.assertTrue(os.path.exists(os.path.join(self.d, "archive", "objects", sha + ".json")))
        res = I.read_forms(self.d)["ekiti-gov-2026"]
        self.assertEqual(len(res["units"]), 10)
        u = {x["pu_code"]: x for x in res["units"]}["13/02/03/005"]
        self.assertEqual(u["ward"], "EFON III")
        self.assertEqual(u["uploaded_at"], "2026-06-20T21:12:04.766Z")
        self.assertTrue(u["form_url"].endswith("1774baf8-1335-4478-aba6-7a530f892c68.jpg"))

    def test_same_file_twice_changes_nothing(self):
        I.ingest(self.d, [self.f], "e")
        s = I.ingest(self.d, [self.f], "e")
        self.assertEqual((s["files"], s["already_stored"], s["units_new"]), (0, 1, 0))

    def test_a_folder_is_accepted(self):
        sub = os.path.join(self.d, "saved")
        os.makedirs(sub)
        shutil.copy(self.f, os.path.join(sub, "a.txt"))
        self.assertEqual(I.ingest(self.d, [sub], "e")["units_new"], 10)

    def test_changed_link_and_reupload_are_new_versions_and_reported(self):
        I.ingest(self.d, [self.f], "e")
        u2 = list(UNITS)
        u2[0] = (36922, "13/02/03/005", u2[0][2], u2[0][3], 36912, "aaaaaaaa-1335-4478-aba6-7a530f892c68", "2026-06-21T01:00:00.000Z")
        u2[1] = (36918, "13/02/03/001", u2[1][2], u2[1][3], 36908, "f7eecaad-5193-429a-88ac-0c00054c1316", "2026-06-21T02:00:00.000Z")
        f2 = os.path.join(self.d, "ward2.txt")
        self.put(f2, ward_file(u2))
        s = I.ingest(self.d, [f2], "e")
        self.assertEqual((s["units_changed"], s["units_unchanged"]), (2, 8))
        db = self.db()
        try:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM irev_forms WHERE pu_code='13/02/03/005'").fetchone()[0], 2)
            txt = " ".join(r[0] for r in db.execute("SELECT text FROM events WHERE kind='result_changed'"))
        finally:
            db.close()
        self.assertIn("form listed for this unit changed", txt)
        self.assertIn("uploaded again", txt)

    def test_links_on_other_hosts_and_missing_forms_are_not_kept(self):
        self.put(self.f, ward_file(host="https://example.org", drop_doc=("13/02/03/001",)))
        s = I.ingest(self.d, [self.f], "e")
        self.assertEqual(s["no_form_or_host_refused"], 10)
        self.assertTrue(all(u["form_url"] == "" for u in I.read_forms(self.d)["e"]["units"]))

    def test_unreadable_file_is_reported_not_fatal(self):
        bad = os.path.join(self.d, "bad.txt")
        self.put(bad, "not json")
        s = I.ingest(self.d, [bad, self.f], "e")
        self.assertEqual(len(s["unreadable_files"]), 1)
        self.assertEqual(s["units_new"], 10)

    def test_dataset_is_fingerprinted_and_in_the_history(self):
        I.ingest(self.d, [self.f], "e")
        db = self.db()
        try:
            row = db.execute("SELECT * FROM datasets WHERE name='irev:e'").fetchone()
        finally:
            db.close()
        self.assertEqual(row["rows"], 10)
        with open(os.path.join(self.d, "public", row["path"]), "rb") as fh:
            self.assertEqual(inv.sha_bytes(fh.read()), row["sha256"])
        with open(os.path.join(self.d, "public", "changelog.jsonl"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertGreater(len(text), 0)
        self.assertTrue(verify_chain.check(text)["ok"])


class Checks(Base):
    def test_a_clean_ward_has_nothing_to_report(self):
        I.ingest(self.d, [self.f], "e")
        c = I.read_forms(self.d)["e"]["checks"]
        self.assertEqual((c["same_link"], c["same_doc"], c["pattern"], c["state_number"]), ([], [], [], []))

    def test_same_link_and_same_document_on_two_units(self):
        u = list(UNITS)
        u[1] = (u[1][0], u[1][1], u[1][2], u[0][3], u[0][4], u[0][5], u[1][6])
        self.put(self.f, ward_file(u))
        I.ingest(self.d, [self.f], "e")
        c = I.read_forms(self.d)["e"]["checks"]
        self.assertEqual(sorted(c["same_link"][0][1]), ["13/02/03/001", "13/02/03/005"])
        self.assertEqual(len(c["same_doc"]), 1)

    def test_one_link_off_the_ward_pattern_is_listed(self):
        u = list(UNITS)
        u[2] = (u[2][0], u[2][1], u[2][2], u[2][3], 41234, u[2][5], u[2][6])
        self.put(self.f, ward_file(u))
        I.ingest(self.d, [self.f], "e")
        c = I.read_forms(self.d)["e"]["checks"]
        self.assertEqual([x[0] for x in c["pattern"]], ["13/02/03/009"])
        self.assertEqual(c["pattern"][0][3], 10)

    def test_state_number_in_link_differs_from_unit_state(self):
        text = ward_file().replace("/2812/36912/", "/2812/36912/").replace("2985/13/244", "2985/24/244", 1)
        self.put(self.f, text)
        I.ingest(self.d, [self.f], "e")
        c = I.read_forms(self.d)["e"]["checks"]
        self.assertEqual([x[0] for x in c["state_number"]], ["13/02/03/005"])

    def test_small_wards_are_not_judged_on_the_pattern(self):
        self.put(self.f, ward_file(UNITS[:3]))
        I.ingest(self.d, [self.f], "e")
        self.assertEqual(I.read_forms(self.d)["e"]["checks"]["pattern"], [])


class SitePage(Base):
    def test_page_lists_units_and_the_checks_and_links_the_csv(self):
        u = list(UNITS)
        u[1] = (u[1][0], u[1][1], u[1][2], u[0][3], u[0][4], u[0][5], u[1][6])
        self.put(self.f, ward_file(u))
        I.ingest(self.d, [self.f], "ekiti-gov-2026")
        site.build(self.d, today="2026-12-11")
        out = os.path.join(self.d, "site")
        with open(os.path.join(out, "irev.html"), encoding="utf-8") as fh:
            html = fh.read()
        self.assertIn("13/02/03/005", html)
        self.assertIn("same link", html)
        self.assertIn("ekiti-gov-2026_forms.csv", html)
        self.assertTrue(os.path.exists(os.path.join(out, "data", "results", "ekiti-gov-2026_forms.csv")))
        with open(os.path.join(out, "index.html"), encoding="utf-8") as fh:
            self.assertIn("irev.html", fh.read())

    def test_page_exists_when_nothing_is_loaded(self):
        db = I.open_db(self.d)
        try:
            inv.publish(db, self.d, "election", "operator")
        finally:
            db.close()
        site.build(self.d, today="2026-12-11")
        with open(os.path.join(self.d, "site", "irev.html"), encoding="utf-8") as fh:
            self.assertIn("No form listing has been recorded yet", fh.read())


class Archive(Base):
    def serve(self, files):
        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(h):
                body = files.get(h.path)
                if h.path == "/robots.txt" or body is None:
                    h.send_response(404); h.end_headers(); return
                h.send_response(200); h.end_headers(); h.wfile.write(body)

            def log_message(h, *a):
                pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        return srv.server_address[1]

    def test_archive_keeps_fingerprinted_copies_and_finds_identical_files(self):
        files = {}
        for pid, code, name, doc, num, fcode, up in UNITS:
            files["/cached/express/results/2985/13/244/2812/%d/%s.jpg" % (num, fcode)] = ("form-%s" % code).encode()
        same_a = "/cached/express/results/2985/13/244/2812/%d/%s.jpg" % (UNITS[1][4], UNITS[1][5])
        same_b = "/cached/express/results/2985/13/244/2812/%d/%s.jpg" % (UNITS[2][4], UNITS[2][5])
        files[same_b] = files[same_a]
        port = self.serve(files)
        with open(os.path.join(self.d, "sources.json"), encoding="utf-8") as fh:
            conf = json.load(fh)
        conf["results"]["form_hosts"] = ["127.0.0.1"]
        conf["results"]["allow_http_hosts"] = ["127.0.0.1"]
        with open(os.path.join(self.d, "sources.json"), "w", encoding="utf-8") as fh:
            json.dump(conf, fh)
        self.put(self.f, ward_file(host="http://127.0.0.1:%d" % port))
        I.ingest(self.d, [self.f], "e")
        paused = I.archive(self.d, "e", delay=0, reserve=10**24)
        self.assertEqual((paused["paused_low_disk"], paused["recorded"]), (1, 0))
        s = I.archive(self.d, "e", delay=0)
        self.assertEqual((s["recorded"], s["failed"]), (10, 0))
        again = I.archive(self.d, "e", delay=0)
        self.assertEqual(again["fetched"], 0)
        c = I.read_forms(self.d)["e"]["checks"]
        self.assertEqual(len(c["same_file"]), 1)
        self.assertEqual(sorted(c["same_file"][0][1]), ["13/02/03/001", "13/02/03/009"])


if __name__ == "__main__":
    unittest.main()
