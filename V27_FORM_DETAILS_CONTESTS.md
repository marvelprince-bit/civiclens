# V27: MundX's checks, built further

MundX (mundx.com) runs live public monitoring of INEC's published EC8A forms. V27 adopts its strongest ideas and takes each one further.

| MundX | CivicLens V27 |
|---|---|
| Figures against words | Both AI readers copy the words for every party and total. `numwords.py` converts the words to a number with fixed rules, so no AI model does the conversion. A words value is kept only if both readers' words give the same number. A mismatch is published only when it is proven, even with unclear digits: "the figure reads 120 and the words read 210". |
| Source identity matching | Both readers copy the unit code printed on the form. If it differs from the unit the photo was sent for, nothing from that photo is published or used in any comparison. A wrong label cannot turn into a finding about INEC. |
| (no equivalent) | Party-list guard. If a form prints a party missing from the configured list, the party-sum check is left undetermined instead of failing. A missing party can never produce a false "does not add up". |
| 2027 election hub (498 contests) | `contests.py` and the `/contests` page: 1 presidential, 28 governorship, 109 senatorial districts and 360 federal constituencies (the tests check these add up to 498). State constituencies are counted only from INEC's own list, because INEC changed them in 2026. Witnesses now choose the exact contest: Presidential, Senate, House, Governorship or State House of Assembly. |
| My Polling Unit | `/unit?code=...`: where the unit is in INEC's list, the number of witness photos (never the photos or who sent them), whether the unit is in the random sample and still needs a photo, the figures read from witness photos (only after the accuracy gate) beside INEC's figures, and every line published about the unit. |
| Exclusion of unreadable documents | Already better: digit-level readings. An unclear digit narrows a check instead of discarding the form. |
| Replacement detection with image fingerprints | Already present: irev.py keeps every version of INEC's portal listing, and the reuse agent finds one photo sent for two units. |
| No published accuracy figure | The accuracy gate on INEC's certified forms. Its result is published whether it passes or fails. |
| No cryptographic record described | Hash-chained history, signed checkpoints and independent timestamps. Publishing halts automatically if the history is edited. |

Party list: INEC has 21 registered parties since 5 February 2026 (DLA and NDC added). The default list is the 18 parties on the 2023 forms plus DLA and NDC. The operator sets the exact list from the 2027 forms in sources.json (`ai_reader.parties`), and the party-list guard covers any gap.
Cost: the form-details pass is one more AI request per reader per photo. Switch it off with `"read_form_details": false` (not recommended).
Not proven: real AI models copying handwritten words and unit codes from real forms.
