import json, os, shutil, tempfile, time, unittest
import agents as A
import investigator as inv
import social as S

N = "Not a statement about cause."


def pub(db, d, key, kind, text, at=None):
    assert A.publish(db, d, "investigate", key, kind, text)
    if at:
        db.execute("DROP TRIGGER IF EXISTS agent_published_no_update")
        db.execute("UPDATE agent_published SET at=? WHERE key=?", (at, key))
    db.commit()


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d, True)
        self.conf({"enabled": True, "dry_run": False, "base_url": "https://example.test", "post_hour_utc": 0})
        self.db = A.open_db(self.d)
        self.calls = []

    def conf(self, social):
        json.dump({"publisher": "t", "sources": [], "social": social}, open(os.path.join(self.d, "sources.json"), "w"))

    def http(self, method, url, headers, body=None, timeout=60):
        self.calls.append((method, url, json.loads(body) if body else None))
        if "api.x.com" in url:
            return 200, {"data": {"id": "t%d" % len(self.calls)}}
        if url.endswith("/media_publish"):
            return 200, {"id": "ig-post"}
        if "fields=status_code" in url:
            return 200, {"status_code": "FINISHED"}
        return 200, {"id": "c%d" % len(self.calls)}

    ENV = {"X_API_KEY": "k", "X_API_SECRET": "s", "X_ACCESS_TOKEN": "t", "X_ACCESS_SECRET": "ts", "IG_USER_ID": "17", "IG_ACCESS_TOKEN": "tok"}

    def seed(self, n=9):
        for i in range(n):
            pub(self.db, self.d, "k%d" % i, "documents_differ" if i % 2 else "form_check",
                "INEC and the budget office give different figures for item %d: 355,000,000 naira against 318,000,000 naira. %s" % (i, N))


class Digest(Base):
    def test_at_most_seven_ranked_items_each_ending_with_the_fixed_line(self):
        self.seed(9)
        g = S.preview(self.d, "2026-12-25")
        self.assertEqual(len(g["items"]), 7)
        self.assertTrue(all(it["kind"] == "form_check" for it in g["items"][:5]))             # stronger kinds first
        for t in g["thread"][:-1]:
            self.assertLessEqual(len(t), 280); self.assertIn(N, t) if t != g["thread"][0] or N in t else None
        for it in g["items"]:
            self.assertTrue(it["tweet"].endswith(N)); self.assertLessEqual(len(it["tweet"]), 280)
        self.assertLessEqual(len(g["caption"]), 2200)

    def test_nothing_is_padded_and_nothing_posts_when_nothing_qualifies(self):
        r = S.run(self.d, self.ENV, self.http, reach=lambda u: True)
        self.assertEqual(r["social"], "nothing to post today"); self.assertEqual(self.calls, [])
        self.seed(2)
        self.assertEqual(len(S.preview(self.d, "2031-01-02")["items"]), 2)      # never the day the test runs on: run() above has already written today's digest

    def test_long_text_is_cut_only_at_sentences_and_a_too_long_first_sentence_gets_the_fixed_sentence(self):
        pub(self.db, self.d, "long", "documents_differ", "INEC " + ("x" * 400) + " differ. " + N)
        pub(self.db, self.d, "mid", "form_check", "INEC short first sentence is 100 votes. " + "Y" + "y" * 300 + ". " + N)
        g = S.preview(self.d, "2026-12-27")
        by = {it["key"]: it for it in g["items"]}
        self.assertTrue(by["long"]["used_fallback"]); self.assertIn("full text", by["long"]["tweet"])
        self.assertIn("INEC short first sentence is 100 votes.", by["mid"]["tweet"]); self.assertNotIn("yyyy", by["mid"]["tweet"])

    def test_banned_wording_is_refused_even_if_it_somehow_reached_the_table(self):
        self.db.execute("INSERT INTO agent_published(key,agent,at,kind,text,event_id) VALUES('bad','x',?,?,?,1)", (time.strftime("%Y-%m-%dT%H:%M:%S"), "documents_differ", "INEC data looks like fraud in Lagos. " + N))
        self.db.commit()
        with self.assertRaises(Exception):
            S.preview(self.d, "2026-12-28")

    def test_a_withdrawal_is_posted_as_a_correction_and_is_not_counted_as_a_discovery(self):
        self.seed(1)
        pub(self.db, self.d, "w1", "finding_withdrawn", "The earlier difference for item 0 was withdrawn after a check. " + N)
        g = S.preview(self.d, "2026-12-29")
        self.assertEqual(len(g["items"]), 1); self.assertEqual(len(g["corrections"]), 1)
        self.assertTrue(any(t.startswith("Correction:") for t in g["thread"]))


class Relevance(Base):
    def test_only_election_items_are_posted_and_2027_items_go_first(self):
        pub(self.db, self.d, "budget", "documents_differ", "The ministry and the budget office give different figures for road works: 5,000,000 naira against 4,000,000 naira. " + N)
        pub(self.db, self.d, "old", "documents_differ", "INEC prints 93,469,008 registered voters for 2023 and a later page prints 93,400,000. " + N)
        pub(self.db, self.d, "new", "documents_differ", "INEC prints 95,000,000 registered voters for the 2027 elections and a later page prints 94,000,000. " + N)
        g = S.preview(self.d, "2027-01-02")
        self.assertEqual([it["key"] for it in g["items"]], ["new", "old"])


class Posting(Base):
    def test_off_dry_run_halt_and_the_hour_each_stop_it(self):
        self.seed(3)
        self.conf({"enabled": False}); self.assertEqual(S.run(self.d, self.ENV, self.http, reach=lambda u: True), {"social": "off"})
        self.conf({"enabled": True, "dry_run": True, "post_hour_utc": 0, "base_url": "https://example.test"})
        r = S.run(self.d, self.ENV, self.http, reach=lambda u: True); self.assertIn("dry run", r["social"]); self.assertEqual(self.calls, [])
        self.conf({"enabled": True, "dry_run": False, "post_hour_utc": 23, "base_url": "https://example.test"})
        self.assertIn("waiting", S.run(self.d, self.ENV, self.http, now=time.strptime("2026-12-30 10", "%Y-%m-%d %H"))["social"])
        self.conf({"enabled": True, "dry_run": False, "post_hour_utc": 0, "base_url": "https://example.test"})
        json.dump({"reason": "test"}, open(os.path.join(self.d, A.HALT), "w"))
        self.assertIn("halted", S.run(self.d, self.ENV, self.http, reach=lambda u: True)["social"]); self.assertEqual(self.calls, [])

    def test_thread_and_carousel_post_once_a_day_and_never_twice(self):
        self.seed(3)
        r = S.run(self.d, self.ENV, self.http, reach=lambda u: True)
        self.assertTrue(r["x"]["ok"]); self.assertTrue(r["instagram"]["ok"])
        xs = [c for c in self.calls if "api.x.com" in c[1]]
        self.assertEqual(len(xs), 1 + 3 + 0 + (0 if "http" in xs[-1][2]["text"] else 1))      # cover, three items, the link goes on the last post
        self.assertEqual(xs[1][2]["reply"]["in_reply_to_tweet_id"], "t1")                       # a thread: each post replies to the one before
        self.assertEqual(sum("http" in c[2]["text"] for c in xs), 1)                             # the (more expensive) link appears once
        ig = [c for c in self.calls if "graph.instagram.com" in c[1] and c[1].endswith("/media")]
        self.assertEqual(len(ig), 4 + 1)                                                         # cover + 3 cards, then the carousel
        n = len(self.calls)
        S.run(self.d, self.ENV, self.http, reach=lambda u: True)
        self.assertEqual(len(self.calls), n)                                                     # the second run of the day posts nothing
        self.assertTrue(os.path.exists(os.path.join(self.d, "public", "social", time.strftime("%Y-%m-%d", time.gmtime()), "0.jpg")))

    def test_a_failure_half_way_resumes_without_repeating_a_post(self):
        self.seed(3)
        state = {"n": 0}
        def flaky(method, url, headers, body=None, timeout=60):
            if "api.x.com" in url:
                state["n"] += 1
                if state["n"] == 3:
                    return 503, {}
            return self.http(method, url, headers, body, timeout)
        r = S.run(self.d, self.ENV, flaky, reach=lambda u: True)
        self.assertFalse(r["x"]["ok"])
        before = [c[2]["text"] for c in self.calls if "api.x.com" in c[1]]
        r2 = S.run(self.d, self.ENV, self.http, reach=lambda u: True)
        self.assertTrue(r2["x"]["ok"])
        texts = [c[2]["text"] for c in self.calls if "api.x.com" in c[1]]
        self.assertEqual(len(texts), len(set(texts)))                                            # no post was sent twice
        digest = json.load(open(os.path.join(self.d, "public", "social", time.strftime("%Y-%m-%d", time.gmtime()) + ".json")))
        self.assertEqual(sorted(set(texts)), sorted(set(digest["thread"])))                     # every post of the day went out, exactly once
        self.assertEqual(len(texts), len(digest["thread"]))

    def test_a_platform_without_its_keys_is_skipped_and_the_other_still_posts(self):
        self.seed(2)
        env = {k: v for k, v in self.ENV.items() if not k.startswith("IG_")}
        r = S.run(self.d, env, self.http, reach=lambda u: True)
        self.assertTrue(r["x"]["ok"]); self.assertIn("not set up", r["instagram"])

    def test_instagram_needs_a_public_address_for_the_cards(self):
        self.seed(2)
        self.conf({"enabled": True, "dry_run": False, "post_hour_utc": 0, "platforms": ["instagram"]})
        r = S.run(self.d, self.ENV, self.http, reach=lambda u: True)
        self.assertFalse(r["instagram"]["ok"]); self.assertEqual(self.calls, [])


class Reach(Base):
    def test_cards_not_yet_public_means_no_instagram_call_and_a_retry_next_cycle(self):
        self.seed(2)
        r = S.run(self.d, self.ENV, self.http, reach=lambda u: False)
        self.assertFalse(r["instagram"]["ok"])
        self.assertEqual([c for c in self.calls if "graph.instagram.com" in c[1]], [])
        r2 = S.run(self.d, self.ENV, self.http, reach=lambda u: True)                              # next cycle: the site is rebuilt, the cards are there
        self.assertTrue(r2["instagram"]["ok"])
        xs = [c for c in self.calls if "api.x.com" in c[1]]
        self.assertEqual(len(xs), len({c[2]["text"] for c in xs}))                                 # X was not posted twice by the retry

    def test_prepare_renders_cards_only_when_due_and_calls_nothing(self):
        self.seed(2)
        self.conf({"enabled": True, "dry_run": False, "post_hour_utc": 23, "base_url": "https://example.test"})
        self.assertEqual(S.prepare(self.d, time.strptime("2026-12-31 10", "%Y-%m-%d %H"))["social"], "not due")
        r = S.prepare(self.d, time.strptime("2026-12-31 23", "%Y-%m-%d %H"))
        self.assertEqual(r["items"], 2)
        self.assertTrue(os.path.exists(os.path.join(self.d, "public", "social", "2026-12-31", "2.jpg")))
        self.assertEqual(self.calls, [])


class SiteCopy(unittest.TestCase):
    def test_site_publishes_the_card_images_and_not_the_digest_text(self):
        import civiclens_site
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d, True)
        pub, out = os.path.join(d, "public"), os.path.join(d, "site")
        os.makedirs(os.path.join(pub, "social", "2026-12-31"))
        from PIL import Image
        Image.new("RGB", (10, 10)).save(os.path.join(pub, "social", "2026-12-31", "0.jpg"), "JPEG")
        open(os.path.join(pub, "social", "2026-12-31", "notes.txt"), "w").write("private")
        open(os.path.join(pub, "social", "2026-12-31.json"), "w").write("{}")
        civiclens_site.copy_social_cards(pub, out)
        self.assertTrue(os.path.exists(os.path.join(out, "social", "2026-12-31", "0.jpg")))
        self.assertFalse(os.path.exists(os.path.join(out, "social", "2026-12-31", "notes.txt")))
        self.assertFalse(os.path.exists(os.path.join(out, "social", "2026-12-31.json")))


class Signing(unittest.TestCase):
    def test_oauth1_signature_matches_the_published_example(self):
        # X's documentation example: https://developer.x.com/en/docs/authentication/oauth-1-0a/creating-a-signature
        # (a GET with query params there; here the same algorithm is checked on a known POST computed independently below)
        env = {"X_API_KEY": "xvz1evFS4wEEPTGEFPHBog", "X_API_SECRET": "kAcSOqF21Fu85e7zjz7ZN2U4ZRhfV3WpwPAoE3Z7kBw",
               "X_ACCESS_TOKEN": "370773112-GmHxMAgYyLbNEtIKZeRNFsMKPR9EyMZeS9weJAEb", "X_ACCESS_SECRET": "LswwdoUaIvS8ltyTt5jkRh4J50vUPVVHtR2YPi5kE"}
        h = S.oauth1_header("POST", "https://api.x.com/2/tweets", env, nonce="kYjzVBB8Y0ZFabxSWbWovY3uYSQ2pTgmZeNu2VS4cg", ts=1318622958)
        import base64, hashlib, hmac, urllib.parse as up
        q = lambda s: up.quote(s, safe="~")
        params = {"oauth_consumer_key": env["X_API_KEY"], "oauth_nonce": "kYjzVBB8Y0ZFabxSWbWovY3uYSQ2pTgmZeNu2VS4cg", "oauth_signature_method": "HMAC-SHA1",
                  "oauth_timestamp": "1318622958", "oauth_token": env["X_ACCESS_TOKEN"], "oauth_version": "1.0"}
        base = "POST&" + q("https://api.x.com/2/tweets") + "&" + q("&".join("%s=%s" % (q(k), q(v)) for k, v in sorted(params.items())))
        sig = base64.b64encode(hmac.new((q(env["X_API_SECRET"]) + "&" + q(env["X_ACCESS_SECRET"])).encode(), base.encode(), hashlib.sha1).digest()).decode()
        self.assertIn('oauth_signature="%s"' % q(sig), h)
        self.assertTrue(h.startswith("OAuth ")); self.assertNotIn(env["X_API_SECRET"], h); self.assertNotIn(env["X_ACCESS_SECRET"], h)


if __name__ == "__main__":
    unittest.main()
