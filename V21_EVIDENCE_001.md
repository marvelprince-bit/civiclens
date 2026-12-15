# V21: Evidence 001, two-reader transcription, add-up checks, vault to public history

V21 is V20 plus four modules. Nothing in V20 was removed; `evidence_workflow.py` changed in one place only (its `verify` now counts reference documents).

| Module | What it does |
|---|---|
| `addup.py` | Checks that a form's rows add up to its own TOTAL row, and that parts add up to the declared figure above. Unreadable never counts as zero. |
| `transcribe.py` | Reference documents in the vault (a certified copy, a report), and two-reader transcription: blind readings, cell-by-cell comparison, adjudication by a third account, challenges, add-up checks on the result. |
| `vaultlink.py` | Writes the vault's state (event count, chain head, content root: hashes only) into the public history and signs a checkpoint; builds court packs from vault records with an offline verifier. |
| `evidence001.py` | One command per step for Evidence 001 (the INEC certified copies obtained by CCIJ). |

`research/evidence_001/` holds the provenance record for EV-001 and the two reading tasks: EC8D(A) (37 states and the TOTAL row, APC, LP, NNPP, PDP) and Akwa Ibom EC8D (31 LGAs and the TOTAL row, same parties).

## Working from what is readable

There is no sharper scan, so the readable part of this copy is the basis. Readers mark only the digits they cannot read: `31?,468`, not `?`. The add-up checks then work with ranges:
a column is "does not add up" only when no value of the unreadable digits could make it add up (the smallest possible gap is reported), "adds up" only when every figure was read,
and "undetermined" otherwise. Where two readers agree digit by digit, the shared digits are kept and any digit either one marked ? stays ?; only a digit they read differently goes to the adjudicator.

For the national APC question: the state rows read so far add up to 8,805,655 against a declared 8,794,726. That stays provable as long as the unreadable digits in the 37 APC cells could not, together,
be worth 10,929 or more. Units, tens and hundreds digits never threaten it; a whole cell marked ? removes that state's votes from the lower bound and usually does. So the instruction that matters most to readers is: one ? per unclear digit.

## Windows, one command at a time

Open PowerShell in the toolchain folder.

1. Make a vault key (once): `py -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
2. Save it: `setx CIVICLENS_PILOT_KEY "PASTE_THE_KEY"` then close PowerShell and open a new one. Also keep a copy of the key somewhere safe offline. Losing it means losing the vault.
3. Create the vault and accounts: `py evidence001.py setup $HOME\civiclens_private`
4. Load the PDF: `py evidence001.py load $HOME\civiclens_private "$HOME\Downloads\CCIJ_INEC_HQTRS_Election_Results_Response_Mar182024.pdf"`
   It refuses any file whose SHA-256 is not `b83c6c46...8537`.
5. Send each reader their own sheet from `$HOME\civiclens_private\sheets` (reader-a gets the `_reader-a.csv` files, reader-b the `_reader-b.csv` files), the PDF, and the INSTRUCTIONS file. Readers must not see each other's sheets.
6. When a sheet comes back: `py evidence001.py read $HOME\civiclens_private EC8DA-2023-PRES reader-a C:\path\to\returned.csv` (then reader-b, then the Akwa Ibom task the same way).
7. Compare: `py evidence001.py compare $HOME\civiclens_private EC8DA-2023-PRES`
   If cells disagree it writes `decide_EC8DA-2023-PRES.json`. The adjudicator (a third person, not a reader) fills in each figure from the form, writes how it was settled in "note", then:
   `py evidence001.py decide $HOME\civiclens_private EC8DA-2023-PRES $HOME\civiclens_private\decide_EC8DA-2023-PRES.json`
8. Results: `py evidence001.py findings $HOME\civiclens_private`
9. Anchor publicly (needs `CIVICLENS_SIGNING_KEY` from `py merkle.py keygen`): `py evidence001.py anchor $HOME\civiclens_private $HOME\civiclens`
10. Court pack: `py evidence001.py pack $HOME\civiclens_private $HOME\civiclens EC8DA-2023-PRES $HOME\civiclens_packs\EC8DA` then check it: `py $HOME\civiclens_packs\EC8DA\verify_vault_pack.py`

Keep `civiclens_private` out of any shared, synced or public folder. `tokens.json` in it holds the account tokens.

## What has and has not been proven

Tested: 7 new tests (add-up, blind two-reader flow, adjudication rules, challenge and re-decision, anchor, pack, offline verification, tamper detection) and an end-to-end run on the real 54-page PDF with test readings.
Not yet: any real reading by two people. No finding about the 2023 forms exists until that is done. The EC8E APC cell is covered by a stamp in this copy, so test 2 uses Annexure 2 of INEC's 2023 report for the declared figures.
A pack proves these records were in the vault no later than the anchor time and are unchanged. It does not prove the document is genuine; the certification stamps and CCIJ's FOI correspondence do that, and the stamp date (March 2024) still needs reconciling with CCIJ's account (about November 2024).
