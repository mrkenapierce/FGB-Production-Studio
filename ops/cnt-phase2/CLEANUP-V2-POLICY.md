# EPIC CNT two-hour cleanup candidate — approved policy, December 23

Tracks #110 and #112. GitHub is the primary host implementation. No new
Lovable development request is required. Replaces, not runs alongside, the
legacy CNT rolling cleanup service. No changes to FGB, capture, encoder,
livestream, trivia, or daily publication configuration.

## Safety

- Default **dry run**; no unlink unless the reviewed service explicitly uses
  `--apply`. 3-hour minimum from both actual media end and last write.
- Complete authenticated `episode_jobs` inventory, fresh required holds,
  valid local dependency journal, stable file identity and readable duration
  are required. All pending dependency windows are protected at any age.
- Protect every segment overlapping noon–1 PM America/Chicago until the
  signed existing `cleanup` response contains that date in `noonVerifiedDates`.
  Missing/malformed data means retain all noon footage. The app's current
  implementation records verification from the publisher; confirm actual
  YouTube verification before relying on that response in production.
- Still retain the three-hour rolling recovery buffer, even for published
  noon raw segments. The existing noon uploader owns episode-specific
  cleanup after publication verification; do not replace it with this
  rolling-archive cleaner. Its deployment and actual public playback must
  be separately verified.
- Two-hour systemd timer (even UTC hours, independent of daylight-saving time). The space-watch timer checks capacity every five
  minutes; it does not scan or delete recordings unless below 5,000 MiB.
  It requests the same service, which retains all protections. Warnings
  below 10,000 MiB.
- A stale dependency response aborts. An access-time-only read does not
  prevent cleanup; actual changes in identity, size, mtime, or ctime do.
- The capture system may stop admitting new footage below its existing
  8 GB preflight. Do not lower that floor. At current reported 7.4 GB,
  an approved dry run and immediate safe reclaim are urgent, not a reason
  to override any safety check.

## Verification and approved deployment

1. Obtain explicit production approval via the existing OVH deployment
   controls. Prior attempts to deploy this repair were rejected; do not
   work around that restriction. No host deployment is triggered by
   committing this candidate.
2. Audit real filesystem free bytes, inode availability, live capture and
   archive worker start timestamps, noon hold inventory, and actual
   systemd service and timer definitions. Verify the noon preservation
   timer is active, and independently verify the publication gate.
3. Stage the candidate in an isolated location on OVH, using the existing
   protected CNT service environment, then run `--test` and a dry run
   (`--min-age-hours 3`, **without** `--apply`). Review exact eligible names,
   bytes and all exclusions. Do not run any destructive action if the
   inventory is incomplete or cleanup reports an error. No secret output.
4. Once the dry run is reviewed and production activation approved, install
   the script and space watcher in /opt/epic-archive-cleanup. Verify
   checksums. Install the service and timer drop-ins from cleanup-v2-systemd/ for
   *epic-archive-cleanup-cnt* and the two space-watch units. Verify merges
   with systemd-analyze verify. Do not install the apply drop-in until
   approval. Use one service for a folder, not parallel deleters.
5. Activate only the cleanup timer and space-watch timer; reload systemd
   and start the cleanup service once so it reclaims safe expired files
   immediately. Do not restart capture, encoder, trivia, archive worker,
   or noon preservation/publication service. Do not alter credentials.
6. Record real before/after available bytes (not sum of logical file sizes);
   verify cleanup-status.json, service result, next two-hour trigger, space
   watcher, unchanged start timestamps, and actual noon media/YouTube
   publication. If safe reclaimed space is insufficient, keep protected
   footage and report the need for another approved storage action.

Tests from this directory:
`python3 cnt-buffer-cleanup-v2.py --test` and
`python3 -m unittest discover -s . -p 'test_cleanup_v2.py' -v`.
All tests use synthetic data, not production files.
