# CivicLens against the international benchmarks (V28)

Methods were adopted from published papers and specifications. No code was copied: SHANGRLA's and ElectionGuard's repositories could not be opened in this session, and Testigo Digital's material is © Proyecto FITE, so only its principles are used, with credit.

| Benchmark | What it is best at | What CivicLens adopted | Where CivicLens goes further | Where CivicLens falls short |
|---|---|---|---|---|
| Enhanced Audit (Enhanced Voting, Georgia) | Every ballot image read and compared with the official count | `tabulate.py`: every result form INEC uploads (all versions) read in parallel and summed against every collated total | Also compares the form posted at the unit (witness photo) with the uploaded form, and flags replaced uploads | Not yet run at national scale on real forms; images can be altered at source, which is why posted-form photos and certified copies matter |
| SHANGRLA (Stark) | Formal statistical guarantee on a reported outcome | `rlacore.py`/`rla.py`: assertions, batch comparison by polling unit, draws proportional to size from a public seed, betting test; worst case for missing evidence and unclear digits | Seed tied to a signed checkpoint; every audit recomputable by the public verifier | Audits the order of parties in the sum of unit forms, not ballots, and not the presidential spread rule; close margins need a full check of certified copies |
| Testigo Digital / FITE (Colombia) | Document forensics, multilevel reconciliation, manifests, documented corrections | Forensics kept separate from figures; no AI output published without confirmation; gap register with A to E grades and "no comparator" labels; method manifest; correction log | Confirmation is automatic: models that took no part in a reading re-read every cell a finding relies on; collation proofs work with partial coverage | No human reviewers by design; forensic signals are leads only; copied-region detection takes about 8 s per 12 MP photo |
| MundX (Nigeria) | Operational AI extraction, live monitoring, replacement detection, legal support | Figures against words, unit identity, replacement detection, contests directory, unit pages | Own witness evidence, measured accuracy gate, signed record, free and open | MundX is live and proven in Ekiti and Osun; CivicLens has not run a real election |
| GroundWatch (Kenya) | Field collection: offline capture, GPS, 21 automated checks | Offline capture (V22), duplicate photos, location spread, rapid batches, photo time, GPS mismatch, digit tests (file only) | Checks run against INEC's own documents too | Location is optional for witnesses; no geofence |
| ElectionGuard (Microsoft) | Elections anyone can verify, with published records and verifiers | `record.py` export with a signed manifest; `verify_record.py`, standard library only, rechecks history, checkpoints, audits, sample and bounds | Covers the result chain from unit to nation | No ballot encryption or cast-as-intended checks; CivicLens never touches ballots |
| CivicLens's own work | Autonomous investigation, recoverable research archive, verification that accounts for uncertainty, public financial intelligence | Digit-level unclear readings everywhere, and the investigator, archive, finance and procurement modules from earlier versions | | |

## Measured results

**Synthetic election, 2,000 polling units, 60 planted problems, final code.** Each simulated AI reader independently misread a digit in 2% of cells and left 3% unread.
- 58 of 60 planted problems found (96.7%). The 2 not published were held because they could not be confirmed, not missed silently.
- 0 false findings about units or areas, and 0 reused photos turned into findings.
- Reading accuracy where a digit was given: 99.994%.
- All 3 risk-limiting audits confirmed at a 5% risk limit, after 84 to 329 draws.
- The exported record passed the independent verifier.

Earlier runs, before confirmation by models outside the reading, produced 7 and then 4 false findings. Every one came from readers repeating the same mistake.

**National scale, every check after reading, 176,846 units and 206,632 collated totals:**

| Step | Time |
|---|---|
| Read the tally | 2.4 s |
| Bounds for every total | 15.1 s |
| Patterns | 6.7 s |
| Gap register | 7.9 s |
| Audit (2,000 draws) | 0.15 s |

All 178 planted wrong ward totals were found. The gap register was quadratic and took over 14 minutes before this was fixed.

**Reading speed, simulated:**
- 64 parallel readers at 0.5 s per AI call: 640 forms in 34.8 s, or 18.4 forms a second, with 4 AI calls per form. That projects to 2.7 hours for 176,846 units.
- 256 readers at 4 s per call: about 3.1 hours.
- Provider rate limits, not CivicLens, set the real figure.

**Risk calibration, simulated.** In 400 elections where the reported order was wrong, none were confirmed; the limit was 5%. In 40 elections where it was right, all 40 were confirmed, needing a median of 227 draws at a 55/45 split.

**Real 2023 figures.** INEC's national APC total is 10,929 below the sum of its state rows. LP, NNPP and PDP match to the vote.

## Not proven

- **Real AI models on real forms.** The accuracy gate is the test. Its current reference is a state collation sheet (EC8D(A)), not polling-unit EC8A forms, so a reference set of EC8A forms with known figures is still needed.
- **Live election use.**
- **Tribunal acceptance.** No lawyer has reviewed the packs.
- **The audit's scope.** It checks the order of parties in the sum of INEC's unit figures. It does not establish the constitutional outcome: the presidential spread requirement is not audited.
- **Collecting INEC's results without a person.** Saving the portal's ward listings still needs a person with a browser, by design: CivicLens does not reuse the portal's internal keys.
