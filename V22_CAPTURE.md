# V22: the capture page (our own copy of every form, at the source)

V22 is V21.1 plus `capture.py`, the page in `capture_static/`, `capture_load.py` and `capture_browser_test.py`. `courtpack.py` now carries the witness's signed receipt and checks it offline.

## What a witness does
1. Opens the page (it installs like an app and works without signal once loaded).
2. Chooses the election, types the polling unit code, says how they saw the form (posted at the unit, handed to an agent or observer, photographed while being filled or announced).
3. Photographs the whole form with the guide frame, adds close-ups and one photo of where it is posted (up to 5), and optionally one short video.
   The phone checks each photo for blur, glare, overexposure and low resolution and says what to fix. It warns; it never blocks.
4. Sends. The phone fingerprints every original file (SHA-256) before upload. With no signal the capture is saved on the phone and sent automatically later.
5. Gets a receipt code (made on the phone, shown once) and a receipt signed by CivicLens. "Check status" shows when the capture is in the public record and under a signed checkpoint.

## What is preserved, for review and for court
| Kept | Where | Public? |
|---|---|---|
| Every file exactly as received, write-once | archive/objects/<sha256><ext> | Fingerprint only |
| Server time of receipt, phone clock and the difference | captures table | Time only |
| How the form was seen, role of each file | captures table | No, until reviewed |
| Phone's and server's own quality measurements | captures table | No |
| Location, only if the witness ticked the box | captures table | Never |
| Signed receipt | captures table, the witness's phone, every court pack | Only if the witness shares it |
| Notes, with phone numbers and identifiers removed | submissions table | Only after review |
| Combined fingerprint and time | public/changelog.jsonl, then a signed checkpoint, then timestamp authorities | Yes |

Rows in `captures` cannot be updated or deleted (database triggers). Review uses the existing queue: `py intake.py pending DIR`, `py intake.py show DIR ID`, `py capture.py show DIR ID`, `py intake.py decide DIR ID --publish|--hold|--reject`. Court pack: `py courtpack.py build DIR ID OUT`.
Nothing identifies the witness: no account, name or phone number is asked for, and network addresses are only kept as salted hashes in memory for rate limits.

## Run it (Windows, one command at a time)
1. `py capture.py keygen`  (prints a receipt key and its public key)
2. `setx CIVICLENS_RECEIPT_KEY "PASTE_THE_KEY"`, then open a new PowerShell window. Publish the public key on the site.
3. Optional but recommended: `CIVICLENS_SIGNING_KEY` from `py merkle.py keygen`, so checkpoints are signed automatically.
4. `py capture.py serve $HOME\civiclens --port 8090`
5. Open http://127.0.0.1:8090 on the same computer to try it.

Phones need HTTPS: the phone's fingerprinting and camera only work on a secure page. On a server, put Caddy in front (it gets a certificate automatically):
`your-domain.ng { reverse_proxy 127.0.0.1:8090 }`. Without HTTPS the page still works, but the server makes the fingerprint and the receipt says so.

Settings go in sources.json under "capture": elections, max_photos, max_photo_mb, max_video_mb, per-connection daily limits, seal_every_seconds (default 60), checkpoint_every_seconds (default 600), staging_hours, slots.

## Measured, not promised
- Unit and HTTP tests: 7 (refused tampered uploads, wrong file types, receipt signature, idempotent resend, code reuse refused, write-once rows, notes and location absent from the public record, court pack checks the receipt).
- Real browser (Chromium, phone-sized screen): one capture online, one with the network off ("Saved on this phone"), network back on, queued capture sent and receipted. `py capture_browser_test.py` repeats it.
- Load, this sandbox (2 CPU cores, server and load generator on the same machine): 600 captures of about 720 KB photos at 24 at a time, 0 errors, 10 captures per second; upload p50 0.58 s, p95 1.64 s; submit p50 0.67 s, p95 1.75 s. All 600 entered the public history within one sealing interval. On election day, measure again on the real server with `py capture_load.py URL` against a test workspace.

## Not yet proven
- No real phone has used it; only a desktop browser emulating a phone. Test on Android and iPhone, including the guide-frame camera and the offline queue after closing the browser.
- Quality thresholds (blur 60, glare 1 percent clipped, overexposed 60 percent, 1000 px) are first settings, not calibrated on real EC8A photos; the phone and server sharpness numbers are on different scales.
- Photo content is not analysed on receipt; an edited or staged photo is not detected. A fingerprint shows a file did not change after it arrived.
- At about 10 captures per second on 2 cores, one such server handles roughly 36,000 captures an hour. A national day needs a larger machine, measured.
