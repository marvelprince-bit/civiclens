# CivicLens EC8A audit 0.1

Checks coded polling-unit result sheets (EC8A) for arithmetic impossibility, duplication, cross-source mismatch and dataset-level statistical anomalies. Standard library only, Python 3.10+.

## Status
- Built and tested on SYNTHETIC data only. It has not been run on real IReV forms. The shell that built it cannot reach IReV, so form download and coding (OCR or crowd coding) must be done separately and supplied as a CSV.
- Flags are review items, not fraud findings. Clerical errors produce many of them.
- No independent validation yet. Do not describe it as validated or as a benchmark until others have reproduced the results.

## Run
```
python ec8a_audit.py template                      # CSV columns
python ec8a_audit.py audit forms.csv --label "..." --out report.json --flagged flagged.csv --html report.html --polls-close 2027-01-16T14:30:00
python ec8a_audit.py verify report.json            # checksum only, not a signature
python ec8a_audit.py plant --n 6000 --seed 1 --sims 600 --out plant_report.json
python -m unittest -v                              # 17 tests
```

## Checks
Tier 1 (impossible, duplicated or mismatched): A1 party sum, A2 valid plus rejected, A3 cast over accredited, A4 accredited over registered, A6 digits vs words, A7 cast over registered, D3 shared image, D4 identical result vector (cast of 100 or more), D6 repeated unit code, X1 accredited vs BVAS.
Tier 2 (procedural): D1 no stamp, D2 no signature, D5 uploaded before polls closed.
Dataset tests: S1 excess of exact integer-percent turnout, S2 heaping at multiples of 5, S4 turnout vs leading-party share within state.

## Planted-fraud harness
`plant` injects six known manipulations into synthetic data at several rates and reports recall, precision and calibration.
- Adding votes without touching accreditation, digits edited but not words, and copied results are caught by form-level checks.
- Consistent stuffing (every figure raised together) is almost invisible without BVAS data and fully visible with it. This assumes BVAS counts are untouched.
- Fabricated integer turnout and round digits are caught only at dataset level (S1, S2), not per form.
- Calibration on perfect synthetic forms: 0 Tier 1 flags across 600 worlds. S1 and S2 sit near nominal levels. S4 fired in 13 of 600 clean worlds at a Bonferroni-adjusted 0.01 threshold, about 2.2% (95% interval roughly 1.3% to 3.7%) where 1% or less was intended. Replacing the Fisher z shortcut with the exact Student t p-value did not change that rate, so the cause is not the approximation and is not yet understood. Real data has strong clustering by LGA and ward, which S4 ignores, so on real forms S4 will fire far more often. Treat S4 as a lead only; it is never shown as a public flag.
- Two defects were found and fixed by this harness: a last-digit uniformity test that fired on honest data, and a duplicate-result check that produced coincidental flags on small units.

## Plain statement of the planted-fraud results
Without BVAS data, at a 2% planting rate: added votes 100% recall, consistent stuffing 2.5%, edited digits 100%, copied results 99.2%, fabricated integer turnout 0% per form, fabricated round digits 0% per form (the last two are visible only as dataset-level signals). Precision at 2% is about 3% to 57% depending on the scenario, because the synthetic world also contains honest clerical slips (1.5% of forms) and those are flagged as discrepancies too. A flagged form is a form whose figures do not reconcile, not a form that was manipulated; the tool cannot tell a slip from stuffing. All of this is synthetic and says nothing about real-world power.

## What it cannot detect
- Stuffing that keeps every figure consistent and matches BVAS, or where BVAS is unavailable.
- Fabricated forms with consistent arithmetic and unique images.
- Manipulation before the polling unit (registration, suppression, intimidation).
- Anything outside the forms supplied.

## Before publishing any finding
Pre-register the analysis plan, publish code and hashes, send flagged items to INEC and observers for reply, and describe flags as anomalies with the alternative explanations in `review_queue`.

## Register audit (pre-election)
`register_audit.py` checks LGA-level register aggregates: roll-forward identity (R1), registered above projected adult population (R2), growth outliers within state (R3, spread estimated nationally), coverage outliers (R4), and an optional mortality benchmark that requires you to state the death rate and years. Synthetic calibration: about 0.25% of clean LGAs flagged (mostly R2 by construction of the simulation); all 333 LGAs planted with 25 extra points of growth were flagged. Smaller planted growth would be harder to catch; this was not tested. Needs LGA aggregates from INEC's register display or a document request. `python register_audit.py audit register.csv --years 3.5 --adult-death-rate 0.008`. 23 tests in total across both modules.

## Investigator (autonomous collection and publication)
`investigator.py` runs the loop on public documents: collect and hash, extract claims, find dependencies and cross-source conflicts, follow leads, and publish everything as descriptive information. It states what the documents show and never alleges intent. Findings are never deleted; corrections and replies are appended; any change to an archived document is itself published. The release gate is automatic and each release is signed off under the named publisher.
- Extraction is rule-based. Only claims where a metric phrase directly precedes the number are used; others are kept as low confidence and excluded.
- A discrepancy above 1% of the total that rests on one origin is withheld (and listed with the reason) until a second independent origin confirms the inputs, to avoid publishing extraction errors as discrepancies.
- Sources from the same origin group do not count as independent.
- Live web collection (`--online`, https only, allowlisted hosts, no redirects) is written but has not been tested against real sites. PDFs need `pdftotext`; scanned forms need OCR, which is not included.
- Setup: `python investigator.py init DIR`, edit `DIR/sources.json` (set `publisher`), place documents in `DIR/archive/<id>.<ext>`, then `run DIR --phase before|election|after` or `watch`.
- Tested on fictional documents only (`demo_investigation`). See current test discovery for the total.

## Files you need (they ship together)
investigator.py, crawler.py, privacy.py, civiclens_site.py, verify_chain.py, assets/verify.js, ec8a_audit.py, register_audit.py. Unzip civiclens_toolchain.zip into one folder and run `python investigator.py selfcheck`; it lists anything missing. Tests: `python -m unittest` (browser-code tests need Node and are skipped without it).

## Crawler (automatic discovery)
`crawler.py` finds public documents on its own and feeds them to the investigator.
- **Scope and manners:** only hosts in `allowed_hosts`, https only, robots.txt and Crawl-delay honoured (an unreadable robots.txt means the host is skipped), rate limited. It follows only links and sitemaps that sites publish. No logins, no guessing URLs.
- **Redirects:** every hop is re-checked for host allowlist, https-to-http downgrade and robots.txt of the target. Followed and refused redirects are written to the public log.
- **Progress is kept** in `crawl_state.json`: fetched pages, the queue, ETag and Last-Modified (conditional requests, so unchanged pages cost one 304), failure back-off, and when each page is due again (`recheck_hours`). A crawl that reaches `max_pages` resumes next run. State is saved even if the run is interrupted.
- **Evidence is write-once:** every fetched version is stored under `archive/objects/<full sha256>` and never overwritten or deleted, even if a site changes twice between investigator runs. Each version is linked from the public page, with a copy under `public/evidence/`.
- **What to look for next comes from the ledger.** Unconfirmed discrepancies, conflicts and missing figures become open questions ("find an independent source, not X, that reports ...") that steer which links are fetched first and are published as "what the system is looking for now". Questions close when the finding is confirmed. Questions are derived after findings exist, so they first appear on the second pass. An optional `crawl.extra_questions_file` (JSON list of `{"text","terms"}`) lets a person or a language model add advisory questions; these change fetch order only. No model call is built in, and no model decides what is published.
- `python crawler.py crawl DIR` for one pass, or `python crawler.py auto DIR --phase election --interval 3600` to crawl, investigate and publish on a loop.

## Evidence levels
Findings are published as soon as they pass the automatic gate; nobody has to approve them and nothing waits for a reply from INEC or anyone else. Each carries a level:
- **Established:** the quoted figures reconcile exactly, or every figure is reported by two or more independent origins.
- **Preliminary:** a single origin, extracted automatically. A lead to check, not a settled fact. Open leads ask for confirmation, and the finding is upgraded in the public history when it arrives.
Only two things stop publication: a figure with no archived, hashed source, and a recalculation that does not reproduce. Corrections and replies (including from INEC) are appended beside the finding; they never replace it. Each operand links to the archived original and its SHA-256 so anyone can check it.

## Privacy (automatic, no approval step)
`privacy.py` screens every document before it is kept. A document that looks like voter-level data (many phone, 11-digit or 19-character ID-like strings, or a table header with personal columns) is quarantined: the crawler does not keep its bytes, the investigator moves it to a local `quarantine/` folder, nothing is published or analysed, and only its hash and the reason are public. In all other documents identifier-like strings are redacted from stored and published excerpts. Aggregate figures are untouched. Limits: pattern heuristics, free-text names are not detected, not yet tested on real voter files, and a legitimate document may occasionally be set aside (that is also published).

## Public website (civiclens_site.py)
`python civiclens_site.py build DIR` turns the investigator's output into a static site in `DIR/site`: host it on any static host, rebuild after each run.
- No registration, no third-party requests, pages under 40 KB each (low-data). Only the Verify page runs a script, and it is the site's own `verify.js` (a content security policy on every page blocks anything else). Checked at 360 and 400 px wide: no horizontal overflow.
- One permanent page per finding (`f/<id>.html` plus `.json`) showing evidence level, verification status, first-published and last-checked dates, source and archive date, limitations, the calculation step by step with a line anyone can paste into Python, and links to the archived originals with their SHA-256.
- WhatsApp share link and a copy box whose text carries the status, source, archive date, fingerprint and first limitation with the claim, so they travel when the link is shared out of context.
- Evidence explorer (every document and version with hash), corrections and responses ledger (append-only, official replies shown beside the finding), method page, downloads (feed.json, findings.csv with spreadsheet-formula protection, sources.csv, changelog.jsonl).
- The home page lists what is live and what is only planned; planned features are labelled as such. The election calendar is read from `site.calendar` in sources.json, each entry marked verified or "to be confirmed".
- English only. Pidgin, Hausa, Igbo and Yoruba, election-day result verification and the public API are not built.

## Tamper-evident history (verify_chain.py)
Every line of `public/changelog.jsonl` carries the hash of the line before it: `sha256(previous hash + newline + canonical JSON of the entry without prev and hash)`. Each time the published content changes, a `release` entry records a fingerprint of everything published. Changing, removing or reordering an old line breaks every link after it, and `python investigator.py verify DIR` (or `python verify_chain.py changelog.jsonl anchors.txt`) says where.
- `public/anchors.txt` records the head hash at each release. A publisher who recalculates the whole chain after a rewrite can only be caught by a copy that was taken earlier. **Copy anchors.txt somewhere the publisher does not control** (a public repository, a second host, an email to a journalist). `verify --anchors copy.txt` or the Verify page then reports any history that no longer matches it. The chain alone proves consistency; the outside copy is what proves nothing was rewritten. Until someone keeps a copy, the protection is weaker than it looks.
- Lines written before chaining existed are included as they are and counted as "older entries".
- `feed.json` carries `integrity` (entries, head, ok, problems). Publishing never stops because of a problem; it is reported.

## Verify page (in the browser)
`verify.html` runs on the visitor's device and uploads nothing. (1) Choose a downloaded document: the page calculates its SHA-256 and says whether it is a byte for byte copy of an archived version, and which findings rely on it. Every evidence row on every page links to this check. (2) Check the published history, optionally against the visitor's own saved anchors.txt. The same hash and chain rules run in `assets/verify.js` and `verify_chain.py`; a test checks that both agree, including with non-English text. Opened from a saved file (not the website) the page cannot load the feed and says so. Without secure-context crypto it falls back to a built-in SHA-256, tested against the standard library on edge lengths.

## Document time machine (changes.html)
Every version the crawler or investigator sees is kept. For any document with two or more versions, `changes/<id>.html` shows the figures that differ between consecutive versions, the lines only in the earlier and only in the later copy (phone numbers, emails and ID-like strings redacted), both fingerprints and both archived copies. It does not say who changed what or why. Limits: PDF text needs `pdftotext`; scanned images cannot be compared; very long documents (over 6,000 lines) are compared by figures only; a page that re-renders a date or menu will show small changes that do not matter.

## Register watch (register.html)
Shows a roll-forward as simple bars and a table: the last final register, each published change, the expected total, the reported total, and the **difference the listed steps do not explain**. Configure it in `sources.json` under `site.register_bridge` (see `register_bridge.example.json`). Every input names its date and source; inputs whose `source_id` matches an archived document show the fingerprint, others are labelled NOT ARCHIVED and the whole page is labelled preliminary. A step with `"value": null` is shown as "not yet published". The page warns when the inputs are dated differently, because a gap between figures from different dates is expected and is not an error. With no `reported_total`, it shows only that it is waiting. Bars use a scale that does not start at zero, and the page says so. Nothing is shown until the start figure is configured. It does not claim to be an accounting identity.

## Quick start: run it and see it work (about 10 minutes)
Needs Python 3.10 or newer. Nothing else to install (for PDF text, `pdftotext` helps: `brew install poppler` on a Mac, `apt install poppler-utils` on Linux).
1. Unzip civiclens_toolchain.zip into a folder and open a terminal there. Run `python3 investigator.py selfcheck`. Every line should say ok.
2. Make a workspace: `mkdir ~/civiclens && cp sources.starter.json ~/civiclens/sources.json`. Open that file and check `publisher` (the name every release is signed with) and the crawl `seeds` and `allowed_hosts`. Add a host only if you have confirmed it is a public source you want read.
3. One pass: `python3 crawler.py auto ~/civiclens --once`. It crawls, investigates, publishes and builds the website into `~/civiclens/site`. The last line shows what it fetched and how many pages it built. Nothing is shown to anyone yet.
4. Look at it: `python3 -m http.server 8000 --directory ~/civiclens/site`, then open http://localhost:8000 in a browser. Try Verify, Evidence, Changes and Register.
5. Keep it running: `python3 crawler.py auto ~/civiclens --phase before --interval 3600` (use `--phase election` on election days). Leave it on a computer or small server that stays on. If a pass fails it prints the error and keeps going; the site is rebuilt after every pass.
If the first pass finds nothing, that is a result: look at `~/civiclens/crawl_state.json` and the public `activity` feed for fetch failures. Live crawling of real INEC pages has not been tested; expect to adjust seeds and scope rules.

## Putting it online
The `site` folder is plain files, so any static host works: Cloudflare Pages, Netlify or GitHub Pages (all have free plans), or any web server. Set `site.base_url` to your address first so sharing links are complete. After each pass, upload the `site` folder (the host's command line tool or a git push does this). Then copy `site/data/anchors.txt` somewhere the publisher does not control, for example a public repository, so the history can be checked against it.
The crawler must run on a machine you control (your computer, or a small cloud server), because static hosts cannot run it. Use `systemd`, `tmux` or `nohup` to keep it running; a free-tier server is enough for this load.

## Published numbers (results.py)

Numbers only. Nothing is called, ranked or projected, and no individuals are recorded.

Rules enforced in code:
- A row is accepted only with a form link on a host listed in `results.form_hosts` in sources.json (INEC hosts only). Anything else is refused and counted.
- Only per polling unit and per party code totals are stored. Parties are always listed alphabetically, never by votes.
- The same arithmetic checks run on every form: party votes against valid votes, valid plus rejected against votes cast, votes cast against accredited, accredited against registered. A difference is shown as a difference, with no reason attached.
- Every change after first publication is a new version. Old versions are never overwritten.

Commands:

    py results.py template
    py results.py import DIR FILE.csv --election presidential-2027
    py results.py import DIR FILE.csv --election presidential-2027 --snapshot
    py results.py archive-forms DIR --election presidential-2027 --limit 500

`--snapshot` means the file lists every unit INEC currently publishes. Units missing from it are recorded as "no longer listed" (kept visible with their last figures, left out of totals). If they return, that is recorded too.

`archive-forms` fetches only the form links that came with the numbers, honours robots.txt and the delay, keeps the bytes write-once under archive/objects and records the SHA-256. If the file at a link later differs, a new version is recorded and reported. It never guesses URLs.

Pages: Results (national, state, LGA, ward, unit), and for each election a "Changes and discrepancies" page by state listing every changed figure, every form whose figures do not add up, every form no longer listed, and every form listed again. Downloads are one CSV per state with `is_latest` and `listing` columns. Their fingerprints are in the hash-chained history, so the Verify page can confirm a downloaded file.

Revisiting later: `seen_at` is when CivicLens observed a version (UTC), not when INEC uploaded it. The Results page shows a short snippet that rebuilds the figures as they stood at any time.

Not built: a live feed from IReV. Import takes a CSV or JSON you supply. How IReV serves data and under what terms must be confirmed before wiring it. The host `inecelectionresults.ng` in sources.starter.json is unverified: check it, or remove it.

## Two tiers of sources: evidence and context

Figures, findings and results come only from INEC (`crawl.allowed_hosts`, and `results.form_hosts` for result forms). Everything else is kept as context.

To archive pages from other sites, list them under `crawl`:

    "context_hosts": ["example-news-site.ng"],
    "context_seeds": ["https://example-news-site.ng/tags/inec/"],
    "context_max_pages": 100,
    "context_depth": 1

What happens to a context page:
- It is fetched under the same rules as everything else: https, robots.txt, delay, no sign-in, no guessed addresses.
- It is fingerprinted and stored write-once in the private archive. Its origin is recorded as `context:<host>`.
- It is never read for figures, so it can never produce a finding or a result.
- Publicly, only its title, address, fingerprint and the time first seen are shown on the Evidence page, under "Context from other sources". The copy itself is not republished (the publisher owns the copyright), and it can be shown to investigators or a court.
- It is left out of the document change pages.

Do not list social media sites, sites behind a login or paywall, or any site whose terms forbid automated access.

## More checks on published numbers

- **Registered count between documents** (PVC tables page): lists every polling unit code whose registered number differs between two INEC documents or two versions of one document. Registers change over time, so this lists differences and nothing more.
- **Totals against the sum of units**: if INEC publishes ward, LGA, state or national totals, load them with

      py results.py import-totals DIR totals.csv --election presidential-2027

  Columns: level (ward, lga, state, national), state, lga, ward, registered, accredited, valid, rejected, votes_cast, votes_<PARTY>, form_url (an INEC host). The Changes and discrepancies page then compares each total with the sum of the published units in that area and shows the number of units, because a total larger than the sum is expected while units are still missing. Area names must match the names used in the unit rows.
- **Turnout by polling unit**: a description of how turnout (votes cast as a share of registered voters) is spread in bands of ten points, nationally and by state. It uses no party figures and makes no judgement.


## Result forms listed by INEC's results portal (irev.py)

INEC's results portal lists, for each polling unit, the form that was uploaded and when.

**This is collected automatically.** `irev_auto.py` (service `civiclens-inec`) opens INEC's public result pages in an ordinary browser from election day, keeps the answer each page itself receives, files every ward's list, and fetches and fingerprints the forms. It opens a ward again when INEC's upload count for it changes, and works slowly through the rest to notice replaced forms. It does not log in, and does not read, store or reuse the portal's keys. If the portal refuses access it stops for an hour and says so in `sudo civiclens-status`.

- See what would be collected: `python irev_auto.py find DIR`
- One pass now: `python irev_auto.py once DIR`
- Rehearse on a past or mock election: add it under `results.auto.rehearse` with an election id of its own. Mock elections are never filed as real ones.

**By hand, only if the collector is refused or down:** open a ward page on the portal, open developer tools, Network, Fetch/XHR, refresh, right-click the request starting `pus?ward=`, Copy response, save one file per ward in a folder, then run `py irev.py ingest DIR FOLDER --election pres2027` and `py irev.py archive DIR --election pres2027`.

The saved file is kept unchanged with its fingerprint. The request headers are never needed and must not be shared. Only form links on hosts in `results.form_hosts` are kept. The host `inc-s3-cache.incportals.com` is linked from INEC's own portal; its ownership is not independently verified.

Checks, the same for every unit: the same link, document or file on more than one unit; a link whose numbers differ from the pattern the other units in its ward share; a link whose state number differs from the unit's state. The meaning of the numbers in a link is inferred, not documented, so each is a prompt to open the form. Figures are not read from the form images; reading handwriting is not built.


## Evidence intake (intake.py)

A page where anyone can send photos, videos or PDF files about a published result or form. Run it on your own computer first:

1. `py intake.py serve $HOME\civiclens --port 8080`, then open `http://127.0.0.1:8080`.
2. `py intake.py pending $HOME\civiclens` lists submissions waiting for you. `py intake.py show $HOME\civiclens 1` shows the unit, the category, the description, the file fingerprints and the form INEC published for that unit, so you can compare.
3. `py intake.py decide $HOME\civiclens 1 --publish --description "Total differs from my photo."` publishes the record. Use `--hold` or `--reject` with `--note` otherwise.

Files are kept exactly as received, write-once, and never served by any address. The receipt code is shown once and only its hash is stored. No network address, account or cookie is stored. At receipt only the combined fingerprint and the time enter the public history. Publishing shows the unit, category, times, fingerprints and the short description, labelled submitted and not verified; the files stay private. The level is Preliminary unless INEC's own listing shows the same thing (the same form on two units). Submissions are counted, not trusted, because anonymous senders cannot prove they are separate.

Not done: nothing analyses the pictures, so a fake or edited picture is not detected; a fingerprint shows a file did not change after receipt, not that it is genuine. Set `intake.public_url` in `sources.json` when the page is public so the site links to it. Limits are in the `intake` section (files, MB, submissions per connection per day). Before opening it to the public: put it behind HTTPS, test the limits under load, and verify that private photos stay private. If a file shows a child in an illegal way, do not open it again, do not publish it, and report it to the authorities.


## Triage of pages from other sources (triage.py)

Turn it on with `"triage": {"enabled": true, "keep_threshold": 6, "trusted_hosts": []}` in `sources.json`. It applies to hosts in `crawl.context_hosts`, which can be any public site of any kind. INEC's own pages are always kept. Each context page is scored by fixed rules (INEC named, polling unit codes, result form names, election and register terms, counts of voters and votes, discrepancy language, court or tribunal language, trusted hosts; shops, entertainment and near-empty pages lose points). At or above the threshold the page is kept privately with its fingerprint. Below it the page is left: its bytes are not stored, but its address, title, fingerprint, score and reasons are published in `results/triage.csv` and on the Evidence page. `py triage.py list DIR --decision left` shows what was left, `py triage.py explain DIR URL` shows why, and `py triage.py keep DIR URL` overrules a decision so the next crawl stores the page. No language model is used, so a relevant page that uses none of the signals can be left; read the left list.

The crawler still obeys robots.txt, never logs in, and only visits hosts you list. Social networks and similar sites generally require a login or forbid automated access, so they are not crawled. Instead a person can send the link to a public post through the intake page (the link is recorded, not fetched), with a screenshot if they have one.

## Review desk and press page (review.py, press.py)

`py review.py $HOME\civiclens` prints an address with a private token. Open it on your computer. It listens only on 127.0.0.1, refuses requests without the token or with a foreign Host, and shows: submissions waiting (Publish with the public wording you choose, Hold, Reject), reviewed submissions and kept pages (Post to the press page with a headline and note), and pages left by triage (Keep). A file opens only after you click Show file, and only images are shown. Posting adds a headline and a note next to the item's fingerprint and source on the site's Press page. The files and page copies stay in the private archive and nothing is moved or deleted. Withdrawing marks an item withdrawn with a reason; both events stay in the public history. The same actions are available from the command line: `py press.py post DIR submission 3 --headline "..." --note "..."`, `py press.py withdraw DIR 2 --reason "..."`.

## Live numbers (live.py, live.html)

The Live page shows the counts people watch: forms INEC's portal lists, how many have a kept fingerprinted copy, uploads per hour, the latest upload time, the figures printed on the forms loaded so far (plain sums, party votes in alphabetical order, with how many units each total covers), units that do not add up as printed, units whose figures changed, and the size of the public record. Nothing is estimated, projected or called, and only figures from INEC's published documents are summed. The page re-reads `data/live.json` every 30 seconds and shows how old the numbers are, with a warning after 15 minutes.

`py live.py snapshot $HOME\civiclens` writes the file now. `py live.py watch $HOME\civiclens --every 60 --folder $HOME\civiclens\saved --election ekiti-governorship-2026 --build` repeats every minute: it loads any new ward files saved into that folder (already loaded files are skipped), writes the snapshot and rebuilds the site. Live means as fresh as the last time documents were loaded. Keeping it running needs a computer that stays on.

## Figures reported by others (others.py, others.html)

Parties, observer groups, media and anyone else publish numbers too, and INEC's documents alone can miss things. `py others.py load $HOME\civiclens figures.csv --election NAME` records them. One CSV row per figure: source_name, source_type (party, observer, media, candidate, official, other), source_url, as_of, election, level (national, state, lga, ward, pu), the place fields, metric (registered, accredited, valid, rejected, votes_cast, party_votes, forms_uploaded, units_reporting), party, value, note, and an optional saved copy of the document (page, PDF, screenshot). Documents are kept write-once in the private archive; only the fingerprint is public. A changed figure from the same source is a new version and the earlier one stays visible. Rows that fail the rules are refused with the line number and the reason.

The Reported by others page and a section of the Live page show each figure as "reported by the source, not verified by CivicLens", with the source's link. They are never added to INEC's figures. For a polling unit, INEC's form figure is shown beside the reported one. For wards, LGAs, states and the nation, INEC's sum of the forms loaded so far is shown with the number of units, and no comparison is drawn because it may be incomplete. Only counts for places are accepted. Reading figures out of web pages or images automatically is not built; a person enters them or exports them from the source.

## Reading every form, confirming, and logging discrepancies (reader.py, disc.py, chain.py, imgfp.py)

**Order of work.** `irev.py` lists units and `irev.py archive` keeps each form. Then `set ANTHROPIC_API_KEY=...` (PowerShell: `$env:ANTHROPIC_API_KEY="..."`, never put it in a file) and `py reader.py read $HOME\civiclens --election NAME --limit 20` to try a few. The reader sends each form image to the AI service in `reader.api_url` (default Anthropic's). The forms are INEC's published documents and carry handwritten names and signatures of officials, so be sure you accept that before switching it on. Each form is read in 2 passes worded differently. It returns the form type, header, every figure and party vote, figures written in words, the full page text, and anything odd. Passes that agree are stored as `inec-form-ai`: read by AI, awaiting confirmation. They are kept out of the Live totals and shown in their own block. Passes that disagree store nothing and go to the person queue. Cost and speed depend on the provider's price and on image size; the run stops at `max_forms_per_run` and `max_tokens_per_run`, and the token count is printed. Measure on 20 forms before a large run.

**Confirming.** `py review.py $HOME\civiclens` now has a Forms desk. A person types the figures blind, then sees the AI's reading. One person who matches the AI, or two people who match each other, confirm a form (`inec-form-confirmed`); it then counts in the Live totals. People can also tick what they see on the form (overwriting, strike-through, correction fluid, missing signature or stamp, words that differ from digits, an extra note). The AI's remarks on those are never published; a person's tick is Preliminary, and two people make it Established. The Live page shows how often people differed from the AI, so the reading error rate is public.

**The log.** `py disc.py refresh DIR` runs every rule on everything held (it also runs after every import, reading and desk entry, and every round of `live.py watch`): figures that do not add up as printed, the unit code written on a form against the unit it is listed under, the same file, link or document listed for several units, observations by people, the chain of totals, and near identical images. Each item has an id, an evidence level (Established, or Preliminary while it rests on an AI reading, an image similarity or one person), a history, and the fingerprints of the documents behind it. Items are never deleted: when a figure is corrected, the item is marked cleared and stays. Public pages: Discrepancy log and Collation chain, plus `discrepancies.csv`. `py disc.py bundle DIR ID` makes a private package (manifest with SHA-256 of every file, the forms, every AI reading and every typed entry, history, where the public history stood) for a lawyer or a court. Nothing is claimed beyond: these documents do not agree, here they are.

**Chain.** `py chain.py check DIR` compares polling unit forms with the ward, LGA, state and national totals, and each level's totals with the level above, and checks that each published total adds up as printed. A difference is logged only when every piece expected for the place has figures. Totals come from `results.py totals` (INEC's own CSV) or from a form image you supply: `py reader.py read-collation DIR --election NAME --level ward --state Ekiti --lga Efon --ward "Efon III" --url INEC_LINK --file form.jpg`. A total read by AI is Preliminary until a person compares it with the form and runs `py chain.py confirm-total ... --by NAME`.

**Images.** `py imgfp.py calibrate DIR` shows how close the closest pairs of kept forms are. The near duplicate check is off until you have run it on real forms and set `"imagecheck": {"enabled": true, "max_distance_percent": N}`. All forms share a printed layout, so it is a prompt to look, never a finding.

**Private suspicion log (suspect.py).** While reading a form the AI notes every reason to look twice, privately: overwriting, strike-through, correction fluid, an empty signature box, a missing stamp, a figure in words that differs from the digits, more than one hand or ink in the figure boxes, several boxes it could not read, and anything else it finds odd. It also describes the handwriting from a fixed vocabulary (pen colour and type, slant, print or cursive, how certain digits are formed). Across forms, a style that is rare yet recurs on several different polling units (`suspicions.cluster_*` in the config) is logged as a cluster. **None of this is published, counted or named on any public page** unless you set `"suspicions": {"public_counts": true}`, which adds only counts by status to the Live data and never the content. Each suspicion goes to the desk's Suspicions queue, highest score first. A person opens the form and records seen, not seen or unclear, with a name and a note. One person who sees it confirms it (`"suspicions": {"confirmations_required": 2}` asks for two), and only objective items that people confirmed become a public observation in the discrepancy log, through the usual evidence levels: one person's check is shown as Preliminary, two as Established. Anyone not seeing it keeps it private, and the same number of people not seeing it dismisses it. A court bundle includes the private leads about its units, labelled as leads and not findings, with unchecked and dismissed ones too so nothing is hidden. `py suspect.py rates DIR` shows, per kind, how many suspicions people confirmed and how many they dismissed, so you know how far to trust each kind. **Limits:** a machine's description of handwriting is coarse and many people write alike, so clusters will have many false alarms. It is a lead for a person to look at forms side by side. It is not forensic handwriting comparison and must never be presented as such. If it matters in a case, a qualified forensic document examiner must look at the original forms.

## Shares, gap and graphs on the Live page

The Live page shows, from confirmed forms only: each party's votes and share of valid votes, the gap between the two highest (votes and percentage points; a tie is shown as a tie and broken alphabetically for display), turnout (votes cast as a share of registered voters on the units that have both), rejected votes as a share of votes cast, a coverage bar (confirmed units of listed units, with AI-read units waiting for a person shown separately and kept out of every number), bars by party that can be ordered by votes or alphabetically, a line graph of each party's share over time, and a by-state table. The trend comes from `public/live_history.jsonl`, which gets one line each time the numbers change and is never rewritten. All of it is arithmetic on the forms loaded so far: units differ in size and are loaded in no set order, so early shares and gaps can swing and are always shown beside coverage. Nothing is projected, and the page never uses the words winner or declared.

## Reaching people: languages and light pages (lang.py)

Short plain summaries in Hausa, Yoruba, Igbo and Nigerian Pidgin (`ha.html`, `yo.html`, `ig.html`, `pcm.html`) are linked from the top of every page. Each explains what the site is, how to read the Live numbers, how to check, how to send evidence, how to verify and where the data is, and shows the current confirmed-forms figure for each election. They are not translations of the whole site. **The first texts were written by the toolchain's author, not by a native speaker.** Every page says so in that language and in English until a named speaker records a review. `py lang.py export DIR` writes `translations/<code>.csv` (id, English, translation) for a speaker to correct, `py lang.py import DIR FILE.csv --lang ha` loads the corrected file (refused if a `{placeholder}` was changed), and `py lang.py review DIR --lang ha --reviewer "Full Name"` records the check. A review applies only to the exact text it was given, so any later edit puts the page back to draft. Please have each language read by one or two speakers before you promote the pages. Pages stay light: every page is under 60 KB, there are no images or third-party files, the menu scrolls sideways on a phone, and the Live script revalidates instead of re-downloading, pauses on a hidden tab and polls less often when the phone's data saver is on.

## More data: polling unit list, INEC announcements, rules, key dates, incident counts

All five keep every version, store a given document write-once in the private archive with only its fingerprint public, log changes in the tamper-evident history, publish a CSV, and never add a verdict.
- `pulist.py` (page: Polling unit list). Each load of INEC's list is a snapshot. Changes against the previous one (added, removed, renamed, moved, registered number changed) are logged with before and after. A form for a unit that the latest list does not contain appears in the discrepancy log and clears when a list that has it is loaded.
- `declared.py` (page: INEC announcements). A record of what INEC announced at each level, with date, its own words and the document. Beside a party figure it shows the confirmed forms loaded so far, labelled as not a comparison. Totals INEC published as figures go through `results.py import-totals` and are compared on the Collation chain page.
- `legal.py` (page: Rules). The text of the law and INEC's rules **copied exactly from the official source**, with a link and the name of the lawyer who confirmed it. CivicLens never writes or paraphrases the law. `legal.starter.csv` lists the provisions to collect, with links and no text, so nothing is invented. Rule boxes appear on the IReV, Collation chain and Live pages only for lawyer-confirmed text (`legal.show_unconfirmed_on_pages` changes that). A confirmation does not carry over to changed text.
- `dates.py` (page: Key dates). Election days, the register date, petitions filed and judgments, with sources. Deadlines are computed and labelled as computed, from each INEC announcement and filing, by the rules in `dates.RULES` (Constitution s.285(5) 21 days to file a petition, s.285(6) 180 days for the tribunal, s.285(7) 60 days for an appeal, and the Practice Directions' 21 days for notice of appeal, which must be checked). Courts count time in their own ways, so a lawyer must confirm any date before anyone relies on it.
- `incidents.py` (page: Incident counts). Counts reported by observer groups, media, parties and others, shown one source at a time, never added together because two groups may have seen the same incident. Counts only, no names.
Each module's docstring lists its CSV columns. `py MODULE.py load DIR FILE.csv` loads one. For the list of provisions, the official text is the Electoral Act 2026 (Official Gazette No. 40, 2 March 2026). Section numbers in `legal.starter.csv` were read from the gazette's arrangement of sections and must be checked by a lawyer.

## Disclosure to tribunals and others (disclosure.py, page: Disclosures)

Everything that was vetted is already public. When a tribunal, court or anyone else asks for the documents behind a number, `py disclosure.py request DIR --type tribunal --ref "EPT/PRE/2027/01" --election pres [--unit CODE]` logs the request in the public history (type and case reference only, never a person). `prepare` builds one package for the places named, or the whole election: INEC's forms as archived, every machine reading and every person's entry, every discrepancy and its history, the private suspicion leads with who checked them, the figures, the published evidence records, the public history and its anchors, and a manifest with the SHA-256 of every file. **Nothing personal:** every text file is scanned for phone numbers, emails and ID-like numbers and a package with any is blocked; page transcripts are left out because they can contain officials' handwritten names; our own checkers appear as checker-1, checker-2 (the key stays private); files sent by the public are never included. **A person decides what goes out:** `review` records, per part (the forms as one part, then each file), include or exclude by a named reviewer. Release needs every part reviewed by at least `"disclosure": {"reviewers_required": N}` different people (default 1; use 2), and one exclusion removes a part. `status` shows where each part stands. `release --approver "Full Name"` fixes the final package's fingerprint, and the public history records that it was released, its fingerprint, and how many parts the review withheld. `--public` also publishes the package for everyone. Requests can be declined with a reason, which is also public. INEC's forms carry officials' names and signatures as INEC published them. If a court order asks for more than this, a lawyer decides, not this tool.


**Change alerts (alerts.py).** Lists every recorded value that changed, with the previous value, the current value, the source link and when it was seen: polling unit results (per field and per party), collated totals, figures from other sources, INEC announcements, key dates, rule text, incident counts and polling unit list changes. A change is listed, not explained. Outputs: `alerts.html`, `data/alerts.xml` (Atom), `data/alerts.json` and `data/results/alerts.csv`. It runs on every site build, so a scheduler that rebuilds the site keeps the feed current.

**Flags on forms (flags.html).** Off by default (`"suspicions": {"public_flags": true}` turns it on). When on, it lists objective AI flags per form (kind, place, INEC form link, and whether a person has checked it) without any person's approval, labelled preliminary. It never carries the AI's free text, notes, names or handwriting descriptions, and flags a person dismissed drop off the list. The numbers on the Live page are on by default either way. New and replaced IReV forms appear in the change alerts.

**Several AI providers (providers.py).** Put `"providers": [...]` under `reader` in sources.json to read forms through a gateway instead of one service. Each entry: `name`, `kind` (`anthropic`, or `openai` for the common chat format that OpenAI, Gemini's compatibility endpoint, DeepSeek, Ollama and vLLM speak), `model`, `url`, `key_env` (the name of the environment variable holding the key), `accept_images: true` (your statement that INEC's published forms may go to that service; not needed for a model on this machine), `vision: false` for text-only models, and optional `token_cap`. `strategy: "independent_passes"` makes the two readings of a form come from different services. A failing or unreliable provider is skipped, rests after repeated failures, and the call is logged without the key. Answers are cached by image fingerprint. Example: `{"name":"claude","kind":"anthropic","model":"claude-sonnet-5-5","url":"https://api.anthropic.com/v1/messages","key_env":"ANTHROPIC_API_KEY","accept_images":true}`. Tested against local stand-in servers only; no real provider other than the original Anthropic path has been called, and DeepSeek has no image input, so use it for text work, not forms.

**Coverage (coverage.py, coverage.html, data/coverage.json).** Counts documents found, kept, analysed and waiting, addresses that could not be reached, why analyses failed, unresolved and cleared discrepancies, corrections, provider health and the time of the last successful update.

**Settings and rule changes (rules_log.py, rules_settings.html).** Every setting in sources.json (secrets hidden) is listed with the date it took its value, and each change becomes a public event in the hash-chained history and a change alert, with the old and new value and an optional `rule_note` reason. No setting is exempt, including the operator's. It records that a setting changed and when it was first seen different, not who typed it. Boundaries that are not settings: no personal or voter-level data, no non-public systems, no copying INEC's page key. Those are limits of what this code does, not options in the file.

**Also new:** home-page live investigation centre; promise and recommendation tracker (commitments.py, template in templates/commitments.csv; statuses need a named document); a "Verify it yourself" calculator (calc.js, optional `public/calc_defaults.json` with `{"sets":[{"label","total","flagged","source_name","source_url"}]}`; no figures are shipped); a draft charter page.

**Automatic tracking of commitments (track.py).** For each commitment in the tracker (load `seeds/eu_eom_nigeria_2023_recommendations.csv` once with `py commitments.py load WORKSPACE seeds/eu_eom_nigeria_2023_recommendations.csv`), keywords are taken from its own sentence and every kept document version is searched for several of them close together. Matches are listed on the Promise tracker page with the document link, the date first seen and the terms matched, and each new match becomes a change alert. It never says a commitment was or was not met: it lists documents and lets people read them. It runs on every site build, so it follows the crawler automatically. It reads HTML, text and PDF (PDF needs `pdftotext`). Keyword matching will list some documents that only mention the subject and miss some that use different words; the match is a pointer, not evidence of anything.

**DeepDiscovery (deepdiscovery.py, ai_checks.html).** `py deepdiscovery.py run WORKSPACE` builds a dossier of figures from kept documents (title, link, metric, value, place in the document; no excerpts) and asks an AI service to propose checks: two figures equal, parts add up to a total, two figures within N percent. The AI cites figures by id. The program verifies every id, does all the arithmetic and records the result; proposals citing something that is not there are thrown away and counted. If a check differs, a second service (if configured) lists ordinary reasons, shown as AI text beside the numbers. Needs a provider with `accept_text: true` (set it only for services you accept receiving public figures). It is Preliminary and says a difference is a question, not a finding. Tested only against stand-in servers: no real model has proposed a check, so whether it discovers anything useful is unknown.

**Security fixes in this version.** Settings history now hides credentials inside lists, URLs with token parameters and bare key-shaped values; `key_env` must be an environment variable name; `independent_passes` never lets one service read a form twice (the second pass waits instead).

**Benchmark (benchmark.py).** The first thing to run once real forms exist.
- `py benchmark.py reading WORKSPACE truth.csv --election NAME [--publish]`: truth.csv is `pu_code` plus any of `registered, accredited, valid, rejected, votes_cast` and one column per party, typed by a person (two people is better) from the paper form. It reports, per field, exact-match with a 95% interval; how often the two AI passes agreed and were wrong (the dangerous case); how many wrong readings the disagreement rule caught; forms not read; tokens per form and time per call. No single overall accuracy figure is produced.
- `py benchmark.py rediscovery WORKSPACE known.csv`: `known.csv` is `pu_code,kind` for irregularities someone else documented (an observer, a court, a report). Per kind it reports how many CivicLens's discrepancy list also contains, and lists what it found that was not on the known list for a person to look at. The known list is always incomplete, so extras are not errors.
- `py benchmark.py blind-make OUTDIR` writes a synthetic dataset with hidden manipulations and a sealed key plus its fingerprint. Give `dataset.csv` and the fingerprint to whoever tests the system; keep `SEALED_KEY.json` with someone else. `py benchmark.py blind-score OUTDIR/key_fingerprint.txt...` is `blind-score DIR SEALED_KEY.json flagged.csv`: it refuses a key that does not match the fingerprint and reports recall per manipulation type and what the flags meant.
- `--publish` writes the report under `public/validation/` so results, including bad ones, are public.

**Signed checkpoints (merkle.py).** The hash chain shows no line was changed. A signed checkpoint also lets anyone who saved an older one prove the history only grew, and prove one entry is in it, with short Merkle proofs (RFC 6962 and 9162 hashing, Ed25519 signatures, pure Python).
- `py merkle.py keygen` prints a signing seed once. Put it in the environment variable `CIVICLENS_SIGNING_KEY`; it is never written to a file. Back it up offline, because losing it means announcing a new key.
- `py merkle.py checkpoint WORKSPACE` signs the log if it grew (run it after each publish). `py merkle.py verify WORKSPACE` checks every signature, that each checkpoint extends the one before, and that the log still gives the signed roots. `py merkle.py prove WORKSPACE N` prints an inclusion proof for entry N.
- A changed signing key is refused automatically; a person must announce it. The site shows `checkpoints.html`. The protection is only as strong as the number of independent copies of `public/checkpoints.jsonl`, so mirror it elsewhere.

**Flag archive (flagarchive.py) and keep_all.** Rule one is that nothing is missed, so nothing flagged is ever deleted.
- `py flagarchive.py run WORKSPACE` (also run on every site build) records every flag from the form and statistical checks. A flag is written once, its last sighting is updated, and it is never removed, even when a later correction stops it being raised; it is then marked "no longer raised" but kept. The dataset-wide tests S1, S2 and S4 are recorded on every run, including runs that found nothing. Each run has a fingerprint over everything it raised.
- `py flagarchive.py find WORKSPACE --pu CODE --code A1 --csv out.csv` pulls any of it up; `summary` shows totals. Per-form rows stay private; only counts per check go to `public/results/flag_archive_counts.csv`.
- Flags are leads, not findings: honest clerical slips raise the same flags as manipulation, so the archive is built for recall and the published numbers show each check on its own.
- `triage.keep_all` (on in the starter settings) keeps the bytes of every crawled page, even low-scoring ones; the score then only sets priority. Crawling still follows robots.txt, delays and allowlists.

**Named in reports (named.py).** People and institutions that published reports name in connection with election conduct, with place, source and outcome.
- Every entry needs the report it came from, the outlet and date, a short statement in your own words of what the report says, and the outcome on record (reported only, investigated, charged, court finding, cleared, retracted, disputed). Anything past "reported only" needs the document that shows it. The page says CivicLens does not say anyone did what a report says.
- Shown publicly: people acting in a public capacity (office holders, candidates, election officials, party officials). Anyone else is shown after a person has marked the entry reviewed, or when a charge or court finding is documented. Everything else is kept privately and counted. Nothing is deleted; a retraction or clearing is a new version beside the old one, and a named person's response is added to the entry.
- `py named.py load WORKSPACE file.csv`; `py named.py extract WORKSPACE` has an AI provider read saved documents and list names. Only names that appear word for word in the document are kept, and they stay private as candidates until `py named.py promote WORKSPACE ID --category election_official --outlet NAME --date DATE` creates the entry.
- Check attribution, evidence and replies before publishing a named allegation.

**Released photos and videos (media.py).** A reviewed photo or video from a submission can go live as the file itself.
- `py media.py release WORKSPACE ID --file 0 --viewed --no-marked-ballot [--blur X,Y,W,H] [--note TEXT]`. The public copy has all hidden file data (location, device, time) removed. Photos can have regions blurred. The original stays unchanged in the private archive and its fingerprint is shown beside the public copy. The page says a fingerprint does not show a file is genuine.
- Two confirmations are required each time: a person looked at the whole file, and no voter's marked ballot can be read in it. Children are handled automatically: a vision provider looks for anyone who may be under 18, or whose age it cannot judge, and every such head is blurred. If that check cannot be completed (no provider, a picture too dark to examine), or a video shows such a person, the file is held, recorded in `media_holds`, kept privately and still viewable by you. A person then looks and releases with `--children-checked`. The check is a machine's guess of age from a picture and will miss some. Adults, voters and officials are not blurred and are not named by CivicLens. Imagery that shows a child being abused or exploited must never be released or opened again; report it.
- Video has its hidden data removed (needs ffmpeg) but is not blurred here; redact first. `py media.py withdraw WORKSPACE ID --reason TEXT` removes the public copy and leaves the reason and the original fingerprint on the page.

**Coverage by state and coverage-gap flags.** A blind spot is made visible, not accepted.
- `coverage.html` now has, for every state and the FCT, the polling units listed, how many have a portal form, a kept copy, an agreed or confirmed reading, a public photo of the posted paper form, and **portal + public photo** (both available/listed, without assuming independent acquisition, authenticity or agreement). A state with no unit list reads "not examined", never "fine".
- The flag archive now also records coverage gaps: **G1** (nothing exists for the unit) and **G2** (only one copy exists). They are kept like any other flag, are never counted as discrepancies, and appear in `flag_archive_counts.csv` by number. They say what has not been looked at, not what happened at the unit.
- To close the gaps, the public must send photos of the paper form posted at each unit (the submission page already takes them). Reading those photos automatically and comparing them with the portal figures is not built yet.

**Disclosure now includes everything archived, published or not.** A package for a tribunal or court also holds `flag_archive.json` (every flag ever raised for the named places, including flags no longer raised and coverage gaps G1 and G2), `signal_archive.json` (every run of the dataset-wide tests, including runs that found nothing) and `media_decisions.json` (released and held photos and videos with reasons). Files sent in by the public are still not included; whether a court order reaches them is a lawyer's decision. Each part still needs a named person's review before release.

**Continuous cycle (runner.py).** `py runner.py loop WORKSPACE --every 600` chains everything with no manual step: collect public sources (robots.txt and delays respected), ingest ward responses you saved from your own browser (`runner.saved_dirs`), archive forms, read forms and compare public photos (when an AI provider is configured), refresh the discrepancy log, update the flag archive, run DeepDiscovery, find names in saved reports, rebuild the site, and sign a checkpoint (when `CIVICLENS_SIGNING_KEY` is set). Each stage is optional and says why it was skipped. A failed stage is logged to `public/cycles.json` and shown on the coverage page, and never stops the next stage. One cycle at a time (`runner.lock`). Run it under your own always-on machine or service manager.

**Public photo versus portal figures (citizen.py).** A photo in the category "A photo of the result form posted at the polling unit" is read by the same reader and compared field by field with the portal figures. A difference becomes flag C1 in the flag archive. It is one machine reading and a lead; a person checks it. Only photos in `intake.COPY_CATEGORIES` count as a second copy (before, any photo did, which overstated coverage). Coverage gaps are now logged even for an election that has a unit list but no figures yet (before they were skipped).

**Public contracts (ocds.py).** Procurement records in the Open Contracting Data Standard, which Nigeria's federal portal (NOCOPO, Bureau of Public Procurement) and many state portals publish as JSON; the Open Contracting Partnership registry (data.open-contracting.org) lists them. Check each licence before republishing.
- `py ocds.py load WORKSPACE files-or-folder` imports saved release or record packages; `scan` imports any saved `.json` in the archive that is OCDS (the crawler keeps those, and the runner does this each cycle); `check` runs the checks; `show` lists flags.
- Every release is kept unchanged with its fingerprint; a later release is a new version. Checks use only the record and its earlier versions: P1 contract differs from award; P2 value rose between versions (default 25 percent); P3 single tenderer; P4 payments exceed the contract; P5 dates out of order; P6 duplicate buyer, supplier, title and value; P7 value far above peers (a lead only); P8 no payment record published after a wait (default 180 days).
- `"procurement": {"buyers": ["Independent National Electoral Commission"], "increase_percent": 25}` limits checks to listed buyers; everything is still imported and kept. Flags stay forever even when a later release fixes the record. The page `procurement.html` says no line means anyone did anything wrong. Names are as the record gives them; nothing links a person or company to anything outside the record.
- Not done: linking company ownership, comparing contracts with approved budgets, benchmarking unit prices, or checking that goods were delivered. Those need budget documents and delivery evidence that are not yet in the system.

**Polling unit lists (unitdir.py).** Keeps every polling unit list as received (write-once, SHA-256) and compares lists. `py unitdir.py load WORKSPACE file.csv --label "..." --taken 2026-11-09`, then `diff OLD_SHA NEW_SHA`, `ref WORKSPACE table.csv --label "INEC 2021 table"` (columns state,count) to compare state totals with a published table, `show`. Columns: unit, ward, LGA, state, and optionally a code. Without codes on both lists, units cannot be matched one by one (unit wording differs between lists), so unit counts per LGA are compared and a renamed LGA shows as one removed and one added; with codes on both lists, units are matched by code and edits show as "changed". The page `unitdir.html` and `public/results/unit_directory_counts.csv` give counts only and say a difference does not show when or why a unit changed. A list copied by a third party should be checked against the publisher's fingerprint.

**Cross-checks (agreements.py).** Compares records that should agree and keeps every result, agreements included, with the fingerprints of the records used and a sightings count. A disagreement opens an investigation that reopens by itself when either record changes and is marked resolved (never deleted) when they agree. It also searches saved documents for ones that mention the size of the difference near the words "polling unit" and shows them beside the difference. Checks: X1 successive polling unit lists per state; X2 a list against a published reference table; X3 skipped unit numbers inside a ward (lists with codes); X4 units in the results store against the latest list. `py agreements.py run WORKSPACE`; the site build and the runner run it. A disagreement says nothing about why or who. More cross-checks (register aggregates, accreditation against votes, contracts against budgets) are added as the data arrives.

**Hypothesis runner (hypotheses.py).** Lets an AI (or a person) ask questions of our own records. `py hypotheses.py propose WORKSPACE` asks the configured provider for questions; it is shown table and column names only, never documents or row values, so nothing inside a document can steer it, and it needs `accept_text` on a non-local provider. Each question is one SELECT, run in a read-only sandbox: only listed tables can be read (never submissions, form readings or evidence files), writes, ATTACH and PRAGMA are refused by the database itself, 10 second limit, 500 rows. Each query runs twice and counts only if both runs give identical rows. Every run is kept forever with the answer's fingerprint. A person turns a question into a standing check with `approve`; standing questions re-run every cycle and a changed answer is recorded. `add` takes questions from a file. An answer is a count from our records, not a finding. Not yet done: the AI writing Python, not just SQL (needs a separate locked-down container), and any use of the documents' own text. Tested with stand-in providers only.

**Independent timestamps (anchor.py) and court packs (courtpack.py).** A checkpoint we sign proves what we recorded, not when. `"anchor": {"tsa_urls": ["https://freetsa.org/tsr"]}` in sources.json makes each runner cycle send the newest checkpoint's 32 byte fingerprint to one or more RFC 3161 timestamp authorities and keep the signed tokens unchanged; `py anchor.py verify WORKSPACE ID authority_certificate.pem` checks one with OpenSSL (download each authority's certificate from its own site). Tested against a local stand-in authority built with OpenSSL, not against a public one. `py courtpack.py build WORKSPACE SUBMISSION_ID OUT_DIR` builds a folder for a lawyer: the record, the exact line of the public history where the receipt was recorded, the Merkle proof to a signed checkpoint, the public key, timestamp tokens, the unit's published figures and comparison, a draft certificate for electronic evidence with blanks, a manifest of SHA-256 hashes, and `verify_pack.py`, which checks all of it offline with no access to our system. The original files are included only with `--include-files`. A pack shows that a file with this fingerprint was recorded at this time and the record has not changed since; it does not show the photo is genuine. The certificate is a draft: a lawyer must confirm what Nigerian law requires (I understand the Evidence Act 2011 s.84 is the relevant provision) and the person signing must be able to say truthfully what it states.

## V13 documentary proof engine
See [V13_RELEASE.md](V13_RELEASE.md) for the new offline verifier, historical test cases, migration notes and limitations.

## V15 local validation release
See [V15_RELEASE.md](V15_RELEASE.md) for new research pages, archive coverage checker, security hardening, replication and deployment gates.

## V16 private research laboratory
See [V16_RELEASE.md](V16_RELEASE.md) for usage, results and limitations.

## V17 investigation register and historical dashboard
See [V17_RELEASE.md](V17_RELEASE.md). `python research_workflow.py --output research/v17_case_registry.json` builds a replayable case register. The optional private council can prioritize but cannot omit mandatory checks or resolve findings. The existing opt-in historical page exposes only aggregate workflow counts. All 125 documentary checks remain pending primary evidence.

### V17 private review archive and financial research

See `V17_RELEASE.md` and `research/finance_protocol.md`. Use `python review_archive.py WORKSPACE list` / `show ID` / `verify`, `review ID --reviewer ... --decision reopen` or `attach-ai-review ID --provider ... --model ... --response-file ...`. Treat raw model text as untrusted private material. Do not deploy the workspace itself. Financial funding, payments, procurement risks and formal legal findings are tracked separately; `finance_discovery.py`, `finance_import.py` and `finance_audit.py` provide an opt-in documented workflow. Historical data are not proof of fraud. No full treasury export has been acquired.

### V17 public fund tracing
Run `python fund_trace.py` to reproduce the documented 2015 special-funds case and its pending research checks. See `research/fund_trace_protocol.md` and `V17_RELEASE.md` for evidence limits, privacy and import requirements. This is a private investigation output, not automatic publication of financial allegations.

**Ordinary explanations (explain.py).** `py explain.py cells research/v16_cell_audit.json` takes every differing cell and lists the plain reasons the two figures might differ, from the figures and how they are written: formatting (8, 442 against 8,442), one digit differs (with its place), two neighbouring digits swapped, one digit added, a gap of at most 5 votes or 0.05 percent, or a factor of about 10, 100 or 1000. `py explain.py pair A B` does one pair. A candidate explanation is not a conclusion: a typing slip in a spreadsheet explains why two spreadsheets disagree and says nothing about the official record. Differences with no candidate are shown as "no ordinary explanation found" and kept; nothing is dropped because it has a candidate. On V17's 25 differing cells (19 different, 6 unparsed): 20 have a candidate (for example Ebonyi NNPP 1,661 against 2,661 is one digit in the thousands place) and 5 do not (Ondo LP, Akwa Ibom APC, Akwa Ibom NNPP, Plateau NNPP, Zamfara NNPP). Those five need INEC's own declared figures.

## V19 research extensions
See [V19_RELEASE.md](V19_RELEASE.md) for the shared electoral/financial evidence graph, public procurement acquisition/import, conditional campaign cost estimates, private archive search and dashboard opt-in. These are documentary research tools, not legal or electoral outcome determinations.

**V21: Evidence 001 and the vault-to-history link.** See V21_EVIDENCE_001.md. `addup.py` checks forms against their own totals; `transcribe.py` runs blind two-reader transcription with adjudication inside the encrypted vault; `vaultlink.py` anchors the vault's hashes in the signed public history and builds court packs from vault records with an offline verifier; `evidence001.py` runs the whole flow for the INEC certified copies of the 2023 EC8E, EC8D(A) and EC8D forms.

**V22: capture page.** See V22_CAPTURE.md. `capture.py serve DIR` runs a phone page where a witness photographs the result form with a guide frame; the phone fingerprints each original file, checks blur and glare, queues offline, and the witness receives a signed receipt. Files are stored write-once, capture details are kept in write-once rows, and fingerprints enter the signed public history within a minute.

**V23: tribunal packs and witnesses.** See V23_TRIBUNAL_WITNESS.md. `tribunal.py` lists the certified true copies to request from INEC and builds per-capture packs laid out against paragraph 4(5) of the First Schedule (witness list, statement draft, document list, timing record, court pack). `witness.py` and the capture page let a witness opt in to make a sworn statement; their details are sealed to a key that is not on the server and released only with their consent.

**Live test.** `py live_test.py start TESTDIR` runs the capture page with its own test keys and a test election ("livetest"); `cloudflared tunnel --url http://localhost:8090` gives phones an HTTPS address; `py live_test.py report TESTDIR` shows what arrived and builds and checks tribunal packs. Test keys stay in the test folder and are never for real use.

**Deploy.** See deploy/README_DEPLOY.md: one command on an Ubuntu server installs CivicLens from GitHub behind HTTPS with keys, firewall and daily backups; `sudo civiclens-update` applies each improvement after the tests pass and rolls back if they fail.

**V25: AI-run election mode.** See V25_AI_RUN.md. Two different AI models read every form blind, a third settles only disputed digits (2 of 3 per digit, never a guess), checks run with digit ranges, and failed checks are published automatically once a measured accuracy gate on INEC's certified forms has been passed.

**V26: AI agents.** See V26_AGENTS.md. Eleven agents do what volunteers, transcribers, fact-checkers, statisticians, tribunal clerks and editors did on other election projects: integrity watch with an automatic halt, reused-photo detection, cell-by-cell cross-checks against other witnesses and INEC's forms, collation bounds that work with partial coverage, public challenges re-read by other AI models, checks of circulating result-sheet images, news figures extracted by two agreeing models, a published random sample with a 95% range, tribunal packs, a checked daily bulletin and an X broadcast. People remain only where the law needs a person.

**V27: form details and contests.** See V27_FORM_DETAILS_CONTESTS.md. Figures against words (deterministic number-word parser), unit code on the form against the unit it was sent for, a guard that stops an incomplete party list from making a false finding, all 498 contests for 2027 with State Assembly from INEC's list, one capture election per office, and public "My polling unit" and "2027 contests" pages.

**V28: benchmarked integration.** See BENCHMARKS.md and METHOD_CHANGES.md. Risk-limiting audit (SHANGRLA principles), full tabulation of INEC's uploaded forms, confirmation of every AI-based finding by models outside the reading, document forensics and field checks as leads, a gap register with A to E grades, a method manifest, and a public record with an independent verifier (ElectionGuard principles). bench_integrated.py runs a synthetic election with planted problems and scores the whole system.

**V29: agents, collation sheets, reference set.** Accredited agents of every party can send their signed copies on equal terms; collation sheets (EC8B to EC8E) photographed at collation centres are checked against the unit forms, INEC's totals and the sheets below them (INEC will not publish them in 2027); the accuracy gate now runs on a reference set of real EC8A forms transcribed twice by people (refset.py).

**V30: autonomous investigator.** The election is a use case; autonomous investigation is the product. Every 10 minutes the server discovers and collects public documents from official, news and observer sources (allowlist and robots.txt), takes out measurable statements, connects them across documents, opens cases where they differ or where a promised figure has no later document, steers the crawler with each open question, tests ordinary explanations, verifies against the archived files, publishes only what survives, and reopens cases when new evidence appears. The homepage shows this live; photo capture is at /capture. `sudo civiclens-acceptance` runs the 72-hour test.
