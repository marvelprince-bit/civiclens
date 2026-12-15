import csv
import json
import os
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request

import civiclens_site as site
import intake as N
import investigator as inv
import press as P
import review as V
import triage as T
import verify_chain

JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 40 + b"jpeg-bytes-one"
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 40
FIELDS = {"election": "ekiti-governorship-2026", "pu_code": "13/02/03/005", "category": "form_differs", "description": "The total on the portal form differs from my photo."}


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        with open(os.path.join(os.path.dirname(__file__), "sources.starter.json"), encoding="utf-8") as fh:
            conf = json.load(fh)
        with open(os.path.join(self.d, "sources.json"), "w", encoding="utf-8") as fh:
            json.dump(conf, fh)

    def add_page(self, url="https://news.example/report", title="INEC report", decision="keep"):
        db = T.open_db(self.d)
        try:
            db.execute("INSERT INTO triage(url,sha256,host,title,score,decision,reasons,decided_at) VALUES(?,?,?,?,?,?,?,?)",
                       (url, "ab" * 32, "news.example", title, 9, decision, json.dumps([{"signal": "INEC named", "matches": 1, "points": 3}]), inv.now()))
            db.commit()
        finally:
            db.close()


class Post(Base):
    def test_only_a_published_submission_can_be_posted_and_only_once(self):
        N.receive(self.d, dict(FIELDS), [JPG])
        with self.assertRaises(ValueError):
            P.post(self.d, "submission", "1", "Headline")
        N.decide(self.d, 1, "publish")
        pid = P.post(self.d, "submission", "1", "Form total differs at Efon III 005", "A photo and a portal form disagree. Not verified.")
        with self.assertRaises(ValueError):
            P.post(self.d, "submission", "1", "Again")
        self.assertEqual(P.read(self.d)[0]["id"], pid)

    def test_a_kept_page_can_be_posted_a_left_page_cannot(self):
        self.add_page("https://news.example/a", "A", "keep")
        self.add_page("https://news.example/b", "B", "left")
        P.post(self.d, "page", "https://news.example/a", "Report on form uploads")
        with self.assertRaises(ValueError):
            P.post(self.d, "page", "https://news.example/b", "Nope")

    def test_posting_changes_nothing_in_the_archive_and_the_history_stays_intact(self):
        N.receive(self.d, dict(FIELDS), [JPG])
        N.decide(self.d, 1, "publish")
        before = sorted(os.listdir(os.path.join(self.d, "archive", "objects")))
        P.post(self.d, "submission", "1", "Headline", "Note")
        self.assertEqual(sorted(os.listdir(os.path.join(self.d, "archive", "objects"))), before)
        with open(os.path.join(self.d, "public", "changelog.jsonl"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertTrue(verify_chain.check(text)["ok"])
        self.assertIn("Posted to the press page", text)

    def test_withdrawing_marks_it_and_keeps_the_record(self):
        self.add_page()
        pid = P.post(self.d, "page", "https://news.example/report", "Report")
        P.withdraw(self.d, pid, "Found to be a duplicate")
        r = P.read(self.d)[0]
        self.assertEqual((r["status"], r["withdrawn_reason"]), ("withdrawn", "Found to be a duplicate"))
        with open(os.path.join(self.d, "public", "results", "press.csv"), encoding="utf-8") as fh:
            self.assertEqual(list(csv.DictReader(fh))[0]["status"], "withdrawn")
        with open(os.path.join(self.d, "public", "changelog.jsonl"), encoding="utf-8") as fh:
            self.assertIn("Withdrawn from the press page", fh.read())

    def test_press_page_shows_items_and_never_files(self):
        N.receive(self.d, dict(FIELDS), [JPG, MP4])
        N.decide(self.d, 1, "publish")
        P.post(self.d, "submission", "1", "Form total differs at Efon III 005", "Not verified.")
        self.add_page()
        P.post(self.d, "page", "https://news.example/report", "Report on forms")
        site.build(self.d, today="2026-12-11")
        out = os.path.join(self.d, "site")
        with open(os.path.join(out, "press.html"), encoding="utf-8") as fh:
            html = fh.read()
        self.assertIn("Form total differs at Efon III 005", html)
        self.assertIn("Submitted by the public, not verified", html)
        self.assertIn("what it says is what its publisher said", html)
        self.assertIn("https://news.example/report", html)
        for root, _, names in os.walk(out):
            for n in names:
                self.assertFalse(n.endswith((".jpg", ".mp4")), n)

    def test_press_page_exists_when_empty(self):
        db = P.open_db(self.d)
        try:
            inv.publish(db, self.d, "election", "operator")
        finally:
            db.close()
        site.build(self.d, today="2026-12-11")
        with open(os.path.join(self.d, "site", "press.html"), encoding="utf-8") as fh:
            self.assertIn("Nothing has been posted yet", fh.read())


class Desk(Base):
    def setUp(self):
        super().setUp()
        N.receive(self.d, {**FIELDS, "source_url": "https://social.example/p/1"}, [JPG, MP4])
        self.srv = V.Desk(self.d, 0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.port = self.srv.server_address[1]
        self.base = "http://127.0.0.1:%d" % self.port
        self.t = self.srv.token

    def req(self, path, data=None, headers=None, follow=True):
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        op = urllib.request.build_opener(*([] if follow else [NoRedirect]))
        r = urllib.request.Request(self.base + path, data=data, headers=headers or {}, method="POST" if data is not None else "GET")
        try:
            with op.open(r) as resp:
                return resp.status, resp.read(), resp.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read(), e.headers

    def test_refuses_without_the_token_and_with_a_foreign_host_header(self):
        self.assertEqual(self.req("/")[0], 403)
        self.assertEqual(self.req("/?t=wrong")[0], 403)
        self.assertEqual(self.req("/?t=%s" % self.t, headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.req("/do", data=b"action=publish&id=1&t=wrong")[0], 403)
        self.assertEqual(N.pending(self.d)[0]["status"], "received")

    def test_the_desk_lists_the_submission_and_shows_the_link_as_text(self):
        code, body, h = self.req("/?t=%s" % self.t)
        html = body.decode()
        self.assertEqual(code, 200)
        self.assertIn("13/02/03/005", html)
        self.assertIn("https://social.example/p/1", html)
        self.assertNotIn("href=\"https://social.example", html)
        self.assertIn("HttpOnly", h["Set-Cookie"])
        self.assertIn("default-src 'none'", h["Content-Security-Policy"])

    def test_publish_then_post_to_press_through_the_forms(self):
        data = urllib.parse.urlencode({"t": self.t, "action": "publish", "id": 1, "description": "Total differs from my photo.", "note": "checked"}).encode()
        code, _, h = self.req("/do", data=data, follow=False)
        self.assertEqual(code, 303)
        self.assertEqual(N.read_published(self.d)[0]["public_description"], "Total differs from my photo.")
        data = urllib.parse.urlencode({"t": self.t, "action": "press", "kind": "submission", "ref": "1", "headline": "Form total differs", "note": "Not verified."}).encode()
        self.req("/do", data=data, follow=False)
        self.assertEqual(P.read(self.d)[0]["headline"], "Form total differs")
        code, body, _ = self.req("/?t=%s" % self.t)
        self.assertIn("On the press page", body.decode())

    def test_hold_and_reject_and_refusals_are_reported_not_fatal(self):
        data = urllib.parse.urlencode({"t": self.t, "action": "press", "kind": "submission", "ref": "1", "headline": "x"}).encode()
        code, _, h = self.req("/do", data=data, follow=False)
        self.assertEqual(code, 303)
        self.assertIn("Not+done", h["Location"].replace("%20", "+"))
        self.req("/do", data=urllib.parse.urlencode({"t": self.t, "action": "hold", "id": 1, "note": "later"}).encode(), follow=False)
        self.assertEqual(N.pending(self.d)[0]["status"], "held")

    def test_files_open_only_behind_a_click_and_only_images_are_shown(self):
        code, body, _ = self.req("/view?id=1&n=0&t=%s" % self.t)
        self.assertIn("Open only if you are prepared to see it", body.decode())
        code, body, h = self.req("/file?id=1&n=0&t=%s" % self.t)
        self.assertEqual((code, h["Content-Type"], body), (200, "image/jpeg", JPG))
        self.assertEqual(self.req("/file?id=1&n=1&t=%s" % self.t)[0], 404)       # video is not served
        self.assertEqual(self.req("/file?id=1&n=0")[0], 403)
        self.assertEqual(self.req("/file?id=9&n=0&t=%s" % self.t)[0], 404)

    def test_a_left_page_can_be_kept_from_the_desk(self):
        self.add_page("https://news.example/left", "Left page", "left")
        data = urllib.parse.urlencode({"t": self.t, "action": "keep", "ref": "https://news.example/left"}).encode()
        self.req("/do", data=data, follow=False)
        db = T.open_db(self.d)
        try:
            self.assertEqual(T.override_for(db, "https://news.example/left"), "keep")
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
