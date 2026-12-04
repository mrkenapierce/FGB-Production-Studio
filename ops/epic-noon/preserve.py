#!/usr/bin/env python3
"""Protect closed noon archive segments; support separate filesystems."""
import datetime as dt
import errno
import fcntl
import os
from pathlib import Path
import shutil
import tempfile
from zoneinfo import ZoneInfo

CHICAGO = ZoneInfo('America/Chicago')
FALLBACK = {errno.EXDEV, errno.EPERM, errno.EACCES, errno.EMLINK, errno.EOPNOTSUPP}


def preserve_file(source, destination):
    if destination.exists():
        if destination.stat().st_size != source.stat().st_size:
            raise RuntimeError(f'Existing protected file has unexpected size: {destination.name}')
        return
    try:
        os.link(source, destination)
        return
    except OSError as exc:
        if exc.errno not in FALLBACK:
            raise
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


def preserve(root, hold, now):
    hold.mkdir(parents=True, exist_ok=True)
    failures = []
    with (hold / '.preserve.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for source in sorted(root.glob('live-*.ts')):
            try:
                stamp = dt.datetime.strptime(source.stem, 'live-%Y%m%d-%H%M%S-%z').astimezone(CHICAGO)
            except ValueError:
                continue
            if stamp.hour != 12 or stamp.minute % 10 or stamp.second or now.timestamp() < stamp.timestamp() + 620:
                continue
            try:
                folder = hold / stamp.date().isoformat()
                folder.mkdir(exist_ok=True)
                preserve_file(source, folder / source.name)
            except (OSError, RuntimeError) as exc:
                failures.append(f'{source.name}: {exc}')
    return failures


def main():
    failures = preserve(Path('/srv/cnt-archive/rolling'), Path('/srv/epic-power-hour/archive-hold'), dt.datetime.now(CHICAGO))
    for failure in failures:
        print(failure, flush=True)
    return bool(failures)


if __name__ == '__main__':
    raise SystemExit(main())
