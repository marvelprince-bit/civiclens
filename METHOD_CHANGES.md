# Method changes

Each change to how CivicLens finds or publishes anything: what changed, why, the problem it solves, and the date it took effect. The exact source of every
detector at any moment is fingerprinted in public/agents/method_manifest.json, and every manifest fingerprint is in the public history. Earlier versions stay
in the git history; nothing is overwritten.

| Version | Date | What changed | Why | Problem solved |
|---|---|---|---|---|
| V25 | 2026-12-15 | AI reading of witness photos with an accuracy gate | Election-day reading without people | Findings no longer wait for volunteers; nothing published before accuracy is measured |
| V26 | 2026-12-15 | Eleven agents (cross-checks, collation bounds, challenges, claims, news, coverage, cases, bulletin, broadcast, reuse, integrity) | Replace manual work done on other projects | Publishing paths unified under one wording guard and halt switch |
| V26 | 2026-12-15 | Near-copy quarantine also requires the same figures | Different sheets with the same printed layout looked identical to the coarse fingerprint | Prevents withholding findings from genuinely different forms |
| V27 | 2026-12-15 | Figures against words; unit code check; party-list guard | Adopted from MundX and extended | An incomplete party list could otherwise make every form look short |
| V28 | 2026-12-15 | Risk-limiting audit (SHANGRLA, betting test); full tabulation of INEC's uploaded forms with parallel reading; replaced-upload comparison; posted-against-uploaded comparison; document forensics as private leads; patterns; gap register with A to E grades; this manifest; public record and independent verifier | Benchmarks: SHANGRLA, Enhanced Audit, Testigo Digital, GroundWatch, ElectionGuard | Statistical guarantee for the reported order; independent count of every form; reproducibility of every number by anyone |
| V28.1 | 2026-12-15 | Accuracy gate also requires 90% coverage and 100 decided cells; sample rate published only with 80% response and always with worst-case bounds; audit starts only on complete, settled figures (98% of listed units, 1,000 units, 6 hours without change); audit seed from a committed future drand round or a public dice ceremony; verifier can pin the signing key (--key) and check drand online (--online); models that took part in a reading never confirm it; gap register made linear | External review | A gate passable by abstaining; a sample rate biased by missing photos; an audit of a partial list; an operator able to grind the seed; a record trusted only because it is self-consistent; slow gaps at national scale |
