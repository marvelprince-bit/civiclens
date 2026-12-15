# CivicLens V13 — documentary integrity proof engine

## Scope
This is an additive research release based on FINAL (12). It is not an election certification system, a risk-limiting audit, a fraud detector, or a production deployment. No network access, OCR service or secret key is required for the new offline verifier. The original toolchain remains present.

## Quick start
From this directory, Python 3.11+ (original optional dependencies still apply):

```sh
python investigator.py selfcheck
python integrity.py prove research/nigeria_2023_declaration.json /tmp/declaration-proof.json
python integrity.py verify /tmp/declaration-proof.json
python integrity.py verify research/nigeria_2023_pvc_certificate.json
python -m unittest test_integrity test_citizen_runner test_coverage_state test_flagarchive
```

On Windows replace `/tmp/declaration-proof.json` with a writable local path. The bundled proof files are already generated. To pin a proof independently, retain its `sha256` value outside the publisher's control and pass it to `verify --expected-sha256 HASH`.

For a populated existing CivicLens workspace:

```sh
python integrity_workspace.py WORKSPACE ELECTION_ID WORKSPACE/private_proof.json
python integrity.py verify WORKSPACE/private_proof.json
```

The workspace adapter excludes party and candidate counts and photos, includes aggregate ballot accounting only, and does not assume the local roster is complete. If `runner.integrity_proofs` is explicitly set to `true` in `sources.json`, the runner writes private proof files to `private_proofs/` and logs counts and the package digest; it does not add proofs to the website. Protect the workspace and review all source metadata before public release. Copy the workspace before upgrading; citizen comparison history is added automatically when opened, and old comparisons without a current token are excluded from active C1 flags until reprocessed. The original `two_independent_copies` JSON field remains present as zero (independence not established), and a new `portal_and_public_photo` count captures the former pairing. Zero does not mean there are no independently acquired copies.

## What changed
- `integrity.py`: typed input validation, explicit roster scope, source dependency graph, shared lineage for identical declared hashes, conservative missing/conflicting count bounds, exact integer and rational arithmetic for equalities, inequalities and percentages, deterministic JSON certificates and offline recomputation. Roots are declared, not authenticated. Equal bytes are shared evidence; different bytes are not proof of independence.
- `integrity_workspace.py`: current-ledger extraction with optional archive byte hash verification. Sources are all treated as a shared acquisition group unless a separate, documented origin is supplied through the standalone schema. File hashes do not certify the values read from them. Empty workspaces fail closed.
- `citizen.py`: EC8A form and polling-unit identity checks, all required numeric fields and available party rows needed for a match, comparison against current portal state, caching of successful machine readings, and append-only history per portal state. A match is agreement on supplied fields, not source authenticity or completeness of the full official party roster.
- `coverage.py`: portal/photo availability no longer implies independent acquisition.
- `flagarchive.py`: active C1 flags require current-state comparisons. Older history retained.
- `runner.py`: optional local proof generation.
- `test_integrity.py`, `test_citizen_runner.py`, `test_coverage_state.py`: added and adjusted regression tests. The coverage assertion was deliberately corrected, not suppressed; it now asserts zero proven independent pairs and one availability pair.

## Historical fixtures (research, not a new allegation)
The two input JSON files contain manually transcribed public aggregate numbers from INEC's 2023 General Election Report, printed pp. 117–118, 418. URL and locator are in each source entry. Source: https://wp1.inecnigeria.org/wp-content/uploads/2024/02/2023-GENERAL-ELECTION-REPORT-1.pdf . The indexed PDF text was accessible, but page screenshot retrieval failed. Original PDF bytes were not downloaded or hashed. Visual verification of the original is required before public reliance. OpenPolls Africa (https://openpolls.africa/voters) has previously documented the table-vs-narrative PVC discrepancy; do not claim novelty. No individual voter data or names are included.

1. National declaration: valid + rejected = votes cast (24,965,218). Votes cast <= accredited <= registered. Reported turnout 27.05% agrees with accredited/registered; the stated collected-PVC denominator yields 29.00%.
2. PVC table: all 37 jurisdictions sum to 93,469,008 registered and 87,209,007 collected. The narrative gives 87,394,106 collected, 185,099 more. In the indexed text, Taraba's collection percentage is printed as 99% but its two counts imply approximately 90.25%. Check against original image before publication. All 37 collection counts are <= registration counts.

The fixtures do not authenticate underlying records, establish actual ballot outcomes, or establish intent. Different dates and definitions may explain differences; the report needs a response or clarification. The 82 checks comprise 5 declaration checks, 74 table row checks and 3 aggregate comparisons. Three are flagged (one is a conditional out-of-bounds total); the others reconcile.

## Input schema / semantics
See `research/*.json` inputs. `sources` are nodes with unique `id`, optional `origin`, `parents`, and optional SHA-256. `units` is an explicit roster; each can include per-metric `caps` with `max` and `source`. `observations` bind unit, metric, nonnegative integer value and source. Conflicting or missing observations are not averaged or zero-filled. A bound is an assumption supplied with its own source; if contradicted it is discarded. Unbounded maxima are JSON null. A complete roster is an explicit assertion, not inferred. `totals` compare reported counts to aggregate conditional intervals; without complete scope they abstain. `checks` supports `sum_eq`, `le`, `percent_eq` (round-half-up, integer-scaled reported percentage). Bounds are per metric and do not solve a joint constraint optimization problem. Each `reported_exact` value is a documentary point assumption, not verified truth. Unknown roots are grouped conservatively; sources with common declared ancestors share roots. Declared origins may be incorrect and require human review. Verification detects altered calculations or content, but a fully regenerated package can only be detected against a separately retained digest. No signatures or trusted time are supplied by the new standalone module (existing modules provide separate functions).

## Validation and outstanding work
See `research/scale_benchmark_result.json` for the synthetic one-metric scale experiment and `V13_TEST_RESULTS.txt` for selected regressions. All required files pass selfcheck. The selected regression suite passed; the complete original suite is not certified. No third-party AI calls, national polling-unit image audit, legal review, independent replication, production traffic test, or award submission was performed. No raw CCIJ or Nigeria 2.0 national archive was acquired or redistributed. Public dataset catalogue: https://github.com/anndawn/Nigeria-2023-election and https://github.com/nigeria2/data-ng-election-2023 ; verify data reuse permissions, document provenance, and privacy before bulk ingestion. Remaining research includes cross-level joint constraints, source authentication, legally validated rule versions, human review, independent historical labels, false-positive benchmarking, and infrastructure load testing.
