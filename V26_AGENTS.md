# V26: AI agents do the work people did on other election projects

People are needed only where the law needs a person:
- taking the photo at the polling unit;
- a witness's statement on oath;
- the certificate for electronic evidence (Evidence Act s.84);
- applying to INEC for certified true copies;
- filing in court.

Everything else is done by agents running as a service on the server (`civiclens-agents`, every 30 seconds).

| Agent | Who did this before | What the agent does | Better than before because |
|---|---|---|---|
| integrity | auditors | Every round, checks the signed public history and every checkpoint; if anything fails, all publishing stops until it is fixed | A human audit is occasional; this runs every 30 seconds and stops itself |
| reuse | volunteers spotting recycled photos | Finds the same file, or a near copy with the same figures, sent for two units; keeps it out of every finding and withdraws, in public, anything already published from it | Banded visual index: fast at tens of thousands of photos; never keeps out two sheets whose figures differ |
| crosscheck | transcribers comparing copies (Venezuela's actas effort) | Two witnesses' photos of one unit, cell by cell; a witness photo against INEC's own form for the unit | Digit ranges: publishes a difference only when no value of an unclear digit could remove it |
| collation | collation-centre monitors | Proves a collated ward, LGA, state or national total cannot be reconciled: below what photographed forms already add up to, or above what the area could hold | Works with partial coverage: a few photographed units are enough for a proof |
| challenges | reviewers fixing misreadings | Anyone challenges a reading at `/check`; two further AI models re-read that cell blind; correction, confirmation or "unreadable" is published, and findings that no longer hold are withdrawn | Every correction is public and write-once; the readers never see the earlier value |
| claims | fact-checkers (TrueMedia, Bellingcat-style checks) | Anyone sends a circulating result-sheet image at `/check`; compared with witness photos (exact and visual) and INEC's form; the verdict is published, the image and link are not | Catches a real photo of one unit passed off as another unit's |
| news | newsroom monitors | Reads kept news pages with two AI models; keeps a figure only if both agree and it is printed on the page; publishes where 2+ outlets print the same figure that differs from INEC's | No invented figures: both models must agree, and the number must appear on the page |
| coverage | PVT statisticians and dispatchers | Random sample stratified by state with a published seed; "photos needed here" list; rate of failed checks in the sample with a 95% range | Reproducible by anyone; describes all units, not only those someone chose |
| cases | tribunal clerks and legal desks | A tribunal pack for every unit behind a finding, and the daily list of certified copies to request with the letter draft | A person only reads, swears, signs and files |
| bulletin | editors | A daily summary: the AI draft is used only if every number in it is in the records, otherwise a fixed template | Cannot invent a figure |
| broadcast | Serenata's Rosie bot | Posts each new finding to X from a fixed template (off until switched on) | Same banned-word check as the site; never posts old items in a flood |

## Rules built into every agent
- **One way to publish.** Each line passes the banned-word check (winner, winning, declared, leading, ahead, fraud, rigged and similar), is published once only, and nothing goes out while the halt switch is on.
- **Wording.** Every published line is arithmetic or a comparison and ends by saying it is not a statement about cause.
- **AI accuracy gate.** Findings that rely on AI readings wait for it to pass: until then they are recorded as held, not published.
- **Records.** Inputs and decisions are kept write-once, so any finding can be traced and re-run.
- **Data limits.** Only public records and photos witnesses chose to send. No voter-level data, no logins, no guessed links. Links are fetched only from hosts the operator lists, with robots.txt honoured.

## Public addresses (on the operator's server)
- `/records`: every published line, newest first.
- `/public/changelog.jsonl`: the signed history.
- `/check`: challenge a reading, or send a circulating image to be checked.
- `/public/agents/`:
  - `status.json`
  - `collation_bounds.json`
  - `reported_figures.csv`
  - `coverage_<election>.json`
  - `needed_<election>.csv`
  - `bulletin/<date>.md`
  - `broadcast_preview.json`

## Operator commands
    civiclens-status                                   one screen, including the agents
    sudo -u civiclens /opt/civiclens/venv/bin/python /opt/civiclens/src/agents.py status /var/lib/civiclens
    ... agents.py halt /var/lib/civiclens --reason "..."     stop all automatic publishing
    ... agents.py resume /var/lib/civiclens                  restart it (refuses if the integrity check still fails)
Private folder for lawyers and witnesses: `/var/lib/civiclens/cases/`. `INDEX.csv` lists every pack and what a person must do.

## Configuration (sources.json, "agents"; every key optional)
    "agents": {
      "disabled": [],                                         e.g. ["broadcast"]
      "reuse": {"max_distance_bits": 12},
      "claims": {"send_to_ai": true, "fetch_hosts": ["pbs.twimg.com"]},
      "news": {"readers": [provider, provider], "elections": {"presidential": "pres2027", "governorship": "gov2027"}, "min_outlets": 2},
      "coverage": {"sample_size": 1500, "min_sample_reads": 30},
      "bulletin": {"writer": provider},
      "broadcast": {"enabled": false, "start_at": "2027-01-16T00:00:00Z", "public_url": "https://...", "max_per_hour": 20}
    }
    "ai_reader": {"rereaders": [provider, provider]}        two models different from the readers, for challenges
X keys for broadcast, in /etc/civiclens/civiclens.env only:
- `X_API_KEY`
- `X_API_SECRET`
- `X_ACCESS_TOKEN`
- `X_ACCESS_SECRET`

## Tested and not proven
**Tested against a stand-in AI server and a stand-in X endpoint** (test_agents.py, 18 tests). Each of these is checked:
- banned words are refused;
- nothing is published twice;
- the halt switch holds everything back;
- an edited history halts publishing, and resume refuses while the check still fails;
- a reused file for two units is kept out, and the earlier finding is withdrawn in public;
- a near copy is kept out only when its figures also agree;
- witness photos that differ are published only after the gate, and only when proven;
- a witness photo is compared against INEC's form;
- collation totals below the lower bound or above the upper bound are published, with the exact bounds;
- a challenge corrects a reading, withdraws a finding that no longer holds, refuses a second re-read, and turns a cell unreadable when the re-readers disagree;
- re-readers must be other models;
- a photo of one unit sent as another unit's is caught;
- links are fetched only from listed hosts;
- news figures need two agreeing models and the number printed on the page, and two outlets before publishing;
- the sample is reproducible and stratified, with a correct Wilson range;
- a bulletin draft with an invented number falls back to the template;
- broadcast previews while off; when on, posts carry a valid OAuth 1.0a signature, old lines are skipped, and length stays within limits;
- one end-to-end run checks the HTTP endpoints, tribunal packs built only after the receipt is sealed, the public pages, and that no banned word appears anywhere in the history.

**Not proven:**
- real AI models on real forms and pages (the accuracy gate measures the form readers only);
- the visual near-copy threshold on real phone photos;
- X posting against the live X API;
- whether a Nigerian tribunal accepts the packs (no lawyer has reviewed them).
