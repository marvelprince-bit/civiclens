# V23: tribunal packs and witnesses who stand behind their photos

V23 is V22 plus `tribunal.py` and `witness.py`, a witness opt-in on the capture page, and tests (`test_tribunal.py`).

## Why (the published rules these follow; no lawyer reviewed them)
- An election petition must be filed with a list of witnesses, their written statements on oath, and copies or a list of every document relied on (Electoral Act, First Schedule, paragraph 4(5)); a petition that does not comply can be struck out.
- Result sheets are public documents. The only copy a Nigerian court accepts in place of the original is a certified true copy. A witness's photo does not replace it: it shows what was posted at the unit and when, and which certified copies to request.
- Electronic records need a certificate or a person to establish how they were produced (Evidence Act 2011, s.84; Kubor v Dickson, Sylva v Dickson). Photos need the person who took them.
- Records made once a case is expected can be challenged as made in anticipation of it (a heading in Obi v INEC, 2023). CivicLens records enter a signed, timestamped public history as routine, so their age can be shown.

## Witness opt-in (capture page, section 5)
A witness who took the photos and is willing to make a sworn statement ticks a box and gives name, phone, optional email and role.
- The capture server seals the details at once to a public key (X25519, HKDF-SHA256, AES-256-GCM, bound to the submission). The private key is never on the server, so a stolen server database reveals no witness.
- Stored apart from the photos, in write-once rows. Never in the public history, the receipt, the court pack or the tribunal pack.
- The witness can withdraw at any time from "Captures on this phone" (Check status, then Withdraw as witness). `open` refuses a withdrawn witness.
- Every opening is logged privately with its reason. Ask the witness before giving their details to anyone.

Setup: `py witness.py keygen`, put the public key on the capture server (`setx CIVICLENS_WITNESS_PUBLIC_KEY "..."`), keep the private key only on the reviewer's computer (`CIVICLENS_WITNESS_PRIVATE_KEY`). Without the public key the page does not offer the option.

## Tribunal packs
- `py tribunal.py ctc-list DIR pres2027 ctc.csv [--state 13]`: every EC8A, EC8B, EC8C, EC8D and EC8E to request as certified true copies for the units we hold, priority 1 where a witness photo differs from INEC's portal copy, 2 where the portal has no copy, 3 otherwise, with counts of units, captures and opted-in witnesses (no names), and a request letter draft.
- `py tribunal.py pack DIR ID OUT [--include-files]`: one capture, laid out against paragraph 4(5):
  `00_INDEX.txt`, `witness.txt` (opted in, withdrawn, or not), `witness_statement_DRAFT.txt` (facts and fingerprints filled from the records, blanks for the witness, Oaths Act closing; contains no witness details),
  `documents_to_rely_on.txt`, `certified_copies_needed.csv` (the unit's EC8A up to EC8E), `timing.txt` (when each record about this capture and unit first entered the signed public history, and the checkpoint covering it), and `evidence/` (the court pack with the signed receipt and the offline checker).
- `py tribunal.py bundle DIR pres2027 OUT [--state 13]`: a pack for every capture, an index, and the certified-copy list.

## Tested
- 3 new tests: sealed witness never readable in any stored file, wrong key fails, withdrawal blocks opening, access log, write-once rows, validation, server without a key refuses witness data; certified-copy list per level with priorities and no names; pack contents, witness statement with fingerprints and Nigerian time, timing covered by a checkpoint, offline check passes; bundle.
- Real browser: a capture with the witness box ticked, details opened afterwards with the private key, status shows "registered as a witness" with a working withdraw button.

## Not proven
- The statement template, request letter and pack layout follow the published rules quoted above, not a lawyer's review. Form series (EC8A to EC8E) are those of the 2023 presidential election; confirm per election.
- A pack shows when records existed and that they are unchanged. Whether a tribunal admits a photo depends on the witness, the certified copies and the tribunal.
