import datetime as dt
import errno
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import preserve

class PreservationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)/'rolling'
        self.root.mkdir()
        self.hold = Path(tmp.name)/'hold'
        self.date = dt.date(2026,12,7)
        self.start = preserve.noon(self.date)[0]
        self.now = dt.datetime.fromtimestamp(self.start+4200,dt.timezone.utc)
        self.measures = {}
    def add(self, offset, duration=600, mtime=None):
        stamp = dt.datetime.fromtimestamp(self.start+offset,preserve.CHICAGO)
        p = self.root/f'live-{stamp:%Y%m%d-%H%M%S-%z}.ts'
        p.write_bytes(b'synthetic av' * 300)
        os.utime(p, (self.start+offset,self.start+offset if mtime is None else mtime))
        self.measures[p.name] = duration
        return p
    def run_preserve(self, dry=False):
        return preserve.inspect(self.root,self.hold,self.now,self.date,dry_run=dry,measure=lambda p:self.measures[p.name])
    def complete_sequence(self):
        return [self.add(t) for t in [-599,1,601,1201,1801,2401,3001,3601]]
    def test_actual_one_second_offset_and_edge_segments(self):
        sources = self.complete_sequence()
        out = self.run_preserve()
        self.assertEqual(out['ranges'], [[0,3600]])
        self.assertTrue(out['complete'])
        self.assertEqual(out['new_overlap'],7)
        for src in sources[:-1]:
            target = self.hold/self.date.isoformat()/src.name
            self.assertTrue(src.samefile(target))
    def test_dry_run_no_writes(self):
        self.complete_sequence()
        self.assertTrue(self.run_preserve(dry=True)['complete'])
        self.assertFalse(self.hold.exists())
    def test_restart_revalidates_and_does_not_duplicate(self):
        items = self.complete_sequence()
        self.run_preserve()
        items[0].unlink()
        status = self.run_preserve()
        self.assertEqual((status['existing_hold'],status['new_overlap']), (7,0))
        self.assertTrue(status['complete'])
    def test_current_tail_not_copied(self):
        before = self.add(-599)
        current = self.add(1)
        out = self.run_preserve()
        self.assertEqual(out['awaiting_close'],1)
        self.assertTrue((self.hold/self.date.isoformat()/before.name).exists())
        self.assertFalse((self.hold/self.date.isoformat()/current.name).exists())
    def test_missing_interior_coverage_fails_after_grace(self):
        self.now=dt.datetime.fromtimestamp(self.start+5000,dt.timezone.utc)
        for t in [-599,1,601,1801,2401,3001,3601]:
            self.add(t)
        out = self.run_preserve()
        self.assertFalse(out['complete'])
        self.assertIn('No complete closed',out['errors'][0])
    def test_early_partial_reports_awaiting(self):
        self.now=dt.datetime.fromtimestamp(self.start+800,dt.timezone.utc)
        self.add(1)
        self.add(601)
        out=self.run_preserve()
        self.assertFalse(out['complete'])
        self.assertEqual(out['errors'],[])
    def test_active_recent_segment_is_not_copied_even_with_successor(self):
        recent=self.add(2401,mtime=self.now.timestamp())
        self.add(3001)
        out=self.run_preserve()
        self.assertEqual(out['awaiting_close'],2)
        self.assertFalse((self.hold/self.date.isoformat()/recent.name).exists())
    def test_cross_device_protects_and_keeps_after_source_unlink(self):
        src=self.add(1)
        self.add(601)
        with patch('preserve.os.link',side_effect=OSError(errno.EXDEV,'cross device')),patch('preserve.MIN_FREE_BYTES',0):
            self.assertEqual(self.run_preserve()['errors'],[])
        copy=self.hold/self.date.isoformat()/src.name
        self.assertTrue(copy.exists())
        self.assertFalse(src.samefile(copy))
        src.unlink()
        self.assertTrue(copy.read_bytes())
    def test_existing_bad_file_not_overwritten(self):
        src=self.add(1)
        self.add(601)
        out=self.hold/self.date.isoformat()/src.name
        out.parent.mkdir(parents=True)
        out.write_bytes(b'bad')
        def measure(p):
            if p.read_bytes()==b'bad':
                raise ValueError('invalid')
            return 600
        r=preserve.inspect(self.root,self.hold,self.now,self.date,measure=measure)
        self.assertEqual(out.read_bytes(),b'bad')
        self.assertTrue(r['errors'])
    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'),'ffmpeg required')
    def test_actual_transport_stream_and_silent_rejection(self):
        for t, av in [(1,True),(601,False)]:
            p=self.add(t)
            cmd=['ffmpeg','-nostdin','-loglevel','error','-y','-f','lavfi','-i','testsrc2=size=160x90:rate=10']
            if av:
                cmd+=['-f','lavfi','-i','sine=frequency=440:sample_rate=44100']
            subprocess.run(cmd+['-t','1.8','-c:v','mpeg2video','-c:a','mp2','-f','mpegts',str(p)],check=True)
            if av:
                self.assertGreater(preserve.probe(p),1)
            else:
                with self.assertRaisesRegex(ValueError,'audio'):
                    preserve.probe(p)
    def test_chicago_daylight_saving(self):
        summer=dt.date(2026,7,1)
        self.assertEqual(dt.datetime.fromtimestamp(preserve.noon(summer)[0],dt.timezone.utc).hour,17)
        self.assertEqual(dt.datetime.fromtimestamp(self.start,dt.timezone.utc).hour,18)

if __name__ == '__main__':
    unittest.main()
