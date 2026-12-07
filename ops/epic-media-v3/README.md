# EPIC Media Production System V3

Status: isolated development; NOT authorized for automatic cutover by a green CI result.
No Lovable builds, credits, schema changes or new paid services. Existing livestream, trivia and prize operations must remain untouched.

## Architecture and acceptance
- Read-only verified production feed fan-out; never bind a competing unicast UDP consumer. Audit actual source and CPU/disk headroom before enabling capture.
- Continuous 60-second finalized video segments and independent audio capture, UTC timestamps and monotonic coverage, Chicago timezone only for scheduling. Record measured timestamps, not guessed filename coverage.
- Local SQLite durable media inventory, production jobs, leases and publication receipts. Atomic file finalization, fsync, integrity hashes, explicit missing coverage alarms. No deletion during shadow operation.
- Rolling video target 3 hours; audio target 7 days if capacity supports it. Reserve disk for protected backlog, scratch and encoder. On low storage alert and stop optional work before threatening livestream. Never delete unpublished job inputs or ambiguous legacy media.
- Daily noon job automatically reserves 12:00–13:00 America/Chicago before capture; assemble exact window; validate full audio/video decoding and continuity; publish target 13:30. Audio-only fallback is a distinct product, never a successful noon video.
- Arbitrary audio/video range jobs, audio-to-branded-video, independent audio export, preview, captions and clips. Standalone authenticated admin service on OVH (no Lovable). Transcript search later; no claim of working UI until tested.
- Reuse existing verified YouTube adapter only after reviewing private-first workflow and durable upload-session reconciliation. Single public publication owner; ambiguous upload outcomes must reconcile existing video IDs, not blindly retry. Verify target channel, visibility, processing, playlist and media receipt before releasing inputs.
- No runtime credentials in repository, no new exposed ports without authorization. Use approved deployment path and pinned server identity. Do not add a workflow to evade an existing approval gate.

## Gates
1. Read-only runtime inventory, capacity and actual source proof.
2. Offline regression tests, real FFmpeg synthetic-media tests and failure injection.
3. Shadow capture with real feed, no public uploads/deletion, three accelerated private end-to-end tests and full 60-minute test.
4. Verify restart recovery, disk pressure, missing segment, audio/video corruption, interrupted upload and duplicate prevention; confirm existing stream continuity.
5. Transfer single publishing authority atomically; keep legacy rollback path, protect outstanding media.
6. One unattended daily cycle is initial operational acceptance, seven consecutive daily cycles is reliability acceptance.
7. Retire obsolete timers only after gate 6 and dependency/media audit; never delete unpublished assets.
Record actual logs, checksums, media validation and video IDs for each gate. A merge, green timer, or heartbeat is not acceptance.

## First increment
The local catalog prototype is intentionally non-destructive and has no server or upload integration. Subsequent increments must implement recorder, assembler, publisher, retention and admin service with independent tests. Do not deploy this prototype as a replacement.
