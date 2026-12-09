# EPIC Replay & Recapture: isolated proof
This operator probe follows new EPIC playback boundaries in an existing Chromium
log using the repository's EPIC observer. It makes no request to the website and
does not change the playlist. For allowlisted tracks only, it waits for stable
coverage in a separate recorder's spool, cuts one result per track, and checks
audio/video packet timelines and a full decode. Interrupted plays, a missing
start, a recording gap, unstable files, low disk, and unverified media never
produce an accepted receipt. Outputs are private local files, not upload jobs.
This does not reset blocked jobs or bypass the website's duplicate protection.

## Verify offline
With Python 3.12+ and FFmpeg:
```sh
python3 -B -m unittest discover -s ops/epic-recapture -v
```
The fixtures are synthetic and include a real transport-stream cut and a live
log-following CLI test. No tokens, OVH access, YouTube uploads or Lovable writes.

## Live shadow prerequisites (not verified by offline tests)
- Verify a current read-only Chromium log source and fresh episode boundary
  events. Use a protected transport for the live log; do not start another
  browser/encoder or reload the live browser to obtain it. A log rotation,
  source interruption or lag invalidates the observation.
- Provision a fresh, independent, private, storage-bounded recorder spool from
  a verified non-competing tap of the same output. The directory must contain
  time-stamped MPEG-TS segments named like
  `live-20261206-120000--0600.ts`, captured before the selected play begins.
  Keep spool and outputs until human-verifiable publication. Do not run this
  on the current recorder's disk or point this at the primary rolling archive as
  a substitute for proving the replacement.
- Check disk reserve and use separate compute for cutting. Measure the signed
  difference between the playback event clock and the segment source timestamp.
  If the delay drifts, or visual/audio markers do not agree on the calibration,
  do not run the pilot. Packet checks are not content identification: compare
  the finished audio and trivia against the intended play before uploading.
- Use a private JSON object mapping the exact approved **track** UUIDs (not
  episode/job UUIDs) to known duration in seconds. At most two targets. No
  production IDs, secrets, recordings or paths belong in this repository.

```sh
python3 -B ops/epic-recapture/shadow.py --log "$FRESH_LOG" \
  --spool "$PRIVATE_SPOOL" --output "$PRIVATE_OUTPUT" --targets "$PRIVATE_TARGETS" \
  --origin "$VERIFIED_ORIGIN" --offset "$MEASURED_OFFSET"
```
Exit 0 means locally validated files for every selected track; exit 2 means
incomplete. An output with no receipt after a crash is kept for reconciliation,
never overwritten. On restart, a saved receipt must match the local MP4 size
and SHA-256. Missing, changed, or pre-checksum assets stop with a nonzero exit
and leave both receipt and media untouched for reconciliation. Stop the probe
to roll back; the live stream is unaffected.

## Before any publication
Recheck both original jobs plus the host's durable upload state for existing
videos, resumable sessions or ambiguous initiation. If anything disagrees,
stop and reconcile rather than upload. A private end-to-end test on the exact
EPIC account must play correctly before enabling public delivery. Any production
publisher must use the existing per-job ownership and YouTube verification gates,
preserve old jobs, and allow exactly one uploader per track. This probe has no
production deployment or publication mechanism.
