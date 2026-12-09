import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

import shadow

T1, T2, PLAY = [f"00000000-0000-4000-8000-00000000000{i}" for i in (1, 2, 3)]
ORIGIN = "https://example.invalid"


def line(track, play, event, seq, media, seconds=4, origin=ORIGIN):
    msg = dict(v=1, channel="cnt", trackId=track, playId=play, event=event,
               seq=seq, mediaTime=media, duration=seconds)
    return f'EPIC_AIR_BOUNDARY {json.dumps(msg)} source: {origin}/broadcast\n'


class Observation(unittest.TestCase):
    def setUp(self):
        self.starts, self.ends = [], []
        self.obs = shadow.ProbeObserver(ORIGIN, {T1: 4, T2: 5},
                                        lambda *v: self.starts.append(v), lambda *v: self.ends.append(v))

    def send(self, event, seq, media, **kw):
        when = kw.pop("when", media)
        self.obs.line(line(kw.pop("track", T1), PLAY, event, seq, media, **kw), 100 + when)

    def test_valid_fresh_play_once(self):
        self.send("start", 1, 0)
        self.send("tick", 2, 2)
        self.send("end", 3, 4)
        self.send("end", 3, 4)
        self.assertEqual(self.starts, [(T1, PLAY, 100)])
        self.assertEqual(self.ends, [(T1, PLAY, 100, 104, 4)])

    def test_other_origin_and_wrong_duration(self):
        self.send("start", 1, 0, origin="https://other.invalid")
        self.send("end", 2, 4)
        self.send("start", 1, 0, track=T2, seconds=9)
        self.assertEqual(self.starts, [])
        self.assertEqual(self.ends, [])

    def test_restart_interrupts(self):
        self.send("start", 1, 0)
        self.obs.line("EPIC_CHROME_RESTART", 102)
        self.send("end", 3, 4)
        self.assertEqual(self.ends, [])

    def test_seek_backwards_interrupts(self):
        self.send("start", 1, 0)
        self.send("tick", 2, 2)
        self.send("tick", 3, 1, when=3)
        self.send("end", 4, 4)
        self.assertEqual(self.ends, [])

    def test_non_finite_does_not_pass(self):
        self.send("start", 1, 0)
        self.send("tick", 2, float("nan"), when=2)
        self.send("end", 3, 4)
        self.assertEqual(self.ends, [])


class Media(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = tempfile.TemporaryDirectory()
        cls.fixture_path = Path(cls.fixture.name)
        for name, audio in (("av", True), ("video", False)):
            args = ["ffmpeg", "-nostdin", "-loglevel", "error",
                    "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=25"]
            if audio:
                args += ["-f", "lavfi", "-i", "sine=frequency=500:sample_rate=48000", "-c:a", "aac"]
            args += ["-c:v", "libx264", "-threads", "1", "-g", "25", "-t", "4",
                     "-f", "mpegts", str(cls.fixture_path / f"{name}.ts")]
            subprocess.run(args, check=True)

    @classmethod
    def tearDownClass(cls):
        cls.fixture.cleanup()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.spool = self.root / "spool"
        self.spool.mkdir()
        self.epoch = int(time.time()) - 120
        self.out = self.root / "output.mp4"

    def seg(self, delta, *, media="av", stable=True):
        stamp = datetime.fromtimestamp(self.epoch + delta, timezone.utc).strftime("%Y%m%d-%H%M%S-%z")
        p = self.spool / f"live-{stamp}.ts"
        shutil.copyfile(self.fixture_path / f"{media}.ts", p)
        if stable:
            os.utime(p, (time.time()-60, time.time()-60))
        return p

    def test_waits_on_open_tail_then_cuts_and_verifies_a_v(self):
        self.seg(0)
        self.seg(4, stable=False)
        with self.assertRaises(shadow.Wait):
            shadow.cut(self.spool, self.out, self.epoch+1, self.epoch+6, 5, now=time.time())
        self.assertFalse(self.out.exists())
        self.seg(4)
        self.seg(8, stable=False)
        shadow.cut(self.spool, self.out, self.epoch+1, self.epoch+6, 5, now=time.time())
        shadow.validate(self.out, 5)

    def test_real_gap_rejected(self):
        self.seg(0)
        self.seg(8)
        self.seg(12)
        with self.assertRaisesRegex(shadow.Reject, "gap"):
            shadow.cut(self.spool, self.out, self.epoch+1, self.epoch+9, 8, now=time.time())
        self.assertFalse(self.out.exists())

    def test_missing_audio_rejected(self):
        self.seg(0, media="video")
        self.seg(4, media="video")
        with self.assertRaises(shadow.Reject):
            shadow.cut(self.spool, self.out, self.epoch+1, self.epoch+3, 2, now=time.time())
        self.assertFalse(self.out.exists())

    def test_existing_cut_never_overwritten(self):
        self.seg(0)
        self.seg(4)
        self.out.write_bytes(b"preserve")
        with self.assertRaises(FileExistsError):
            shadow.cut(self.spool, self.out, self.epoch+1, self.epoch+3, 2, now=time.time())
        self.assertEqual(self.out.read_bytes(), b"preserve")

    def saved_restart(self, mode):
        log = self.root / "chrome.log"
        log.touch()
        targets = self.root / "targets.json"
        targets.write_text(json.dumps({T1: 4, T2: 4}))
        out = self.root / "private"
        out.mkdir(mode=0o700)
        ready = out / (T1 + ".mp4")
        missing = out / (T2 + ".mp4")
        self.seg(0)
        self.seg(4)
        size, digest = shadow.cut(self.spool, ready, self.epoch, self.epoch+4, 4, now=time.time())
        shutil.copyfile(ready, missing)
        other_play = "00000000-0000-4000-8000-000000000006"
        with sqlite3.connect(out / "probe.sqlite") as state:
            state.execute("CREATE TABLE ready(track TEXT PRIMARY KEY, play TEXT UNIQUE)")
            state.executemany("INSERT INTO ready VALUES (?, ?)", [(T1, PLAY), (T2, other_play)])
            if mode != "legacy":
                state.execute("ALTER TABLE ready ADD COLUMN size INTEGER")
                state.execute("ALTER TABLE ready ADD COLUMN sha256 TEXT")
                state.execute("UPDATE ready SET size=?, sha256=?", (size, digest))
        if mode == "missing":
            missing.unlink()
        elif mode == "modified":
            with missing.open("r+b") as f:
                first = f.read(1)
                f.seek(0)
                f.write(bytes([first[0] ^ 1]))
        cmd = ["python3", str(Path(shadow.__file__)), "--log", str(log),
               "--spool", str(self.spool), "--output", str(out), "--targets", str(targets),
               "--origin", ORIGIN, "--offset", "0", "--watch-seconds", "1"]
        result = subprocess.run(cmd, text=True, capture_output=True, timeout=8)
        with sqlite3.connect(out / "probe.sqlite") as state:
            self.assertEqual(state.execute("SELECT count(*) FROM ready").fetchone()[0], 2)
        self.assertTrue(ready.is_file())
        return result, missing

    def test_restart_rejects_missing_ready_media(self):
        result, path = self.saved_restart("missing")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("preserve and reconcile", result.stderr)
        self.assertFalse(path.exists())

    def test_restart_rejects_same_size_modified_media(self):
        result, path = self.saved_restart("modified")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("preserve and reconcile", result.stderr)
        self.assertTrue(path.exists())

    def test_restart_accepts_exact_receipts(self):
        result, _ = self.saved_restart("intact")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_restart_rejects_legacy_unbound_receipts(self):
        result, path = self.saved_restart("legacy")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("preserve and reconcile", result.stderr)
        self.assertTrue(path.exists())

    def test_cli_follows_fresh_log_through_real_cut(self):
        self.epoch = int(time.time()) - 1
        for delta in (0, 4, 8, 12):
            self.seg(delta)
        log = self.root / "chrome.log"
        log.write_text(line(T1, PLAY, "start", 1, 0) + line(T1, PLAY, "end", 2, 4))
        targets = self.root / "targets.json"
        targets.write_text(json.dumps({T1: 4}))
        out = self.root / "private"
        proc = subprocess.Popen(["python3", str(Path(shadow.__file__)), "--log", str(log),
                                 "--spool", str(self.spool), "--output", str(out),
                                 "--targets", str(targets), "--origin", ORIGIN,
                                 "--offset", "0", "--watch-seconds", "14"],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(lambda: proc.kill() if proc.poll() is None else None)
        # A different play ID must be recognized only after the watcher attaches.
        for _ in range(40):
            if (out / "probe.sqlite").exists():
                break
            time.sleep(.05)
        time.sleep(.5)
        fresh = "00000000-0000-4000-8000-000000000005"
        with log.open("a") as f:
            f.write(line(T1, fresh, "start", 1, 0)); f.flush()
            time.sleep(2)
            f.write(line(T1, fresh, "tick", 2, 2)); f.flush()
            time.sleep(2)
            f.write(line(T1, fresh, "end", 3, 4))
        stdout, _ = proc.communicate(timeout=16)
        self.assertEqual(proc.returncode, 0, stdout)
        self.assertIn(fresh, stdout)
        self.assertNotIn(PLAY, stdout)
        self.assertIn("NOT UPLOADED", stdout)
        shadow.validate(out / (T1 + ".mp4"), 4)
