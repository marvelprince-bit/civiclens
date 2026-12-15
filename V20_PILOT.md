# CivicLens — Seven-module evidence pilot (V20 development branch)

## Purpose and baseline control

This additive development branch implements a small end-to-end workflow; it is **not** a validated national election service. V18 remains the frozen Study 001 baseline. SHA-256 of the original V18 archive: `be9e6a9dff67c46b3417757ea1b7f6517e527827ff39b41a78e198c431de8e63`. All files from the V19 archive were compared byte-for-byte before packaging; none was changed. The public-finance, research and existing election modules remain available, but the new pilot database does not yet share their live ledger or financial graph. Do not merge research output into production automatically.

## Seven-module specification and implemented slice

| Module | Implemented in `evidence_workflow.py` | Required before a real pilot |
|---|---|---|
| 1. Intake | Bounded image/PDF collection; declared source, observed time, roster scope, receipt time, immutable submission ID; encrypted offline staging and idempotent sync on trusted workstation | Contributor-facing secure upload; public-key device encryption, mobile offline queues and consent, separate source identities, authenticated source acquisition |
| 2. Vault | Fernet-encrypted originals and event payloads in SQLite; SHA-256 original hashes; append-only event chain; read audit events; encrypted database backup and replay verification | External checkpoints, role isolation from disk/key, key rotation and recovery, retention/access deletion policy, infrastructure security |
| 3. Document intelligence | Opt-in adapter for V19's OpenAI-compatible/Anthropic vision providers; strict schema; null rather than inferred zero; separate upper/lower valid totals and ballot accounting fields; original bytes retained; model responses and prompt metadata archived | Live-model testing, form-specific schema mapping and source/header checks, field confidence calibration, PDF/image sandbox and real-document reference labels |
| 4. Reconciliation | Internal arithmetic and direct parent-child collation checks across polling unit, ward, LGA, state, national; no comparison if roster completeness not asserted or records incomplete | Primary-source validation; election-specific regulations, accounting semantics, collation exclusions/cancellations and roster accuracy; integration with V19 formal proof engine |
| 5. Explanations | V19 ordinary number-pattern hypotheses on applicable differences; mandatory unresolved status for contradictory/unknown readings; no causal attribution or fraud decision | Validated rules and statistical models; real error attribution, independent assessment, multiple comparison control |
| 6. Workspace | Role-scoped CLI; document queue, two distinct reviewer accounts, optional assignment, blind entries, third-role adjudication, challenges and revised decisions; archived AI search and later review | Independently recruited reviewers; reviewer UI, case-level permissions/identity and conflict-of-interest management, escalation, distinct cross-document version adjudication |
| 7. Public portal | Explicit publisher-generated static aggregate HTML and JSON summary; polling-unit coverage by state, other collation-level counts, check counts; prior publications and correction links retained | Secure public serving, actual geographic mapping, approved source redaction, public challenge workflow, reviewer-approved finding-level reports, status/uptime monitoring |

No automatic allegation publication. Distinct software accounts do not prove independent human reviewers. Multiple models reading one image are not independent documentary sources. An original's integrity hash does not authenticate its creation or content. The pilot separates transcription review from source authenticity and election-outcome verification.

### Coverage states

- `missing`: no captured original; not proof the record does not exist.
- `unavailable_reported`: intake recorded an access problem; not independently authenticated.
- `awaiting_review`: original received, no adjudicated reading.
- `reviewed_incomplete`: adjudicated reading still has missing required data.
- `reviewed_inconsistent`: at least one local check fails.
- `reviewed_reconciled`: all specified local checks reconcile; does not guarantee cross-level reconciliation or source authenticity.
- `conflicting_submissions`: differing hashes at one node or the same hash at different nodes; blocks automatic selection, even for benign versions. Resolving cross-document conflicts is a future feature.
- `conflicting_reviews`: adjudicated readings of copies disagree.
- `challenged`: the current decision has an unresolved challenge.

The roster is immutable per scope; new versions use a new scope ID. Roster completeness is a recorded operator assertion, not an official certification. Every node is accounted for in the private register and public aggregate counts. The public page includes no raw evidence, reviewer names, candidate/party figures, original source references, AI payloads or individual polling-unit IDs. State IDs and scope labels are administrator-controlled public identifiers: do not embed sensitive data in them. Published summaries are snapshots; regenerate and publish a correction after a challenge or new evidence. Direct public challenges are not implemented; authorised reviewers can record them. HTML summaries are static, not a hosted dashboard.

## Install and start

Use a separate trusted local machine/account, Python 3.11+ and the installed dependencies `cryptography` and `Pillow`; tested here with cryptography 46.0.4. Install only from verified packages and review dependency security before use. V19's existing modules have their own requirements and configuration. Do not run the new pilot as a public HTTP service. Keep the database and credentials out of any Git repository or public directory.

```bash
python -m unittest test_evidence_workflow -v
python pilot_demo.py /path/to/new-demo-output
```

The demo creates a temporary encrypted database, six deliberately synthetic files, synthetic reviewers and simulated model responses. No real observer or election data. Outputs are a safe synthetic coverage HTML file and a JSON research report; the temporary database and credentials are destroyed after the demo.

The CLI accepts a local SQLite file, an action, JSON arguments in `--input`, and explicit file inputs/outputs. It never writes an output file over an existing file. Create a Fernet key and store it in your protected secret manager; expose it in `CIVICLENS_PILOT_KEY` only to a trusted operator. Never distribute the database decryption key to contributors. Initialise a new database:

```bash
python evidence_workflow.py PRIVATE/pilot.sqlite init
```

The output contains the initial administrator token. Store it securely; do not log or share the token. Set `CIVICLENS_PILOT_TOKEN` to the appropriate account's randomly generated token for each action. Example inputs below describe parameter names; use distinct tokens. `account` returns a new random token; administrator creates separate named accounts for intake, extractor, two reviewers, adjudicator, publisher and auditor. The program trusts the service operator and filesystem owner. The token checks are application-level guards, **not** an OS or multi-tenant security boundary. A person with direct access to the DB and key can bypass them.

| CLI action | Role | JSON input / files |
|---|---|---|
| `account` | admin | `{"user":"reviewer-a","role":"reviewer"}` |
| `roster` | admin | `scope`, `source`, `parties`, `nodes`, `complete` (each node: `id`, `level`, `parent`; root parent null) |
| `capture` | intake/admin | `scope`, `node`, `submission`, `source`, `observed_at` (optional); `--file original.png` |
| `stage` | trusted offline operator with key | same capture metadata including `observed_at` (null allowed); `--file original.png --output packet.bin` |
| `sync` | intake/admin | `--file packet.bin`; same ID and metadata/content is idempotent; collision rejected |
| `queue` | reviewer/adjudicator/extractor/auditor/admin | `scope` |
| `original` | reviewer/adjudicator/extractor/auditor/admin | `sub`; `--output private-image.png` (exports decrypted data; protect it) |
| `extract` | extractor/admin | `sub`, `provider_config`, `confirm_external_processing:true` (see below) |
| `ai-response` | extractor/admin | `sub`, `provider`, `model`, `raw`, `reading`, `confidence` (optional; raw remains private) |
| `archive-search` | auditor/adjudicator/extractor/admin | `query` (optional), `limit` (optional) |
| `archived` | auditor/adjudicator/extractor/admin | `event` (archive ID) |
| `archive-review` | reviewer/adjudicator/extractor/auditor/admin | `event`, `note`, `second_opinion` (optional; not a fact) |
| `assign` | adjudicator/admin | `sub`, `reviewers` (two account IDs) |
| `review` | reviewer | `sub`, `reading` |
| `desk` | reviewer/adjudicator/auditor/admin | `sub`; reviewers only see their own reading until both are recorded |
| `decide` | adjudicator | `sub`, `reading`, `note` |
| `challenge` | reviewer/adjudicator/auditor | `sub`, `note` |
| `summary` | publisher/admin/auditor/adjudicator | `scope`; private node/check register, not a public report |
| `publish` | publisher/admin | `scope`; `--output coverage.html`; public aggregate JSON printed |
| `publication-history` | publisher/admin/auditor | `scope` |
| `verify` | admin/auditor | no input |
| `backup` | admin/auditor | `destination` (must not exist) |

Example: `python evidence_workflow.py PRIVATE/pilot.sqlite review --input private-review.json`.

A polling-unit reading includes exactly the following keys: `figures` (`registered`, `accredited`, `issued`, `unused`, `spoiled`, `rejected`, `valid_top`, `valid_bottom`, `used`) and `parties` (all declared roster party IDs). Collation readings use `registered`, `accredited`, `rejected`, `valid_bottom`, `used` and the same party roster. Counts must be nonnegative JSON integers or explicit null. Never encode an unreadable number as zero. Current check semantics are generic and must be confirmed against the specific form and election regulations. No automatic conversion of a V19 single valid field into two independent readings.

OCR adapter requires a trusted configuration for the existing V19 provider interface, e.g. `{"name":"approved-provider","kind":"openai","model":"YOUR_APPROVED_VISION_MODEL","url":"YOUR_APPROVED_HTTPS_ENDPOINT","key_env":"OPENAI_API_KEY","accept_images":true}`. Operator must establish lawful disclosure and approved provider before enabling. Images (which may include names/signatures) are transmitted to that endpoint; no provider secret is stored by this module. Provider outputs up to the configured size cap are archived before normalization, including empty/malformed JSON, with disposition records. Transport failures are logged as failures; never invent missing output. Oversize responses are rejected and unavailable internal reasoning cannot be archived. Model confidence is not calibrated. This adapter was tested with mocked transport only. PDF originals remain opaque; do not render untrusted PDFs in this process.

## Security and operational limits

The prototype encrypts evidence bytes and event payloads, not the SQLite engine, filesystem metadata, account identifiers, role names, token hashes or all derived exports. Only use a restricted OS account. High-entropy random tokens are stored by hash. Secrets should be managed outside shell history and process logs. External key loss makes recovery impossible; encrypted backups and keys require separately secured storage. Backup restore has been tested locally. The event chain detects ordinary alteration, but a privileged party controlling the database and key can rewrite the chain; retain verified head hashes externally. No trusted external timestamp, key management service, hardware-backed device identity, revocation/rotation, isolation of untrusted parsers, web authentication, independent penetration test or disaster-recovery exercise has been completed. Offline packets are for trusted workstations sharing the key, **not** independent mobile contributors or untrusted field devices. Plan public-key envelopes and separately authenticated submission identity before a distributed rollout. Local replay scans the event log on each operation: this is a low-volume reference implementation, not a nation-scale throughput claim.

No representative EC8A images, independent human annotations, real OCR trial, or peer-reviewed scientific evaluation were obtained for this branch. Study 001 remains the preliminary scientific baseline. No live production network, pilot partner, legal signoff or independent security audit. Keep public deployment closed until those are addressed. V19 financial intelligence is preserved byte-for-byte; its validation is a separate research track.

## Actual test evidence

- `V20_LEGACY_RESULTS.txt`: unchanged V19 suite, 527 tests, one failure in timestamp-authority verification. Isolated retry passed; intermittent failure remains open. 526 of 527 passed on that run. Do not claim full green suite.
- `V20_ANCHOR_RETRY.txt`: isolated retry of the failing test.
- `V20_PILOT_TEST_RESULTS.txt`: 16 targeted synthetic integration tests passed, including mocked provider transport, blind review, missing fields, hierarchy checks, encryption, tamper detection, offline replay and backup restore. No live OCR or human subjects.
- `research/v20_demo`: generated synthetic demonstration, not a real-world study.

## Pilot deployment gates

1. Freeze build, source hashes, environment, prompts, and validation plan; keep V18 baseline unchanged.
2. Obtain lawful representative historical forms and separate development/held-out partitions, preserve version families, record access failures.
3. Recruit independent human annotators, resolve differences blindly, measure OCR and reconciliation accuracy, false positives, missed discrepancies, abstention and source independence. Report failures and confidence intervals.
4. Test case assignments, contributor privacy and threat model with a pilot partner; independent legal/security reviews and operational runbook; authorise any external image processing.
5. Verify roster and evidence coverage; perform production-like load, backup and incident exercises; publish only reviewed bounded findings with corrections. No national coverage promises.

The first five modules are the verification engine. The reviewer workspace and publication layer are deliberately narrow vertical slices, so they can be evaluated end to end without deploying an unvalidated platform.
