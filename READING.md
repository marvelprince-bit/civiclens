# CivicLens form reading and blind comparison

## Retry and upgrade behaviour

Witness and portal queues retry old failed, skipped, substituted and incompatible readings from the archived image. A failed attempt is saved privately in read_attempts. The next eligible polling cycle starts after 60 seconds, doubling after each failure up to six hours. This survives restart. A form-detail or enhancement API error is not a completed read. A successful response with genuinely unclear digits remains unresolved, not guessed. Missing or corrupt originals need a usable replacement. Repeated calls can incur charges.

Original ledger rows stay unchanged. For current records use ai_form_reads_latest and machine_tally_latest. A backup is audit information only. The two actual providers and models, the arbiter if used and the processing mode must match before any reading counts. A newer upload holds the previous unit out of the tally until the replacement qualifies. Public CSVs refresh on the next tabulation cycle. Previously published history is not erased.

The updater replaces managed model lists and provider definitions, removes retired arbiters, and preserves local photo-sharing consent and worker limits. Run the accuracy check again after a model or pipeline change. Validate API availability before enabling large backlogs.

The production defaults enable ai_reader.enhanced_retry. The two readers first work independently. If any cells are unclear the same two readers get a contrast-adjusted, sharpened, sometimes enlarged working copy with only unresolved keys requested. This can add two paid or quota-consuming model calls per image. Neither model sees the other's answer. The retry fills a cell only when both agree on a whole number and no earlier known digit contradicts it. It does not reconstruct evidence from the totals. The source fingerprint, working-copy fingerprints, model replies and remaining unclear cells stay in the private reading record.

The reader accepts ordinary JPEG, PNG, WebP, HEIC/HEIF, AVIF, TIFF, BMP and GIF stills plus single-page PDFs. The phone capture route is for images, not PDF uploads. Use a current Pillow with AVIF support, pillow-heif and Poppler. Multi-page PDFs and multi-frame images require separate working copies linked to the source. Oversized, corrupt or unsupported inputs are not successful readings. Camera orientation depends on the EXIF tag. Occluded or erased digits cannot be recovered reliably. The first and second passes can share an error.

## Find what still needs attention

Run locally on the server, as the service account, in /opt/civiclens/src:

    /opt/civiclens/venv/bin/python reading_queue.py /var/lib/civiclens

This read-only report is private. It lists logged whole-form captures without readings, missing archived uploads, failures, skipped forms, incomplete cells and failed or undecided checks. It may include optional rows, prior versions and checks that have already been investigated. It cannot discover forms never listed or submitted. It does not automatically resubmit historical failures or alter evidence. Request a clearer source where possible. Do not put the report in the public directory.

## Test against people

Use a previously unseen sample of real EC8A forms with different handwriting, lighting, damage, stamps, angles and compression. Use a separate private directory OUT. Before anyone enters answers, copy the blank transcriber_A.csv to blind.csv. Give a separate experienced reader only the images and blank sheet, not the answers. Keep this person separate from reference readers A, B and the adjudicator C. Repeat for several independent readers with separate files.

    python refset.py select DIR OUT --election NAME --size 300
    python refset.py reconcile OUT
    python refset.py benchmark OUT --config DIR/sources.json
    python refset.py compare OUT blind.csv

Fill A and B independently before reconciliation. If they disagree, fill C and reconcile again. Resolve and report any remaining unknowns; only settled reference digits are scored. Benchmark calls the configured providers. Keep predictions private until blind responses are locked. Do not tune the reader on this sample. Report correct, wrong and unread cells, perfect forms, excluded cells and failed scans for both sides. A better accuracy rate on easy digits alone does not establish superiority. Review the comparison by difficulty and party, then repeat on a fresh holdout. The comparison itself cannot open the publication gate. Only use the benchmark's --workspace DIR option to record a real gate result. Enabling enhanced retry invalidates earlier reader certificates.
