# CivicLens V15 — validation and deployment readiness (2026-12-15)

This is a local engineering/research release based on the exact V14 ZIP, not a certified election system or public deployment. It does not infer misconduct or election outcomes. No third-party systems were load tested, no credentials used, no emails sent, and no external signoffs obtained.

## Enable research pages in a local workspace
In the existing `sources.json`, merge into `site`:

```json
{"historical_research": true, "documentary_summary_election": "your-local-election-slug"}
```

Enable these fields only after approving permitted publication of the corresponding aggregate data. Historical fixed release fixtures are replayed on each build; their underlying source assumptions are not authenticated. Current summary explicitly checks the selected local ledger, not national coverage; proof details remain private. Run `python civiclens_site.py build WORKSPACE`. The existing runner invokes this builder. Remove the fields to remove the new pages on rebuild. For optional private proof export, see V13 `runner.integrity_proofs`. Never expose the workspace or raw archive itself. If a build fails, do not deploy partial output; build into a fresh staging directory and publish only on success.

## Local engineering completed
- Historical dashboard with all 37 certificate replays, 774 LGA derived subtotal rows, comparative summaries and fixed source identifiers. A different Decimal-based calculation implementation produces all 37 classifications with zero mismatches; both implementations use the same derived inputs.
- Current documentary summary of aggregate accounting check statuses. No raw private proof or per-unit data is exported. Local inventory is explicitly incomplete/unknown as a national roster. Not a replacement for live hierarchical collation validation.
- Local roster-aware image/archive checking (`archive_coverage.py`) validates expected relative paths, rejects traversal and symlinks, detects missing/unpinned/mismatched/unsupported payloads and duplicate byte groups. It cannot determine authenticity or fully decode images. Trusted expected roster and digests required; never run on changing/untrusted filesystem.
- Targeted security fixes to provider redirects/response limits, exclusive runner locks, upload size/framing, concurrency, rate-counter locking/size and idle timeout. No production security certification. Stale locks require operator confirmation before removal.
- 600 loopback static HTTP requests with 12 workers and byte validation: all succeeded; six sampled files restored from a copy. See `research/v15_local_load_result.json`. Not a production or end-to-end workload.
- Evaluation scoring utility, external research protocol, legal/security review brief and draft external requests. No actual external review or causally validated error attribution.

## Reproduce

```
python investigator.py selfcheck
python -m unittest discover -v
python research/v15_replication.py
python research/v15_local_load.py research/v15_local_load_result.json
python archive_coverage.py PRIVATE_ARCHIVE expected_roster.json private_report.json
python research/v15_validation_score.py externally_adjudicated.csv
```

## Release gates (must remain open until evidence exists)

| Gate | Status |
|---|---|
| Historical full image archive | BLOCKED: DocumentCloud links and direct network access failed. CCIJ reports 169,353 files; no image bytes newly obtained or verified here. |
| Independent academic replication | OPEN: protocol/second implementation ready; external independent reviewer required. |
| Real-world error attribution | OPEN: arithmetic repairs, proposed methodology and scoring implemented; authorized labeled originals and causal evidence needed. |
| Legal and privacy review | OPEN: legal source inventory and counsel brief prepared, qualified external counsel required. |
| Comprehensive security audit | OPEN: targeted local fixes tested; independent review of entire application/deployment required. |
| Live production load testing | OPEN: loopback static test passed; authorized staging/production-like target required. |
| Dashboard integration | LOCAL IMPLEMENTED: current local aggregate checks and historical results; no live deployment. |
| Full test suite | See V15_TEST_RESULTS.txt for actual final-run results. |

See `research/validation_protocol.md`, `research/legal_security_review.md`, and `research/external_review_requests.md` for details. Release hashes prove identity of bytes, not authorship or correctness. Review all inherited V13/V14 limitations; nothing in this release supersedes evidence caveats.

Final local regression result: 479/479 tests passed (103.791 seconds), plus standalone synthetic scoring smoke test and the measured staging experiment. The test log is included. This is not a proof of absence of defects.
