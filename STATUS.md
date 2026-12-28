# CivicLens local reader update, 25 Dec 2026

The attached code adds durable retries, release-managed provider settings and primary-reader checks. See READING.md and test_read_recovery.py. This is not a deployment or an accuracy certificate.

## 28 Dec 2026: collation ladder, sealed sums, who gains, broadcast listener, and an investigator that cannot stop in silence

- Collation ladder (ladder.py, page /ladder, agent `ladder`): every ward, local government, state and national figure beside the sum of the sheets under it, and the first step that does not add up. What is said depends on where the figure came from (sheet, recording, reported, not obtained). Missing sheets are counted, never estimated. A break is called out only after other models re-read the cells behind it.
- Sealed sums: a ward's sum is fingerprinted and put in the signed history before any ward figure reaches CivicLens. Only fingerprints are public until the reading test is passed. Check a batch with `python ladder.py verify FILE`. Independent timestamps are now on by default (settings: anchor, freetsa.org; only a fingerprint is sent).
- Who gains (lean.py): counts whether changed sheets keep helping one party, with a test that may be looked at after every sheet. One sheet is never labelled. A one-sided pattern goes to a person first.
- Broadcast listener (broadcast.py, service civiclens-listener): records live streams, reconnects, writes down announced local government and state figures. OFF until channels are listed and `broadcast.enabled` is true. A heard figure that does not fit is shown only if the party votes add up to the total read out, a second channel gave the same, or a person listened. YouTube and social pages are refused (their terms); it needs the station's own stream or radio address. Try it on old recordings: `python broadcast.py file DIR CHANNEL FILE`.
- The investigator on the test server did not finish a round for 58 hours from 26 Dec 06:42 UTC. The cause is not known yet (needs the server's log). Now each round runs in its own process with a time limit per stage; a stage that hangs, crashes or runs out of memory is left out for a while and the rest goes on; a leftover lock cannot block it.
- /status says in plain words whether each part is working; /health answers 503 when something has stopped, for an uptime monitor.
- Fixed: election night totals (twin.py) did not use the new form readings; a unit form showing more votes than registered voters could make a correct ward total look too high.
- Not proven: the listener on real Nigerian audio; the reading test on real sheets, ward sheets included.
- Not built: the settlement map check (GRID3) and violence reports (ACLED). Both need data to be downloaded first.

## 26 Dec 2026: nothing unclear is thrown away

- Rule (Emmanuel): what is not obvious goes to a person for validation and is never discarded. human_queue.py is the one private list; review.py shows it as "Waiting for you"; deploy/CivicLens-Review.cmd opens it from Windows.
- These used to be counted and then lost, and now wait for a person: reported results whose ward cannot be placed or whose figures do not match the quote, single polling-unit results in the news, unusable rows in partner sheets, names whose source is doubtful, news figures only one reader saw, AI statements that do not match their document, unreadable AI answers, and findings stopped by the wording guard.
- Rule (Emmanuel): people are named for what they did, never for how they voted. A person known only from a picture or a tip is not named until a source confirms who it is. Naming still goes through named_cases.py and the approver.
- Kept nowhere, by design: phone, ID and account numbers, and anything about a minor.
- An answer on the list publishes nothing by itself.

## 26 Dec 2026: cheaper reading, and the election leads the front page

- Paid reader changed from gpt-4o-mini (shut down 14 Jan 2027) to gpt-6-luna. Free reader named exactly: gemini-3.5-flash-lite. Investigation checker is Groq.
- One call per reader and form, answers reused, second look only where it can help, daily cap except on election days, cost report (spend.py). Details in READING.md.
- Fixed: correct ward results were refused when a page or sheet listed several wards. Retries wait at most an hour. The installer adds tesseract and opencv.
- Front page: the election comes first, before, on and after polling day. Four kinds of form finding that never showed on the front page now do.
- Not yet proven: reading accuracy of these models on full-size forms. Run deploy/formcheck.sh, then the accuracy check. An earlier certificate does not carry over.

## Earlier handover, 17 Dec 2026, 22:20 UTC

Read this first when picking the work back up.

## Code
- Version V30 on `main`: the autonomous investigator (investigate.py, runner crawls every cycle, intelligence homepage at `/`, capture at `/capture`, `civiclens-acceptance`).
- Before that, V29 on `main` (github.com/marvelprince-bit/civiclens). 620 tests pass, self-check 0 missing.
- V29 added: party-agent channel open to every party; collation sheets EC8B to EC8E checked against unit forms, INEC totals and lower sheets (`ag_sheets.py`); EC8A reference set for the accuracy gate (`refset.py`); fix so a passed accuracy test is actually read.
- Deploy: `deploy/install.sh` handles Oracle Cloud's firewall; `deploy/oci-free-server.sh` retries for a free Oracle Arm server.

## Servers
| Server | State | Use |
|---|---|---|
| Azure `civiclens-test` (Austria East, 2 vCPU / 4 GB, resource group `civiclens-test`, student credit about $31.50 a month) | Running, installed, live at https://68-210-185-103.sslip.io | Test only. Its witness key was shown in a chat, so no real witness data and no fingerprint publication here. Delete it once Oracle is up. |
| Oracle Always Free (tenancy `marvelikeme`, home region Johannesburg) | Network built, ports 80/443 open, SSH key in Cloud Shell `~/.ssh/civiclens`. No server yet: "out of capacity". | Final server. In Cloud Shell run `bash oci-free-server.sh` until it prints DONE, then install there and write the witness key on paper only. |

Azure student subscription allows only: Chile Central, Denmark East, Austria East, Germany West Central, North Central US (B2als_v2 unavailable in Germany West Central).

## Next steps, in order
0. Bring the Azure server to V30: run the install line again (safe; keeps keys and evidence). It adds the investigator service.
1. On the Azure test server: `sudo civiclens-status` (capture, autoread, agents should be active).
2. Add AI provider keys in `/etc/civiclens/civiclens.env` (never in chat or a file in the repo), then `sudo systemctl restart civiclens-capture civiclens-autoread civiclens-agents`.
3. Accuracy test on real EC8A forms: `refset.py select`, two people transcribe, `refset.py reconcile`, `refset.py benchmark ... --workspace /var/lib/civiclens` (HANDOVER section 4).
4. When Oracle prints DONE: install there, publish the signing-key fingerprint, delete the Azure test server.
5. Load-test the Oracle server before January; upgrade to pay-as-you-go for election week if 4 cores are not enough.

## Still open (offered, not started)
- Launch kit (explainer, press email, outreach emails by group, witness video script, contact tracker).
- e-EC8A ingestion once INEC publishes the format.
- International Office email (drafted earlier; check the "modest time" line before sending).


## 2026-12-17 (evening)
- Azure test server: crawler fixed (3ca7b1f). Cause: sitemap step for all 19 hosts ran before any page, a shared 3 s delay, and slow servers trickling data. Now: per-host delay, 90 s whole-transfer cap, sitemaps only for official hosts once a day, 8-minute pass limit that resumes next cycle. Result: 62 documents archived in the first 5 minutes (was 0).
- Runner lock fix deployed (e12928c).
- V31 plan written (V31_PLAN.md): early warning on announced claims (Enugu Air case), paid API connector slots (owner approves each service and cap before any spend).
- Still needed from the owner: two AI provider keys in /etc/civiclens/civiclens.env (typed on the server, never in chat). Without them the investigator only reads figures by fixed rules.
- Oracle retry script still looping in Cloud Shell.

## Free AI providers (configured 2026-12-17)
Settings ship with three free-plan providers. Each is skipped until its key is in /etc/civiclens/civiclens.env (typed on the server, never in chat):
- GEMINI_API_KEY: Google AI Studio (aistudio.google.com), model gemini-flash-latest. Investigation extractor and reader 1.
- OPENAI_API_KEY: OpenAI (paid, prepaid credit), model gpt-4o-mini. Form reader 2 and paid investigation passes.
- MISTRAL_API_KEY: optional. Investigation checker only; not used to read forms.
- GROQ_API_KEY: Groq console (console.groq.com), model qwen/qwen3.8-27b. Independent confirmer and backup reader. There is no arbiter: a digit the two readers disagree on stays ? for a person.
Free plans may use what is sent to improve the provider's models. Only public documents and INEC's published forms are sent; witness photos are never sent (send_capture_photos_to_ai stays false). In the Mistral console, turn off data sharing under Privacy.
Rate limits: a 429 now postpones the document or case to the next pass (it is never downgraded). docs_per_pass is 10.
After adding keys: sudo systemctl restart civiclens-runner civiclens-agents civiclens-autoread.

## 2026-12-22 case-noise fix
The live test server had 433 open cases, mostly national totals compared with state or smaller figures. `investigate.comparable()` now refuses to open a case unless the two sentences are about the same place (state, national, or neither stated), the same years, and, when no place is stated, figures within 3x and not read by the fixed rules alone. Cases already open that fail the rule are withdrawn with a written reason (`withdraw_noise`); nothing is deleted and published cases are never touched. 644 tests OK.

## 2026-12-22 deploy check on the Azure test server
- Deployed 7c3ae9f. The 433 noisy cases are withdrawn on the next investigator pass (status read before that pass still showed 433 leads).
- GEMINI_API_KEY, MISTRAL_API_KEY, GROQ_API_KEY are all MISSING from /etc/civiclens/civiclens.env (3 lines in the file). No statements are being read by AI yet (58 statements from fixed rules).
- Agents are HALTED since 2026-12-20 21:33 UTC: public history line 7859's `prev` does not match line 7858's hash. Lines 7859 to 7862 are `fetch_failed` entries stamped 21:32:28, written after a `release` stamped 21:32:43, so two writers appended at the same moment and one used a stale tip. Every later line chains correctly, so there is one fork and no sign of a second. Nothing has been edited or removed. Resolving it needs a decision: either record the fork openly as an acknowledged break (a new signed event naming line 7859, with verify_chain listing it as known) or, on this test server only, start a new chain. Not done without the owner's call, because it changes the integrity guard.

## 2026-12-22 acknowledged history breaks
`agents.py acknowledge DIR --line N --reason TEXT` records a link break openly: public/known_breaks.json (line, both fingerprints, reason, time) plus a `chain_break_acknowledged` entry in the history itself. verify_chain.check accepts a break only for that exact line with that exact content; an edited line, a different break or a moved line is still refused. Nothing in the history is edited or removed. Then `agents.py resume DIR`. The browser Verify page does not read known_breaks.json yet, so it will still list the break; that is a known gap, not a hidden one.

## 2026-12-22 root cause of the history forks
Two forks existed (line 7859 on 20 Dec, line 11277 on 22 Dec 04:48 UTC). Cause: `seal_history` read the chain head and appended with no lock, so two publishing processes could use the same head and the second wrote from a stale one. Fixed with `history_lock` (an exclusive lock file, `public/.history.lock`, on Linux and Windows) around the whole read and append. Test `test_history_lock` fails 10 of 10 runs without the lock and passes with it. The two old forks are acknowledged openly with `agents.py acknowledge`; nothing was edited. 648 tests OK.

## 2026-12-23 outside audit, checked claim by claim
Confirmed and fixed: (1) the "update" path had no comparability gate, so a later document from another state or year could be published as an update; it now needs both sides to pass `comparable`. (2) `comparable` now also separates countries, election types (presidential, governorship, senate, house, state assembly, area council, by-election, rerun) and named wards or polling units; two figures for the same named ward are compared, a ward without a name is not. (3) Documents read only by fixed rules are read again, a few per pass, once an AI model is configured. (4) A lead held only for lack of a second model is challenged again when one is added. (5) The homepage Discoveries card lists findings only; daily records and method changes stay in the public history. (6) The broadcast list now includes documents_differ and investigation_update (still off until enabled). (7) Backups use SQLite's backup API for every .db and leave the live .db, -wal and -shm files out of the tarball.
Not reproduced: the claimed 646/648 test result. Here the suite is 652 OK. The ward-total miss in the election simulation and the oversized-upload connection error were not seen in this run.
Still open: AI keys missing; the crawler stays inside its configured allowlist (questions only change fetch order, by design and by the no-probing rule); browser and internal verifiers do not yet read known_breaks.json the same way; changing a model does not yet void its accuracy certification; structured understanding of country, state, polling unit, election, period and metric (the filter is still text-based); persistent investigations that reopen on new evidence beyond the cases already tracked.

## 2026-12-23 Historical archive, structured record and five investigations

What was built (election_data.py, test_election_data.py, deploy/civiclens-history)
- A structured record in DIR/elections.db, every table write-once: sources (category, SHA-256, size), observations (country, level, state, LGA, election type, year, metric, party, value, quality, source row), 176,846 polling unit records (2023 presidential, from Nigeria 2.0), a second polling unit sheet index (CCIJ), cases with their structured key, and case steps.
- Ingested from the archive: NBS 2011 state tables (5 offices), Stears 2015/2019/2023 state results (grouped minor parties kept as OTHER_GROUPED, never read as zero), Electoral Geography 2015 and 2011, the national compilation 1979 to 2019, national voter metrics, CCIJ LGA tallies, Nigeria 2.0 polling units and its copy of the announced state figures, the CCIJ sheet index, the polling unit directory (counts only; its coordinates are not used), and the file inventory with fingerprints. Official PDFs are inventoried only: they need OCR and blind double transcription first.
- Separator typos in printed figures are repaired and marked ("85.829" read as 85,829, quality announced_repaired); a figure that cannot be read is dropped, never guessed.
- Five investigations, each comparing like with like by key (country, level, state, LGA, election, year, metric, party): turnout_change, level_totals, arithmetic, sheets, dataset_vs_announced. Every case is re-derived by a separate calculation before it can be published. A figure gap above a quarter of the larger figure is held for reinspection (usually a misread table). Polling unit cases are published as per-state summaries; the codes are in public/structured_cases.json.
- The text investigator now stores a structured key for every statement (iv_keys: country, level, state, named sub-area, election type, years) and shows it in investigations.json.

What the run on the real archive found (test server data, not yet verified against original sheets)
- 13,056 candidate cases, all re-derived; 202 held as likely misreadings. Largest groups: 7,276 polling unit records where the four listed parties' votes exceed accredited voters; 4,975 polling units where Nigeria 2.0 and the CCIJ index disagree about whether a sheet exists; 367 LGAs where validated polling units add up above the CCIJ LGA tally; 88 NBS 2011 tables whose valid plus rejected differ from the printed total; 4 state figures where Stears 2023 and the announced copy differ (for example Ebonyi NNPP 1,661 against 2,661).
- A mistake caught on the way: the FCT row in the Stears maps ("Federal Capital Territory (FCT)") was first dropped, which made states add up 146,399 short of the national figure for APC 2015. That would have been a false finding. It is read now, and a test covers it.

What is not proven
- The sources are secondary or research copies. Many cases will be transcription or extraction errors in those copies. Nothing here is checked against original EC8A forms.
- The Nigeria 2.0 "validated" label is that project's, not CivicLens's. CCIJ LGA tallies were not verified against the INEC response.
- Turnout change uses valid votes (no state registered-voter counts exist for 2015 to 2023 in the archive), so it is a change in votes, not true turnout.

## 2026-12-24 paid AI cap, verifier agreement, certificate follows the models, structured gate, PDF and observer reading

Built and tested
- Paid AI reading is limited to 2 runs a day (investigate.paid_passes_per_day, paid_providers ["openai"]; a paid run reads up to paid_docs_per_pass 300 documents). On the third run the paid model is dropped for the day and the free models and fixed rules continue. The counter is ai_paid_passes.json in the data directory (operational, not evidence). This was set on the owner's instruction on 2026-12-24.
- The text investigator now counts tokens and logs every model call in the private ledger (provider_calls). Before this the token_cap was not enforced on that path and its calls were not logged, so provider health showed nothing. A cap reached is treated as a pause, not as a failure.
- Command-line verifier (verify_chain.py known_breaks.json), `investigator.py verify`, the browser Verify page (assets/verify.js reads data/known_breaks.json) and the agents all accept an openly acknowledged break for that exact unchanged line and say so on screen. An edited line, or a break not in the file, still fails. Test compares Python, command line and browser code.
- The accuracy certificate belongs to the exact set of readers and arbiter that were benchmarked (configured_models recorded in ai_gate.json). Changing, adding or removing a model makes gate_status report not passed with the reason, without editing the benchmark record. A certificate with no model list does not survive a configured reader.
- comparable() now decides on the stored structured key (country, level, state, named sub-area, election type, years) instead of a fresh word match. Known limit: the key is still derived from the sentence by pattern rules; a statement that states its place in an unusual way gets level "none". Having the extractor return the place as fields is not done.
- doc_read.py: every page of the official PDFs is read twice (the PDF's own text layer, and a fresh OCR of the page picture); a number is "agreed" only if both give it the same number of times, otherwise it is held and not used. 18 pages had no text layer, so both readings are OCR of the same picture with different preparation and they are marked weakly independent. Observer reports are read from their text layer and indexed by topic with page numbers; the sentences stay private and only counts are exported.

Not proven
- Machine agreement is not accuracy: two readers can misread a smudged digit the same way. No agreed figure has been compared with the paper form, and the add-up checks in election_data.py have not yet been run on these readings.
- The PDF readings were made in the build sandbox, not on the server (the server has only the 25 MB data bundle). Rights to the third-party files vary, so they are not copied or published; only their SHA-256 is kept.
- OpenAI reading was only proven working after the owner added API credit on 2026-12-24 (one direct call returned HTTP 200). Its accuracy is not certified.

## 2026-12-24 daily top-seven posts (X and Instagram)
- social.py picks up to seven of the last day's already-published, guard-passed findings (ranked by kind, then recency), builds posts from whole sentences only (280 characters, fixed closing line), adds retractions as "Correction:" posts, and posts one thread to X and one carousel to Instagram. Fewer than seven if fewer qualify; nothing if none.
- Ships OFF and in dry run (`social.enabled` false, `dry_run` true). Keys are environment variables only. Each post is recorded as it is accepted, so a failure resumes without repeats.
- Not proven: no live post to X or Instagram has been made; the OAuth 1.0a signature is checked against an independent computation, not against X's servers. X pay-per-use cost (about $0.015 a post, $0.20 for a post with a link) must be confirmed on the X developer portal. The accuracy gate has not passed, so nothing should be posted publicly yet.

## 2026-12-24 number fix, PDF leads, named cases, relevance
- doc_read: a thousands group split by a stray space ("N582, 000") was read as zero and both readings agreed on it. Fixed (groups are joined; a bare "000" is never a figure). `doc_read.py recompute OLD NEW` rebuilds the number table from the stored readings into a new database and reports the change. On the real archive: agreed 38,807 to 38,424; 478 agreed values dropped, 95 new; agreed zeros 99 to 75 (the rest are zeros that are really printed). Not fixed: other OCR confusions (letter O for zero, l for 1) are not handled.
- investigate.pdf_leads: figures from the official PDFs that BOTH readings agreed on, in a sentence the fixed rules recognise, become private leads (method pdf-two-readings, no web copy). The verify step cannot re-open them, so a case resting on one stays a lead and is never published. Up to 25 PDFs a pass. Needs documents.db in the data directory; the server does not have it yet.
- named_cases.py: write-once named-person cases. Two kinds: record_fact (a public record names an official or company in connection with an act) and allegation (someone else says it; we publish that it was said, never that it is true). Gates: identity quote contains the name; source quote found word for word in an archived document; the agent wording guard; configured approver's sign-off (named_cases.approvers); for an allegation, contact recorded and a reply or the reply window (default 3 days) passed; private persons need explicit confirmation; voters and minors refused; withdrawals publish a Correction. New site page named.html.
- relevance.py: tier (2027, baseline, archive) and a 0 to 1 priority (size of the difference in votes or voters, evidence strength, repetition). investigations.json now carries tier, priority and ranked_ids. The daily posts skip archive-tier items and put 2027 items first. The main page layout itself is not changed yet.

## 2026-12-25 reported ward, LGA and state totals; number reader fixes
- INEC has said it will not put ward (EC8B), local government (EC8C) and state (EC8D) sheets on IReV in 2027 (reported by Premium Times, The Nigeria Lawyer and others, Nov 2026; checked against those reports, not against INEC itself). reported_totals.py keeps totals reported by news, live blogs, broadcasts, parties, observers and later certified copies, each tied to a stored copy of its page with the quoted words found word for word and every figure printed in them.
- Independence is counted by origin, not by outlet: the same site, a site that credits another, and near-copies of the same wording count once. Status per area: no public result found, reported (one origin), corroborated (two or more), conflicting, official. `coverage` lists the wards with no public result found (names only). Public JSON: reported_totals_coverage.json.
- ag_collation now also checks reported totals against the polling unit forms collected so far (same arithmetic as before). A published line says "reported by <site> (n independent origins; not an INEC document)", never "from INEC".
- Number reader: a figure followed by a comma ("2000, the officer") was being dropped by both investigate.number_printed and doc_read; fixed. Comma-and-space groups that are not safely readable ("12, 345", "582 000") are now skipped instead of guessed; "N582, 000" and "x, 000" chains are joined.
- Not proven: nothing collects these reports automatically yet (a person or a source-specific reader must add each one, with its archived page). No live election data has passed through it.

## 2026-12-25 (later): twin, news reader, listener, private store
- twin.py: digital twin (coverage, predictions per ward/LGA/state, missing-form clock, sampler). Output public/twin.json. Settings: twin.polls_close_utc, twin.sample_size.
- livefeed.py: reads archived news and live-blog pages for ward results, filed as reported totals (never INEC). Rule reader is the fallback when no model.
- listener.py: transcripts from streams and radio, number words to digits (deterministic), listed for an ear check. Transcription off by default and capped (listener.max_minutes_per_day).
- holdings.py: private store of every name and place found, each with its quote and source. Nothing public until an approver decides; witnesses and reporters can never be approved. No legal-filing features (removed from scope by the user).
- All three wired into runner.py. 752 tests pass.

## 2026-12-25 (later still): partners, red team, pages
- partners.py: public social posts (no login; same or near-copy photo counts once; same photo claimed for another place or date is flagged "recycled?" for a person) and partner sheets (party, observer, social) filed as reported totals; a party's name is never in a public label.
- rigger.py: daily red team of our own gates in a scratch copy; report at public/rigger.json, append-only rigger_log.jsonl. It found real escapes in the wording guard (hidden characters, full-width letters, spaced letters, digit swaps); agents.guard now folds them.
- Site: election_night.html (from twin.json), notice.html ("Every sheet will be checked"), rigger.html.
- No legal filing features (out of scope by the user's decision). 758 tests pass.

## 2026-12-25 (evening): early warning, news and blog sources, live window
- earlywarning.py: fixed-rule scan of archived government pages for naira amounts with spending words; weekly counts, spikes (>=3x recent median, >=5 items), and a neutral timing list before each election date. No model, no causal wording. Output public/early_warning.json. Settings: earlywarning.*.
- Sources: crawl.context_hosts/context_seeds extended with the main Nigerian news sites, live-blog hosts and gossip blogs (homepages only; robots.txt honoured; nothing behind a login). Triage still decides which pages are kept. livefeed.hosts reads every archived page from those hosts. Hosts not confirmed by my search (may not resolve): peoplesgazette.com, ripplesnigeria.com, dailynigerian.com, tribuneonlineng.com, thewhistler.ng.
- crawler.effective_recheck: re-read every 0.5 h within a day and a half of 2027-01-16 and 2027-02-06 (crawl.live_dates).
- Polls close 14:30 Nigerian time (13:30 UTC) per one news source (Blueprint); confirm with the INEC timetable before relying on it.

## 2026-12-25 (afternoon): form readers
- Found: the shipped ai_reader config listed three readers (gemini, mistral, openai) but the form reader requires exactly two, so form reading would have refused to start. ai_reader.form_readers now leaves paid providers (ai_reader.paid_names, default openai) out of form reading: forms are read in bulk, so only free models read them. (Superseded on 2026-12-25: form readers are gemini + openai gpt-4o-mini, no arbiter.) The paid model stays with the investigator (capped). The accuracy certificate's model set uses the same list.
- Needs on the server: GEMINI_API_KEY and OPENAI_API_KEY (the two form readers), GROQ_API_KEY (independent confirmer).

## 2026-12-25 fixes
- False cases: figures for an age group are no longer compared with the whole register, two copies of one page are one document, repeats are one case, and prices, age limits and head counts open no "delivery" question.
- News results: each ward in a list is read on its own, and a page whose contest or election date is unclear is held, not filed.
- INEC collector (`irev_auto.py`, service `civiclens-inec`): rehearsed on INEC's real Osun 2026 pages. 332 ward pages took 113 seconds with 8 tabs and no failures on a 2-core machine; form images are saved beside it. Not yet run on the server.
- Collated totals: a form one checking model misread keeps the widest range any model read, instead of being dropped, so 500 votes added to a ward are no longer hidden by one misreading.
- Needs a decision: disk. Form images are about 4 MB each, roughly 0.7 TB for each nationwide election.
