# V31 plan: early warning on announced claims (the Enugu Air case)

## What the owner asked for

An announcement made to win political points should be caught before it collapses, not after. The Enugu Air case was a public launch that was later suspended. CivicLens should have seen the gap in advance and flagged it.

## What CivicLens checks

When a public body or official announces something that needs a licence, approval, registration or budget line, the law requires a public paper trail. CivicLens looks for that trail.

| Announcement type | Paper trail CivicLens looks for | Public source |
|---|---|---|
| Airline launch, flights starting | Air Operator Certificate (AOC) / Air Transport Licence | NCAA, Federal Ministry of Aviation notices |
| Project commissioned, contract awarded | Procurement notice, award, budget line | BPP, NOCOPO, state budget, appropriation law |
| Money spent or released | Appropriation line, release, audit report | Budget Office, OAuGF, state Auditor-General |
| Company or partner named | Company registration | CAC public search |
| Election-related claim (e.g. "PVCs distributed", "results uploaded") | INEC public notice, IReV upload count | INEC, IReV aggregate |

## How it works (claim → check → open question)

1. **Detect.** The investigator scans collected news and official pages for announcement sentences, such as "will commence flights", "has been approved", "commissioned" or "awarded". The sentence must appear word for word in an archived page, the same rule as figures.
2. **Classify.** The announcement is sorted into one of the types above, which decides which paper trail to look for.
3. **Search.** The crawler is steered (through investigation_questions.json) to the listed regulator's public pages. CivicLens does not log in, guess addresses or use non-public systems.
4. **Outcome.** One of three:
   - *Document found*: linked, archived and hashed. Case closed as "supported by public record".
   - *Not found yet*: an open question is published, for example: "Announcement on <date> (archived, hash). No matching public authorization document found on <regulator> public pages as of <date>. Not a statement about cause." It is re-checked every cycle.
   - *Later event*: when a newer document arrives (suspension, approval, contradiction), the case is updated. Every earlier version stays in the record.
5. **Wording.** Same guard as every other publication: no accusation, no intent, no "fake", "fraud" or "lie". The fact published is that the document is absent from public records, with the date checked.

## New sources (public pages only, robots.txt honoured)

NCAA (ncaa.gov.ng), Federal Ministry of Aviation, CAC public search pages, state government and state budget sites. Each one is added to allowed_hosts only after its robots.txt has been checked from the server.

## Paid APIs (owner approved the use of paid APIs, case by case)

- Each paid source gets a connector slot, keyed by an environment variable name in /etc/civiclens/civiclens.env. With no key, the connector is skipped.
- Candidates: X (Twitter) API for official accounts' announcements; a news API for wider coverage than the crawler.
- No paid key is added and no money is spent until the owner approves the specific service and monthly cap.
- Each connector has a monthly request cap in settings. It stops at the cap and records that it stopped.

## Acceptance test

Replay the Enugu Air timeline from archived public news. CivicLens must open a "no public authorization found" question before the suspension report date, and update the case when the suspension appears.
