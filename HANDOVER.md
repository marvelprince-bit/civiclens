# CivicLens handover guide for the operating team in Nigeria

This guide is for the people who run CivicLens. CivicLens is free, open-source, public-interest software. Its creator built it unpaid and has handed it over: from this point the team owns the server, the keys, the accounts and the decisions. Every command below is run on your own server.

Election dates: **Presidential, Senate and House on Saturday 16 January 2027. Governorship and State House of Assembly on Saturday 6 February 2027.**

## 1. What runs by itself, and what needs a person

**Runs by itself, every 30 seconds:**
- reading every witness photo and every form INEC uploads;
- arithmetic checks, and comparisons between photos and INEC's documents;
- collation checks for every ward, LGA, state and the country;
- the risk-limiting audit and the random sample;
- checks of circulating images, and re-reads when someone challenges a reading;
- document forensics (kept private);
- tribunal packs and the daily bulletin;
- the signed public history.

Nothing is published until the AI accuracy test has passed. Every AI finding is then confirmed by models that took no part in the reading.

**People and operations:**
1. A witness at the polling unit takes the photo and sends it.
2. A reviewer checks named allegations, evidence and responses before publication.
3. Use fresh witness keys on a clean production host. Never import the test key.
4. Before starting services, provision storage for originals at `/var/lib/civiclens/archive/objects`. Never mount over existing records. For migration, stop writers, copy and verify all files before switching. Keep backups separate.
5. Check archive capacity with `sudo civiclens-status`. When the reserve is reached, outstanding current links remain queued. Once capacity returns, the next pass retries them. A changed or removed remote original may already be lost.

## 2. The server (one evening)

1. **Create a server (free: Oracle Cloud Always Free).**
   - Sign up at cloud.oracle.com/free with home region **South Africa Central (Johannesburg)**. The region cannot be changed later. The card is only checked, not charged.
   - Compute, Instances, Create: image Ubuntu 24.04; shape Ampere VM.Standard.A1.Flex with 4 OCPUs and 24 GB (the whole free allowance; never go above it); let Oracle generate the SSH keys and save both files.
   - If it says "out of capacity" (common on the free tier), open Cloud Shell and run `curl -fsSLO https://raw.githubusercontent.com/marvelprince-bit/civiclens/main/deploy/oci-free-server.sh && bash oci-free-server.sh`. It builds the network, opens ports 80 and 443, makes an SSH key in Cloud Shell, and retries every 3 minutes until Oracle has room. Run it again if Cloud Shell times out.
   - Networking, the instance's subnet, Default Security List: add ingress rules for TCP 80 and 443 from 0.0.0.0/0 (22 is already open). The install opens them on the server itself.
   - For election week, run the load test in section 7 on this server first. If 4 cores are not enough, upgrade the account to pay-as-you-go and give the server 8 cores for that fortnight.
2. **Optional:** point a domain at the server's IP address (an A record).
3. **Install.** Open Cloud Shell in the Oracle console, connect with `ssh -i KEYFILE ubuntu@SERVER_IP`, and paste:

       curl -fsSL https://raw.githubusercontent.com/marvelprince-bit/civiclens/main/deploy/install.sh | sudo bash -s -- your-domain.ng

   Leave out the domain to get an automatic `<ip>.sslip.io` address. The script installs everything, creates the keys, runs the tests, starts the services behind HTTPS and prints the live address.
4. **Save the witness private key.** The install prints it **once**. Store it offline, on paper or an encrypted USB drive, in two places. It is not kept on the server. Without it, witness details can never be opened. With it, anyone can open them, so treat it like a vault key.
5. **Check:** `sudo civiclens-status` should show capture, AI reader and agents as active.
6. **Publish the signing key's fingerprint.** Get it with `python verify_record.py` on a first exported record (it prints "signing key fingerprint ..."). Publish it in at least three places you control that the server does not: a commit in the GitHub repository, a post on the team's social media, and the first page of every tribunal pack. Anyone checking a record runs it with `--key FINGERPRINT`. A signature alone cannot tell them whose key it is.

## 2b. The investigator service (V30)

`civiclens-runner` runs every 10 minutes: crawl public sources, investigate, rebuild the site, sign the history. Sources are in `/var/lib/civiclens/sources.json` under `crawl` (official sites in `allowed_hosts`, news and observers in `context_hosts`). Add a source by adding its host and a seed address, then `sudo systemctl restart civiclens-runner`. The crawler never logs in and follows robots.txt.

Without AI keys it still runs with fixed rules (voter and vote figures). With at least two different AI models configured it reads every kind of figure (budgets, contracts, devices, staff) and can publish verified differences; with one model it keeps differences as leads.

The 72-hour test: start with an empty store, let it run three days with no submissions, then `sudo civiclens-acceptance`. All six checks should pass; check 4 (verified findings published) can honestly fail if no two public documents disagreed in that time.

## 3. Keys (never in a file in the repository, never in chat)

Open `/etc/civiclens/civiclens.env` as root (`sudo nano /etc/civiclens/civiclens.env`). The install has already put the receipt and signing keys there. Add the AI providers' keys:

    OPENAI_API_KEY=...
    ANTHROPIC_API_KEY=...
    GEMINI_API_KEY=...
    (two more providers or models, for confirmation)

Use five different AI models:
- two readers;
- one tie-breaker;
- at least two re-readers, used for challenges and for confirming findings.

The accounts and their bills belong to the team. To post findings automatically to X, also add `X_API_KEY`, `X_API_SECRET`, `X_ACCESS_TOKEN` and `X_ACCESS_SECRET`. This is optional and off by default. After any change, run `sudo systemctl restart civiclens-capture civiclens-autoread civiclens-agents`.

## 4. Settings (`/var/lib/civiclens/sources.json`)

    "ai_reader": {
      "readers":   [ {"name": "openai", "kind": "openai", "model": "...", "url": "https://api.openai.com/v1/chat/completions", "key_env": "OPENAI_API_KEY", "accept_images": true},
                     {"name": "anthropic", "kind": "anthropic", "model": "...", "url": "https://api.anthropic.com/v1/messages", "key_env": "ANTHROPIC_API_KEY", "accept_images": true} ],
      "arbiter":   {"name": "gemini", "kind": "openai", "model": "...", "url": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions", "key_env": "GEMINI_API_KEY", "accept_images": true},
      "rereaders": [ {...a fourth model...}, {...a fifth model...} ],
      "parties":   ["the party codes exactly as printed on the 2027 EC8A forms"],
      "send_capture_photos_to_ai": true,
      "workers": 32
    },
    "results": {"form_hosts": ["the hosts INEC's result portal serves form images from"]},
    "agents": {"tabulate": {"workers": 64}, "broadcast": {"enabled": false}, "audit": {"risk_limit": 0.05}}

Rules for these settings:
- `key_env` holds the **name** of the environment variable, never the key itself.
- The party list must match the 2027 forms. INEC has 21 registered parties, and the default list has 20. A party missing from the list never causes a false finding, but its votes go unchecked.
- `send_capture_photos_to_ai: true` makes the capture page tell witnesses that form photos are read by AI services.

## 5. Before 16 January

Where this guide writes `python X.py`, run it on the server as `sudo -u civiclens /opt/civiclens/venv/bin/python /opt/civiclens/src/X.py`.

1. **AI accuracy test on real EC8A forms.** This is required: nothing publishes until it passes.
   1. Archive one past election's forms from INEC's portal (section 6 commands, for example a 2025 or 2026 off-cycle election), or collect a folder of EC8A images.
   2. Pick 300 at random:

          python refset.py select /var/lib/civiclens refset --election NAME --size 300

      or `python refset.py select-folder FOLDER refset`.
   3. Two people, working separately, fill in `refset/transcriber_A.csv` and `transcriber_B.csv` following `refset/INSTRUCTIONS.md`. That is about 12 hours each.
   4. Run `python refset.py reconcile refset`. If it lists disputed cells, a third person fills in `transcriber_C.csv` (only those cells), and you run reconcile again.
   5. Run:

          python refset.py benchmark refset --config /var/lib/civiclens/sources.json --workspace /var/lib/civiclens

      It passes at 99.5% correct or better, with at least 90% of cells read. The result is recorded whether it passes or fails. If it fails, change models and run it again. Do not lower the threshold.

   The older one-page test on Evidence 001 (`ai_reader.py - benchmark-file ...`) is a quick smoke test only. It uses a state collation sheet, not the forms read on election day.
2. **Load INEC's polling unit list:** `python pulist.py load /var/lib/civiclens FILE.csv --label "INEC list, <date>" --election pres2027`. Load it for each election key: pres2027, sen2027, rep2027, gov2027, sha2027.
3. **Optional:** load the names of senatorial districts and constituencies with `python contests.py load /var/lib/civiclens FILE.csv`.
4. **Invite party agents, on equal terms.** Send the same message to every registered party: their accredited polling and collation agents may send photos of their signed copies, choosing "An accredited polling or collation agent" and their party. Party names are never attached to a published finding; only counts per party are published (`/public/agents/agents_by_party.json`). Agents who consent can be witnesses in a tribunal, and their signed copies carry weight there.
5. **Collation centres.** INEC will not publish the ward, LGA or state collation sheets (EC8B, EC8C, EC8D) on its portal in 2027. Ask agents, observers and journalists in collation centres to photograph each sheet once it is signed, choosing the form type and the area code (13/02/03 for a ward, 13/02 for an LGA, 13 for a state). CivicLens checks each sheet against the polling-unit forms below it, INEC's published totals, and the sheets one level down.
6. **Recruit witnesses.** Give them the capture link (the live address). They photograph the posted EC8A at their unit after counting. The random sample at `/public/agents/needed_pres2027.csv` lists the units that most need a photo.
7. **Rehearse once:**
   - send a test photo;
   - challenge a reading at `/check`;
   - run `sudo civiclens-status`;
   - export the record (section 7) and run the verifier on it.

**The risk-limiting audit** starts by itself only when INEC's unit figures are complete: at least 98% of listed units, at least 1,000 units, and nothing new for 6 hours. It first publishes a commitment to a future round of the drand public randomness beacon, then draws units once that round exists. The server needs normal internet access to drand (api.drand.sh). If drand is unreachable, set `"randomness": "dice"`: hold a public dice ceremony (20 ten-sided dice, filmed), held after the commitment line appears, and enter the digits as `"dice"` in the audit settings.

## 6. Election week

**On election day and while results come in:**
- Witness photos arrive and are read automatically.
- INEC's portal is read automatically by the `civiclens-inec` service. Watch the INEC lines in `sudo civiclens-status`: wards waiting should fall, failing should stay near 0.
  - If it says the portal refused access, save ward lists by hand (README, "Result forms listed by INEC's results portal").
  - Form images are large (about 4 MB each in the Osun rehearsal). All 176,846 units would be roughly 0.7 TB for EACH nationwide election, and three are held on 16 January. When the disk runs low the collector keeps recording links but stops keeping images.
- When INEC announces collated totals, enter them: `python results.py import-totals /var/lib/civiclens totals.csv --election pres2027`.

**Watch:**
- `sudo civiclens-status`;
- `/records` for every published line;
- `/public/agents/status.json` for each agent's last action.

**If something looks wrong:**
- **Stop all automatic publishing:** `sudo -u civiclens /opt/civiclens/venv/bin/python /opt/civiclens/src/agents.py halt /var/lib/civiclens --reason "why"`.
- **Resume:** run the same command with `resume`. It refuses to resume if the integrity check fails.
- **The system halts itself** if the public history is ever changed.

**Updates:** `sudo civiclens-update` pulls the latest code, runs the tests, and rolls back by itself if anything fails.

**Backups:** these run daily. Copy `/var/backups/civiclens` off the server every day of election week.

## 7. Evidence for tribunals

- **Packs:** `/var/lib/civiclens/cases/INDEX.csv` lists every pack, the findings it supports, any forensic leads, and what a person must do. Each pack folder has the index mapped to the Electoral Act's First Schedule para 4(5), a witness statement draft, the documents relied on, and the certified copies needed.
- **Certified copies:** each day's list of certified true copies to request, with a request letter draft, is in `cases/<election>/`.
- **Witness details:** open a witness's details only with their consent and for a stated reason: `python witness.py open /var/lib/civiclens ID --reason "..."`, using the offline private key. Every opening is logged.
- **Certified-copy figures for the audit:** enter them in `/var/lib/civiclens/public/agents/rla/ctc_pres2027.csv` (columns code, party, low, high, used). They take priority over photos.
- **The public record for court and the public:** `python record.py export /var/lib/civiclens record.zip`. Anyone can check it with `python verifier/verify_record.py record.zip`.

## 8. Rules that never change

- Public records and the photos witnesses chose to send, nothing else:
  - no voter-level data;
  - no BVAS;
  - no logins;
  - no guessed links.
- No accusations: findings are arithmetic and comparisons, never a statement about cause. The words winner, declared, leading, ahead, fraud and rigged are refused automatically.
- Marked ballots are never released. Anything showing a child being harmed is never released and is reported.
- Witness details are never published.

## 9. When something breaks

| Symptom | What to do |
|---|---|
| `civiclens-status` shows a service not active | `sudo journalctl -u civiclens-agents -n 100` (or `-capture`, `-autoread`), then `sudo civiclens-update` |
| Nothing is being published | Check the accuracy gate in `status.json`; check whether publishing is halted; check `agent_held` reasons with `agents.py status` |
| AI errors | Check the keys in `civiclens.env` and the provider's billing and rate limits; lower `workers` |
| Disk filling | `df -h`; move old backups off the server; resize the disk |
| A wrong published line | Anyone can challenge it at `/check`; corrections and withdrawals are published automatically. Never edit the history: it is signed and the system would halt |

The full technical detail is in V25_AI_RUN.md, V26_AGENTS.md, V27_FORM_DETAILS_CONTESTS.md, BENCHMARKS.md and METHOD_CHANGES.md in the repository.
