#!/usr/bin/env python3
"""Preserve closed CNT segments with measured audio/video overlap of EPIC noon."""
import argparse
import datetime as dt
import errno
import fcntl
import json
import math
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
from zoneinfo import ZoneInfo

CHICAGO = ZoneInfo('America/Chicago')
MAX_SEGMENT = 900
SETTLE_SECONDS = 5
REPORT_GRACE_SECONDS = 1200
GAP_TOLERANCE = 1.0
MIN_FREE_BYTES = 5 * 1024**3
FALLBACK = {errno.EXDEV, errno.EPERM, errno.EACCES, errno.EMLINK, errno.EOPNOTSUPP}

def preserve_file(source, destination):
    if destination.exists():
        if destination.is_symlink() or destination.stat().st_size != source.stat().st_size:
            raise RuntimeError(f'Existing protected file has unexpected size: {destination.name}')
        return
    try:
        os.link(source, destination)
        return
    except OSError as exc:
        if exc.errno not in FALLBACK:
            raise
    if shutil.disk_usage(destination.parent).free - source.stat().st_size < MIN_FREE_BYTES:
        raise RuntimeError('Insufficient disk headroom for cross-device copy')
    tmp = None
    try:
        with source.open('rb') as src, tempfile.NamedTemporaryFile(dir=destination.parent, prefix='.'+destination.name+'.', suffix='.part', delete=False) as out:
            tmp = Path(out.name)
            before = os.fstat(src.fileno())
            shutil.copyfileobj(src, out, 1024*1024)
            out.flush()
            os.fsync(out.fileno())
            after = os.fstat(src.fileno())
            if not before.st_size or before.st_size != after.st_size or before.st_mtime_ns != after.st_mtime_ns or out.tell() != before.st_size:
                raise RuntimeError(f'Source changed during copy: {source.name}')
        os.replace(tmp, destination)
        fd = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)




def stamp(path):
    return dt.datetime.strptime(path.stem, 'live-%Y%m%d-%H%M%S-%z').timestamp()


def noon(date):
    left = dt.datetime.combine(date, dt.time(12), tzinfo=CHICAGO)
    return left.timestamp(), (left + dt.timedelta(hours=1)).timestamp()


def inventory(root):
    if not root.is_dir():
        raise RuntimeError(f'Missing archive directory: {root.name}')
    entries = []
    for p in root.glob('live-*.ts'):
        try:
            s = p.lstat()
            if stat.S_ISREG(s.st_mode) and s.st_size:
                entries.append((stamp(p), p, s))
        except (ValueError, FileNotFoundError):
            continue
    return sorted(entries, key=lambda x: (x[0], x[1].name))


def probe(path):
    output = subprocess.run([
        'ffprobe', '-v', 'error', '-probesize', '1000000', '-analyzeduration',
        '2000000', '-show_entries', 'stream=codec_type:format=duration',
        '-of', 'json', str(path)
    ], check=True, capture_output=True, text=True, timeout=8)
    obj = json.loads(output.stdout)
    if not {'video', 'audio'} <= {s.get('codec_type') for s in obj.get('streams', [])}:
        raise ValueError('missing audio or video')
    duration = float(obj['format']['duration'])
    if not math.isfinite(duration) or not 0 < duration <= MAX_SEGMENT:
        raise ValueError('invalid segment duration')
    return duration


def identity(s):
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns


def ranges(intervals):
    union = []
    for l, r in sorted(intervals):
        if union and l <= union[-1][1] + GAP_TOLERANCE:
            union[-1] = (union[-1][0], max(union[-1][1], r))
        else:
            union.append((l, r))
    return union


def inspect(root, hold, now, date, *, dry_run=False, measure=probe):
    left, right = noon(date)
    folder = hold / date.isoformat()
    entries = inventory(root)
    newest = max((x[0] for x in entries), default=float('-inf'))
    archived = inventory(folder) if folder.is_dir() else []
    intervals = []
    protected = 0
    newly_protected = 0
    awaiting = 0
    errors = []
    ready_names = set()
    if folder.is_symlink():
        raise RuntimeError('Refusing a symbolic-link hold directory')

    def assess(t, p, before):
        d = measure(p)
        if not math.isfinite(d) or not 0 < d <= MAX_SEGMENT:
            raise ValueError('invalid segment duration')
        if identity(p.lstat()) != identity(before):
            raise ValueError('segment changed while probing')
        return d

    for t, p, before in archived:
        if t >= right or t + MAX_SEGMENT <= left:
            continue
        try:
            d = assess(t, p, before)
            if t + d <= left:
                continue
            intervals.append((max(t,left), min(t + d,right)))
            ready_names.add(p.name)
            protected += 1
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            errors.append(f'{p.name}: protected file failed validation ({type(exc).__name__})')

    for t, src, before in entries:
        if t + MAX_SEGMENT <= left or t >= right or src.name in ready_names:
            continue
        # A newer nonempty segment plus a stable, settled older inode provides
        # closure evidence for this sequential rolling recorder. Never take its tail.
        if newest <= t or now.timestamp() - before.st_mtime < SETTLE_SECONDS:
            awaiting += 1
            continue
        try:
            d = assess(t, src, before)
            if t + d <= left:
                continue
            if not dry_run:
                folder.mkdir(parents=True, exist_ok=True)
                preserve_file(src, folder / src.name)
                if identity(src.lstat()) != identity(before):
                    raise ValueError('source changed while being protected')
            newly_protected += 1
            intervals.append((max(t,left), min(t+d,right)))
        except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as exc:
            errors.append(f'{src.name}: preservation failed ({type(exc).__name__})')

    union = ranges(intervals)
    complete = len(union) == 1 and union[0][0] <= left + GAP_TOLERANCE and union[0][1] >= right - GAP_TOLERANCE
    if not complete and now.timestamp() >= right + REPORT_GRACE_SECONDS:
        errors.append('No complete closed audio/video coverage of the noon hour')
    return {
        'date': date.isoformat(), 'dry_run': dry_run,
        'existing_hold': protected, 'new_overlap': newly_protected,
        'awaiting_close': awaiting, 'complete': complete,
        'ranges': [[round(a-left,3),round(b-left,3)] for a,b in union],
        'errors': errors,
    }


def main():
    args = argparse.ArgumentParser()
    args.add_argument('--dry-run', action='store_true')
    args.add_argument('--date', type=dt.date.fromisoformat)
    opts = args.parse_args()
    now = dt.datetime.now(CHICAGO)
    date = opts.date or now.date()
    left, right = noon(date)
    # The timer runs all day. Do not touch storage outside this day's recovery window.
    if not opts.date and not left <= now.timestamp() <= right + 3*3600:
        return 0
    root = Path('/srv/cnt-archive/rolling')
    hold = Path('/srv/epic-power-hour/archive-hold')
    if opts.dry_run:
        result = inspect(root, hold, now, date, dry_run=True)
    else:
        hold.mkdir(parents=True, exist_ok=True)
        with (hold / '.preserve.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            result = inspect(root, hold, now, date)
    print(json.dumps(result), flush=True)
    return int(bool(result['errors']))


if __name__ == '__main__':
    raise SystemExit(main())
