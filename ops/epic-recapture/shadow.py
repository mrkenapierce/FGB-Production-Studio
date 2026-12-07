#!/usr/bin/env python3
"""Isolated EPIC recapture probe. No network client, publication, or archive mutation."""
import argparse
import fcntl
import hashlib
import stat
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import math
import os
import re
import sqlite3
import shutil
import subprocess
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path

observer_file = Path(__file__).resolve().parents[1] / "epic-episode-publisher/epic-air-observer.py"
spec = importlib.util.spec_from_file_location("epic_observer", observer_file)
observer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(observer)

SEG = re.compile(r"live-(\d{8})-(\d{6})-?([+-]\d{4})\.ts")


class Wait(Exception):
    pass


class Reject(Exception):
    pass


class ProbeObserver(observer.Observer):
    def __init__(self, origin, targets, start, finish):
        super().__init__(origin)
        self.targets, self.start, self.finish = targets, start, finish
        self.durations = {}

    def message(self, msg, now):
        if not isinstance(msg, dict):
            return
        for key in ("mediaTime", "duration"):
            n = msg.get(key)
            if type(n) not in (int, float) or not math.isfinite(n) or n < 0:
                self._interrupt(now)
                return
        self.watchdog(now)
        pid, track, event = (msg.get(k) for k in ("playId", "trackId", "event"))
        if not all(isinstance(v, str) for v in (pid, track, event)):
            return
        if event == "start" and abs(self.targets.get(track, -999) - msg["duration"]) <= 2:
            self.durations[pid] = self.targets[track]
        if self.open and self.open["playId"] == pid and pid in self.durations:
            if (abs(self.durations[pid] - msg["duration"]) > 2 or
                    msg["mediaTime"] < self.open["lastMedia"] - .2):
                self._interrupt(now)
                return
        super().message(msg, now)
        if event == "start" and (not self.open or self.open["playId"] != pid):
            self.durations.pop(pid, None)

    def _report(self, play, event, now):
        # Reuse observer validation but never spool signed events or call its main().
        super()._report(play, event, now)
        if not self.pending:
            return
        self.pending.clear()
        pid, track = play["playId"], play["trackId"]
        seconds = self.durations.get(pid)
        if seconds is None:
            return
        if event == "start":
            self.start(track, pid, play["t0"])
        else:
            self.durations.pop(pid, None)
            if event == "end" and abs((now - play["t0"]) - seconds) <= 3:
                self.finish(track, pid, play["t0"], now, seconds)


def run(*args, timeout=90):
    try:
        return subprocess.run(args, check=True, text=True, capture_output=True, timeout=timeout).stdout
    except (subprocess.SubprocessError, OSError) as exc:
        raise Reject(f"{args[0]} could not read or verify media") from exc


def probe(path, *args):
    return json.loads(run("ffprobe", "-v", "error", *args, "-of", "json", str(path)))


def fingerprint(path):
    s = path.lstat()
    return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def select(spool, start, end, *, now, stable=30):
    entries = []
    for path in spool.glob("live-*.ts"):
        m = SEG.fullmatch(path.name)
        if m and not path.is_symlink() and path.is_file():
            stamp = datetime.strptime("".join(m.groups()), "%Y%m%d%H%M%S%z").timestamp()
            entries.append((stamp, path, fingerprint(path)))
    entries.sort()
    if len(entries) < 2 or entries[-1][0] < end:
        raise Wait("waiting for successor segment")
    chosen, cursor = [], start
    # Include at most the segment immediately preceding start plus its successors.
    prior = [i for i, (stamp, _, _) in enumerate(entries) if stamp <= start]
    if not prior:
        raise Reject("start missing from spool")
    for i in range(prior[-1], len(entries) - 1):
        stamp, path, info = entries[i]
        if (i and entries[i - 1][0] == stamp) or entries[i + 1][0] == stamp:
            raise Reject("duplicate segment clock")
        if now - info[3] / 1e9 < stable:
            raise Wait("segment not closed long enough")
        metadata = probe(path, "-show_entries", "format=duration")
        duration = float(metadata.get("format", {}).get("duration", 0))
        if not math.isfinite(duration) or duration <= 0:
            raise Reject("unreadable segment")
        if abs(stamp + duration - entries[i + 1][0]) > .75 or stamp > cursor + .25:
            raise Reject("segment gap or clock discontinuity")
        validate(path, duration, decode=False)
        chosen.append((stamp, path, info))
        cursor = entries[i + 1][0]
        if cursor >= end:
            return chosen
    raise Wait("window not closed")


def validate(path, expected, *, decode=True):
    data = probe(path, "-show_streams", "-show_packets",
                 "-show_entries", "stream=index,codec_type:packet=stream_index,pts_time,duration_time")
    bounds = []
    for kind in ("audio", "video"):
        tracks = [s["index"] for s in data.get("streams", []) if s["codec_type"] == kind]
        if len(tracks) != 1:
            raise Reject(f"expected one {kind} track")
        try:
            pts = sorted((float(p["pts_time"]), float(p["duration_time"])) for p in data["packets"]
                         if p["stream_index"] == tracks[0])
        except (KeyError, ValueError) as exc:
            raise Reject(f"unverifiable {kind} timestamps") from exc
        if (not pts or any(not math.isfinite(t) or not math.isfinite(d) or d <= 0 for t, d in pts)
                or abs(pts[-1][0] + pts[-1][1] - pts[0][0] - expected) > .45
                or any(t1 - t0 - d0 > .25 for (t0, d0), (t1, _) in zip(pts, pts[1:]))):
            raise Reject(f"incomplete {kind} timeline")
        bounds.append((pts[0][0], pts[-1][0] + pts[-1][1]))
    if max(abs(a - b) for a, b in zip(*bounds)) > .25:
        raise Reject("audio/video edges do not line up")
    if decode:
        run("ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(path),
            "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-", timeout=3600)


def cut(spool, output, start, end, seconds, *, now):
    selected = select(spool, start, end, now=now)
    required = sum(info[2] for _, _, info in selected) * 2 + 2 * 1024**3
    if shutil.disk_usage(output.parent).free < required:
        raise Reject("insufficient scratch space")
    with tempfile.TemporaryDirectory(dir=output.parent) as scratch:
        scratch = Path(scratch)
        concat = scratch / "input.ffconcat"
        # Segment basenames are allowlisted; private numbered symlinks avoid path escaping.
        lines = ["ffconcat version 1.0"]
        for i, (stamp, path, _) in enumerate(selected):
            name = f"{i}.ts"
            (scratch / name).symlink_to(path)
            following = selected[i + 1][0] if i + 1 < len(selected) else None
            lines.append(f"file {name}")
            if following is not None:
                lines.append(f"duration {following - stamp:.6f}")
        concat.write_text("\n".join(lines) + "\n")
        candidate = scratch / "candidate.mp4"
        run("ffmpeg", "-nostdin", "-v", "error", "-xerror", "-f", "concat", "-safe", "1",
            "-i", str(concat), "-ss", f"{start - selected[0][0]:.6f}",
            "-t", f"{seconds:.6f}", "-map", "0:v:0", "-map", "0:a:0",
            "-c:v", "libx264", "-preset", "veryfast", "-threads", "2",
            "-af", "aresample=async=1:min_hard_comp=0.25", "-fps_mode", "passthrough", "-c:a", "aac", "-movflags", "+faststart", str(candidate), timeout=3600)
        validate(candidate, seconds)
        if any(fingerprint(path) != info for _, path, info in selected):
            raise Reject("source changed during cut")
        # Never overwrite a previous result, including a result from a killed process.
        with candidate.open("rb") as f:
            os.fsync(f.fileno())
        receipt = asset_receipt(candidate)
        os.link(candidate, output)
        fd = os.open(output.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        return receipt


def asset_receipt(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        identity = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
        if not stat.S_ISREG(before.st_mode) or before.st_size == 0:
            raise Reject("output is not a nonempty regular file")
        with os.fdopen(fd, "rb", closefd=False) as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        if identity(before) != identity(os.fstat(fd)) or identity(before) != fingerprint(path):
            raise Reject("output changed while computing its receipt")
        return before.st_size, digest
    finally:
        os.close(fd)


def reconcile(root, state, targets):
    finished = set()
    for track, size, digest in state.execute("SELECT track, size, sha256 FROM ready"):
        if track not in targets:
            continue
        try:
            if size is None or not digest or asset_receipt(root / (track + ".mp4")) != (size, digest):
                raise Reject("unverified output")
        except (Reject, OSError) as exc:
            raise SystemExit(f"Ready receipt has no matching verified MP4 for {track}; preserve and reconcile") from exc
        finished.add(track)
    return finished


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--log", type=Path, required=True)
    p.add_argument("--spool", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--targets", type=Path, required=True, help="Private JSON object: track UUID -> expected seconds")
    p.add_argument("--origin", required=True)
    p.add_argument("--offset", type=float, required=True, help="Measured tap timestamp minus observer timestamp, in seconds")
    p.add_argument("--watch-seconds", type=int, default=14400)
    a = p.parse_args()
    if not math.isfinite(a.offset) or abs(a.offset) > 30 or not 0 < a.watch_seconds <= 14400:
        p.error("measured offset and time limit out of range")
    targets = json.loads(a.targets.read_text())
    if (not isinstance(targets, dict) or not 1 <= len(targets) <= 2 or
            any(str(uuid.UUID(k)) != k or type(v) not in (int, float) or not 1 <= v <= 1800
                for k, v in targets.items())):
        p.error("expected one or two explicit track IDs and known durations")
    os.umask(0o077)
    a.output, a.spool = a.output.resolve(), a.spool.resolve(strict=True)
    if a.output == a.spool or a.output.is_relative_to(a.spool) or a.spool.is_relative_to(a.output):
        p.error("output and spool must be separate")
    a.output.mkdir(mode=0o700, exist_ok=True)
    if a.output.stat().st_mode & 0o077:
        p.error("output must be private")
    # Separate process lock; SQLite persists each verified cut individually.
    with (a.output / "probe.lock").open("a") as lock, sqlite3.connect(a.output / "probe.sqlite") as state, ThreadPoolExecutor(max_workers=1) as executor:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state.execute("CREATE TABLE IF NOT EXISTS ready(track TEXT PRIMARY KEY, play TEXT UNIQUE NOT NULL)")
        cols = {r[1] for r in state.execute("PRAGMA table_info(ready)")}
        for name, kind in (("size", "INTEGER"), ("sha256", "TEXT")):
            if name not in cols:
                state.execute(f"ALTER TABLE ready ADD COLUMN {name} {kind}")
        state.commit()
        return watch(a, targets, state, executor)


def watch(a, targets, state, executor):
    finished = reconcile(a.output, state, targets)
    if targets.keys() <= finished:
        return 0
    waiting = {}
    active = None

    def start(track, pid, when):
        if track not in finished and track not in waiting:
            print("target playback started:", track, pid, flush=True)

    def finish(track, pid, first, last, seconds):
        if track not in finished and track not in waiting:
            waiting[track] = (pid, first + a.offset, max(last, first + seconds) + a.offset, seconds, time.monotonic())

    obs = ProbeObserver(a.origin, targets, start, finish)
    deadline = time.monotonic() + a.watch_seconds
    with a.log.open(errors="replace") as source:
        source.seek(0, os.SEEK_END)  # Never treat existing log history as a fresh airing.
        anchor = source.tell()
        if not os.path.isfile(a.log):
            raise SystemExit("Playback input must be a regular log")
        inode = os.fstat(source.fileno()).st_ino
        while (time.monotonic() < deadline or active) and not targets.keys() <= finished:
            stat = a.log.stat()
            if stat.st_ino != inode or stat.st_size < anchor:
                raise SystemExit("Playback log rotated/truncated; stop rather than infer a boundary")
            if stat.st_size - anchor > 128 * 1024:
                raise SystemExit("Playback log fell behind; event timestamps cannot be trusted")
            while (line := source.readline(16_384)):
                if len(line) == 16_384 and not line.endswith("\n"):
                    raise SystemExit("Playback log line is not bounded")
                if not line.endswith("\n"):
                    source.seek(anchor)
                    break
                anchor = source.tell()
                obs.line(line, time.time())
            obs.watchdog(time.time())
            if active and active[2].done():
                track, pid, future = active
                active = None
                try:
                    size, digest = future.result()
                except Wait:
                    pass
                except (Reject, OSError, ValueError, KeyError) as exc:
                    print("candidate rejected:", track, str(exc) if isinstance(exc, Reject) else type(exc).__name__, flush=True)
                    del waiting[track]
                else:
                    state.execute("INSERT INTO ready (track, play, size, sha256) VALUES (?, ?, ?, ?)", (track, pid, size, digest))
                    state.commit()
                    finished.add(track)
                    del waiting[track]
                    print("verified local A/V; NOT UPLOADED:", track, flush=True)
            for track, (pid, first, last, seconds, queued) in list(waiting.items()):
                if active or time.monotonic() >= deadline:
                    break
                output = a.output / (track + ".mp4")
                if output.exists():
                    raise SystemExit("Existing output without current receipt; keep it and reconcile manually")
                if time.monotonic() - queued > 900:
                    print("closed coverage timed out:", track, flush=True)
                    del waiting[track]
                    continue
                active = track, pid, executor.submit(cut, a.spool, output, first, last, seconds, now=time.time())
            time.sleep(.25)
    return 0 if targets.keys() <= finished else 2


if __name__ == "__main__":
    raise SystemExit(main())
