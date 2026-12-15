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

**Synthetic election, 2,000 polling units, 60 planted problems.** Each simulated AI reader independently misread a digit in 2% of cells and could not read one in 3%.

| Run | Problems found | False findings | Reused-photo leaks | Accuracy of readings | Risk-limiting audits | Independent verifier |
|---|---|---|---|---|---|---|
| Before confirmation was added | 57 of 60 | 6 about units, 1 about an area | 0 | | | |
| After the first confirmation step | 58 of 60 | 2 about units, 2 about areas | 0 | 99.994% where read | All 3 party pairs confirmed at 5% risk (84 to 329 draws) | Passed |
| 300 units, final code | 20 of 20 | 0 | 0 | | | Passed |

Every false finding traced to two causes, both now fixed:
- two readers making the same mistake;
- the tie-breaking model later "confirming" its own reading.

The confirmation rule now excludes every model that took part in a reading. The 2,000-unit run has not yet been repeated on the final code.

**Risk calibration, simulated.** In 400 elections where the reported order was wrong, none were confirmed; the limit was 5%. In 40 elections where it was right, all 40 were confirmed, needing a median of 227 draws at a 55/45 split.

**Real 2023 figures.** INEC's national APC total is 10,929 below the sum of its state rows. LP, NNPP and PDP match to the vote.

**Not yet measured:**
- reading speed at national scale (`py bench_integrated.py throughput OUT`, and `scale OUT` for the checks without AI);
- any real AI model reading real forms (the accuracy gate);
- the 2,000-unit run on the final code.
