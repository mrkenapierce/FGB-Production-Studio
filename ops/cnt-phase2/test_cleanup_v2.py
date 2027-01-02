"""Synthetic-only tests for the CNT cleanup candidate."""
import datetime as dt
import importlib.util
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch, MagicMock
from types import SimpleNamespace
import json

spec = importlib.util.spec_from_file_location("cleanup", Path(__file__).with_name("cnt-buffer-cleanup-v2.py"))
c = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)

def epoch(day, hour, minute=0):
    return dt.datetime.fromisoformat(day).replace(hour=hour, minute=minute, tzinfo=c.CHICAGO).timestamp()

def snapshot(items=(), age=0):
    return {"ok": True, "dependencies": {"complete": True, "snapshotAt": dt.datetime.fromtimestamp(time.time()-age, dt.timezone.utc).isoformat(), "items": list(items), "nextCursor": None}}

class Safety(unittest.TestCase):
    def test_noon_dst_and_boundary(self):
        for d in ("2026-07-01", "2026-12-23"):
            n=epoch(d,12)
            self.assertEqual(c.noon_dates(n-600,n),set())
            self.assertEqual(c.noon_dates(n-10,n+1),{d})
            self.assertEqual(c.noon_dates(n+3599,n+3601),{d})
            self.assertEqual(c.noon_dates(n+3600,n+7200),set())
    def test_old_missing_noon_protected(self):
        d="2026-12-22"; n=epoch(d,12)
        self.assertFalse(c.eligible(n,n+600,n+600,n+86400,False,False,[]))
        self.assertTrue(c.eligible(n,n+600,n+600,n+86400,False,False,[],{d}))
    def test_verified_noon_with_pending_dependency_protected(self):
        d="2026-12-22"; n=epoch(d,12)
        self.assertFalse(c.eligible(n,n+600,n+600,n+86400,False,False,[(n+1,n+2)],{d}))
    def test_three_hour_buffer_including_critical(self):
        n=epoch("2026-12-22",7)
        self.assertFalse(c.eligible(n,n+600,n+600,n+11399,False,False,[]))
        self.assertTrue(c.eligible(n,n+600,n+600,n+11400,False,False,[]))
        self.assertFalse(c.eligible(n,n+600,n+600,n+601,False,False,[],min_age=0))
    def test_unpublished_noon_even_in_emergency(self):
        n=epoch("2026-12-22",12)
        self.assertEqual(c.disk_state(4999),"critical")
        self.assertFalse(c.eligible(n,n+600,n+600,n+86400,False,False,[]))
    def test_thresholds(self):
        self.assertEqual([c.disk_state(x) for x in (4999,5000,9999,10000)],["critical","warning","warning","ok"])
    def test_newest_and_holds(self):
        n=epoch("2026-12-22",7)
        self.assertFalse(c.eligible(n,n+600,n+600,n+86400,True,False,[]))
        self.assertFalse(c.eligible(n,n+600,n+600,n+86400,False,True,[]))
    def test_missing_or_bad_noon_receipt(self):
        for row in ({},{"ok":False,"noonVerifiedDates":["2026-12-22"]},{"ok":True,"noonVerifiedDates":["2026-02-31"]},{"ok":True,"noonVerifiedDates":["12/22/2026"]}):
            self.assertIsNone(c.verified_noon_dates(row))
        self.assertEqual(c.verified_noon_dates({"ok":True,"noonVerifiedDates":["2026-12-22"]}),{"2026-12-22"})
    def test_incomplete_stale_snapshot(self):
        for row in ({},snapshot(age=121),{"ok":True,"dependencies":{"complete":False}},{"ok":True,"dependencies":{**snapshot()["dependencies"],"nextCursor":"more"}}):
            with self.assertRaises((ValueError,KeyError)): c.pending_windows(row)
        self.assertEqual(c.pending_windows(snapshot()),[])
    def test_timezone_required(self):
        with self.assertRaises(ValueError): c.aware_epoch("2026-12-22T12:00:00")
    def test_segment_id(self):
        self.assertEqual(c.segment_id("live-20261222-120000--0600.ts"),"20261222T120000-0600")
        self.assertIsNone(c.segment_id("live-unknown.ts"))
    def test_file_identity_ignores_atime_not_write(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"file";p.write_bytes(b"abc")
            a=p.stat()
            # Actually update atime via read if the filesystem allows it.
            p.read_bytes()
            self.assertEqual(c.file_identity(a),c.file_identity(p.stat()))
            p.write_bytes(b"xyz")
            self.assertNotEqual(c.file_identity(a),c.file_identity(p.stat()))
    def test_mtime_conservative_overlap(self):
        d="2026-12-22"; n=epoch(d,12)
        self.assertFalse(c.eligible(n-601,n-1,n+1,n+86400,False,False,[]))
    def test_real_media_end_used(self):
        n=epoch("2026-12-22",8)
        self.assertFalse(c.eligible(n,n+600,n,n+10800,False,False,[]))

    def test_run_only_unprotected_old_media_and_no_dry_run_deletion(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            rolling=root/"rolling"; rolling.mkdir()
            state=root/"state"; state.mkdir()
            (state/"retention.lock").touch()
            (state/"dependencies").mkdir()
            now=time.time()
            # Use a day well in the past; create synthetic files only.
            day=dt.datetime.fromtimestamp(now,c.CHICAGO).date()-dt.timedelta(days=2)
            date=day.isoformat()
            def file(hour, minute=0):
                start=dt.datetime.combine(day,dt.time(hour,minute),c.CHICAGO)
                f=rolling/("live-"+start.strftime("%Y%m%d-%H%M%S-%z")+".ts")
                f.write_bytes(b"synthetic")
                os.utime(f,(start.timestamp()+600,start.timestamp()+600))
                return f,start.timestamp()
            ordinary,_=file(6)
            unpublished,_=file(12)
            held,_=file(7)
            dependency,dep_start=file(8)
            newest,_=file(15)
            bad=rolling/"live-invalid.ts";bad.write_bytes(b"synthetic")
            (state/"dependencies"/"episode-pending.json").write_text(json.dumps({"channel":"cnt","status":"pending","start":dep_start,"end":dep_start+600}))
            (state/"episode_hold").write_text(held.name)
            (state/"daily_hold").touch()
            def start_epoch(name):
                try: return dt.datetime.strptime(Path(name).stem,"live-%Y%m%d-%H%M%S-%z").timestamp()
                except ValueError: return None
            def signed_post(url,ch,environ,body):
                return snapshot() if json.loads(body)["action"]=="episode_jobs" else {"ok":True,"noonVerifiedDates":[]}
            legacy=SimpleNamespace(start_epoch=start_epoch,signed_post=signed_post,read_holds=lambda *a:({held.name},True))
            with patch.object(c,"ROOT",root), patch.object(c.importlib.util,"module_from_spec",return_value=legacy), patch.object(c.importlib.util,"spec_from_file_location",return_value=SimpleNamespace(loader=SimpleNamespace(exec_module=lambda _:None))), patch.object(c.subprocess,"run"), patch.object(c.subprocess,"check_output",return_value=b"600"), patch.dict(os.environ,{"CNT_ARCHIVE_URL":"https://example.invalid"}):
                self.assertEqual(c.run(False,3),0)
                self.assertTrue(ordinary.exists())
                self.assertEqual(c.run(True,3),0)
                self.assertFalse(ordinary.exists())
                for f in (unpublished,held,dependency,newest,bad): self.assertTrue(f.exists(),f.name)
                status=json.loads((state/"cleanup-status.json").read_text())
                self.assertEqual(status["deleted_count"],1)

if __name__=="__main__":
    unittest.main(verbosity=2)
