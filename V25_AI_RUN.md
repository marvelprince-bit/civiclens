# V25: AI-run election mode

On election days CivicLens runs without people: every witness photo of a result form is read by AI, checked, and once AI accuracy has been proven, the findings are published. People (the operating team) come in only when evidence is needed in a tribunal, because a witness must swear and a person must sign the certificate there.

## How a form is read (`ai_reader.py`)
1. Two different AI models read every cell blind. Each writes digits, with ? for any digit it cannot read, never a guess.
2. Digits both agree on are kept; a digit either marked ? stays ?.
3. Only the cells they disagree on go to a third model, read blind. A digit is kept only where two of the three agree; otherwise it stays ?.
4. Checks run with digit ranges, so a check "fails" only when no value of the unclear digits could make it pass.
Every raw model answer, the models' names and the prompt fingerprint are kept.

## Election mode (`autoread.py`, a service on the server)
- Reads the "whole form" photo of every capture (never context photos or videos), only when the operator sets `"send_capture_photos_to_ai": true`. The capture page then tells witnesses that form photos are read by AI.
- Checks each form: party votes add up to total valid votes; valid + rejected = used; used not more than accredited; accredited not more than registered; ballots issued = unused + spoiled + used.
- Results are write-once. A failed check is published to the signed public history only after the accuracy gate has passed, worded as arithmetic with the photo's fingerprint and the model names, and "not a statement about cause".

## The accuracy gate (`ai_reader.py benchmark-file`)
Before auto-publishing, the AI readers are measured on Evidence 001 (INEC's certified EC8D(A), page 2 of the CCIJ PDF) against reference figures:
    pdftoppm -r 300 -f 2 -l 2 -png CCIJ_INEC_HQTRS_Election_Results_Response_Mar182024.pdf page
    py ai_reader.py - benchmark-file research/evidence_001/task_EC8DA-2023-PRES.json --page-image page-02.png --reference research/evidence_001/reference_EC8DA_secondary.json --config /var/lib/civiclens/sources.json --workspace /var/lib/civiclens
Default thresholds: at least 100 cells, at least 99.5% right where the models gave a number, at most 0.2% wrong overall. Unreadable cells count as abstentions, not errors. The result and the verdict go into the public history either way.
The reference set is from secondary sources (community transcriptions, three known slips corrected, national totals from INEC's report); every mismatch is listed so a person can look at the form.

## Configuration (sources.json, by the operator)
    "ai_reader": {
      "readers": [ {"name": "openai", "kind": "openai", "model": "...", "url": "https://api.openai.com/v1/chat/completions", "key_env": "OPENAI_API_KEY", "accept_images": true},
                   {"name": "anthropic", "kind": "anthropic", "model": "...", "url": "https://api.anthropic.com/v1/messages", "key_env": "ANTHROPIC_API_KEY", "accept_images": true} ],
      "arbiter":  {"name": "gemini", "kind": "openai", "model": "...", "url": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions", "key_env": "GEMINI_API_KEY", "accept_images": true},
      "parties":  ["...the party codes printed on the 2027 forms..."],
      "send_capture_photos_to_ai": true
    }
Keys go in /etc/civiclens/civiclens.env (root only), never in sources.json. The AI accounts and their cost belong to the operator.

## Tested / not proven
Tested with a local stand-in model server: blind readings, tie-break only on disputed cells, 2-of-3 digit agreement, unreadable never guessed, readers must be different models, incomplete answers rejected, benchmark and gate, machine decisions in the vault (no overwrite without challenge), election mode reads only form photos, publishes nothing before the gate and only the failed check after it, and stops if the operator has not allowed photos to go to AI. The full benchmark ran on the real EC8D(A) page through the stand-in.
Not proven: no real AI model has read a form yet. The accuracy of real models on handwritten Nigerian forms is unknown until the benchmark is run with real keys; the 2027 party list must be set from the actual forms.
