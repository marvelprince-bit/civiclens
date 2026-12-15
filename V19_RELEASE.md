# V19 — Unified evidence intelligence

Based on the uploaded V18 Ordinary Explanations archive. Prior election, finance, cryptographic and research modules remain available. V19 does not establish misconduct, original document authenticity, actual national expenditure or personal liability.

## Run locally (Python 3)

```bash
python investigator.py selfcheck
python -m unittest test_v19 test_explain test_finance_archive test_fund_trace test_v17 -v
python evidence_graph.py --summary --output research-summary.json
python evidence_graph.py --output PRIVATE-graph.json
python review_archive.py WORKSPACE search 'hypothesis'
python review_archive.py WORKSPACE show EVENT_ID
python review_archive.py WORKSPACE review EVENT_ID --reviewer REVIEWER --decision reopen
python review_archive.py WORKSPACE attach-ai-review EVENT_ID --provider PROVIDER --model MODEL --response-file response.txt
```

Set `site.historical_investigations` to true in WORKSPACE/sources.json for an opt-in historical aggregate dashboard. No imported private graph, source material, or AI archive is included by that dashboard. Existing dashboard switches remain unchanged.

## Procurement acquisition and analysis

Registry: https://data.open-contracting.org/en/publication/64 (BPP NOCOPO). The registry lists JSONL.GZ annual exports and identifies serious date, scope and release quality limitations. The 2026 export URL was located but download could not be completed (DNS/network unavailable). Check publication policy and licence before acquisition/reuse. With authorised connectivity:

```bash
python public_acquisition.py WORKSPACE 2026 --confirm-public-reuse
python procurement_intelligence.py WORKSPACE DOWNLOADED.jsonl.gz --confirm-public-reuse --output PRIVATE-procurement.json
python evidence_graph.py --procurement PRIVATE-procurement.json --output PRIVATE-graph.json
```

The acquisition command uses the existing robots-aware crawler and a fixed annual export endpoint. It refuses unapproved redirects. If the publisher redirects to a different host, use a separately approved manual download, not a bypass. Raw snapshots are retained under a restricted workspace folder. The importer handles compiled JSONL, exact NGN amounts and ambiguous versions, duplicates, supplier IDs and missing transaction evidence. It does not infer company ownership from a name, assert ultimate beneficial owners, or establish actual settlement. Corporate links are published identifier claims, not authenticated registry matches. Review the source and report together; the private extension report is not a signed independent certificate. Source files must be preserved. Only mock/synthetic procurement data tested in this release; nationwide data not imported.

## Campaign activity cost model

Input is reviewed JSON with `scope`, `currency: NGN`, `sources` (URL and locator per ID), and `items`. Each item requires `id`, `activity_ids`, integer `quantity`, `unit_low`, `unit_high` (exact decimal NGN strings), `evidence_source`, `benchmark_source`, `assumptions`, and `category`. Categories: advertising, venue, transport, printing, staffing, public_resource_use, other. Overlapping activity IDs are rejected; operators must verify semantic nonoverlap. Estimates do not establish expenditure, who paid, or illegality. No real campaign dataset supplied.

```bash
python campaign_estimates.py REVIEWED.json PRIVATE-campaign.json
python evidence_graph.py --campaign PRIVATE-campaign.json --output PRIVATE-graph.json
```

## Historical graph

57 nodes, 139 documentary links, 166 pending checks (125 electoral, 40 special-fund, 1 funding reconciliation). Graph replay uses V14 certificates, V17 workflow and financial input checks. Shared election scope and candidate institutional matches are explicitly different from traced transfers. No newly authenticated financial transactions or primary polling-unit documents. The V18 ordinary-explanation parser now rejects negative counts, decimals, arbitrary text and malformed grouping; explicit alternate grouping is only a conditional hypothesis. Small differences are marked magnitude-only. Existing 25 unresolved fields remain open. No input is silently corrected.

## Limitations and safety

- No full historical image archive, bank settlement/recipient ledger, company ownership validation, external legal/scientific/security validation, or production deployment.
- No external AI model called here; existing research council/provider path retained, archive workspace explicitly supplied. Search returns metadata; authorised reviewers can open raw responses. No access to internal unreturned model reasoning. Old discarded outputs cannot be retroactively recovered. Archive is local permission-restricted and hash chained, not encrypted or externally anchored by this release. Protect secrets and private source information and establish retention policy.
- New import/acquisition and estimate tests use synthetic fixtures and mocked transport, not real-world detection estimates. No autonomous internet-wide investigation, automated proof of illegality, or global novelty claim. Procurement checks are research leads and cannot automatically publish allegations.
- Legacy suite launched before new tests were created; see test logs for completed status. Earlier release test files and manifests are historical records, not current attestations.
