# Where CivicLens stands (updated 17 Dec 2026, 22:20 UTC)

Read this first when picking the work back up.

## Code
- Version V30 on `main`: the autonomous investigator (investigate.py, runner crawls every cycle, intelligence homepage at `/`, capture at `/capture`, `civiclens-acceptance`).
- Before that, V29 on `main` (github.com/marvelprince-bit/civiclens). 620 tests pass, self-check 0 missing.
- V29 added: party-agent channel open to every party; collation sheets EC8B to EC8E checked against unit forms, INEC totals and lower sheets (`ag_sheets.py`); EC8A reference set for the accuracy gate (`refset.py`); fix so a passed accuracy test is actually read.
- Deploy: `deploy/install.sh` handles Oracle Cloud's firewall; `deploy/oci-free-server.sh` retries for a free Oracle Arm server.

## Servers
| Server | State | Use |
|---|---|---|
| Azure `civiclens-test` (Austria East, 2 vCPU / 4 GB, resource group `civiclens-test`, student credit about $31.50 a month) | Running, installed, live at https://68-210-185-103.sslip.io | Test only. Its witness key was shown in a chat, so no real witness data and no fingerprint publication here. Delete it once Oracle is up. |
| Oracle Always Free (tenancy `marvelikeme`, home region Johannesburg) | Network built, ports 80/443 open, SSH key in Cloud Shell `~/.ssh/civiclens`. No server yet: "out of capacity". | Final server. In Cloud Shell run `bash oci-free-server.sh` until it prints DONE, then install there and write the witness key on paper only. |

Azure student subscription allows only: Chile Central, Denmark East, Austria East, Germany West Central, North Central US (B2als_v2 unavailable in Germany West Central).

## Next steps, in order
0. Bring the Azure server to V30: run the install line again (safe; keeps keys and evidence). It adds the investigator service.
1. On the Azure test server: `sudo civiclens-status` (capture, autoread, agents should be active).
2. Add AI provider keys in `/etc/civiclens/civiclens.env` (never in chat or a file in the repo), then `sudo systemctl restart civiclens-capture civiclens-autoread civiclens-agents`.
3. Accuracy test on real EC8A forms: `refset.py select`, two people transcribe, `refset.py reconcile`, `refset.py benchmark ... --workspace /var/lib/civiclens` (HANDOVER section 4).
4. When Oracle prints DONE: install there, publish the signing-key fingerprint, delete the Azure test server.
5. Load-test the Oracle server before January; upgrade to pay-as-you-go for election week if 4 cores are not enough.

## Still open (offered, not started)
- Launch kit (explainer, press email, outreach emails by group, witness video script, contact tracker).
- e-EC8A ingestion once INEC publishes the format.
- International Office email (drafted earlier; check the "modest time" line before sending).


## 2026-12-17 (evening)
- Azure test server: crawler fixed (3ca7b1f). Cause: sitemap step for all 19 hosts ran before any page, a shared 3 s delay, and slow servers trickling data. Now: per-host delay, 90 s whole-transfer cap, sitemaps only for official hosts once a day, 8-minute pass limit that resumes next cycle. Result: 62 documents archived in the first 5 minutes (was 0).
- Runner lock fix deployed (e12928c).
- V31 plan written (V31_PLAN.md): early warning on announced claims (Enugu Air case), paid API connector slots (owner approves each service and cap before any spend).
- Still needed from the owner: two AI provider keys in /etc/civiclens/civiclens.env (typed on the server, never in chat). Without them the investigator only reads figures by fixed rules.
- Oracle retry script still looping in Cloud Shell.

## Free AI providers (configured 2026-12-17)
Settings ship with three free-plan providers. Each is skipped until its key is in /etc/civiclens/civiclens.env (typed on the server, never in chat):
- GEMINI_API_KEY: Google AI Studio (aistudio.google.com), model gemini-flash-latest. Investigation extractor and reader 1.
- MISTRAL_API_KEY: Mistral console (console.mistral.ai), free plan, model mistral-medium-latest. Investigation checker and reader 2. Phone check at sign-up.
- GROQ_API_KEY: Groq console (console.groq.com), model qwen/qwen3.6-27b. Arbiter and independent confirmer.
Free plans may use what is sent to improve the provider's models. Only public documents and INEC's published forms are sent; witness photos are never sent (send_capture_photos_to_ai stays false). In the Mistral console, turn off data sharing under Privacy.
Rate limits: a 429 now postpones the document or case to the next pass (it is never downgraded). docs_per_pass is 10.
After adding keys: sudo systemctl restart civiclens-runner civiclens-agents civiclens-autoread.

## 2026-12-22 case-noise fix
The live test server had 433 open cases, mostly national totals compared with state or smaller figures. `investigate.comparable()` now refuses to open a case unless the two sentences are about the same place (state, national, or neither stated), the same years, and, when no place is stated, figures within 3x and not read by the fixed rules alone. Cases already open that fail the rule are withdrawn with a written reason (`withdraw_noise`); nothing is deleted and published cases are never touched. 644 tests OK.
