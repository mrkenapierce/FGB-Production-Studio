import json
import tempfile
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

import noon_assemble as a
import preserve
from patch_daily import patch as patch_worker

class AssembleTests(unittest.TestCase):
    def test_actual_off_grid_shape(self):
        paths = [Path(f'{i}.ts') for i in range(7)]
        spans = [(x,x+600,p) for x,p in zip(range(-599,3002,600),paths)]
        pieces = a.plan(spans,0,3600)
        self.assertEqual(len(pieces),7)
        self.assertEqual((pieces[0].seek,pieces[0].length,pieces[-1].length),(599,1,599))
        self.assertEqual(sum(p.length for p in pieces),3600)
    def test_duplicate_overlap_trimmed_once(self):
        p=a.plan([(-10,601,Path('a')),(600,1200,Path('b'))],0,1200)
        self.assertEqual([(x.seek,x.length) for x in p],[(10,601),(1,599)])
    def test_missing_source_fails(self):
        for spans in [[(1,600,Path('a'))],[(0,599,Path('a')),(600,1200,Path('b'))]]:
            with self.subTest(spans=spans),self.assertRaises(a.Incomplete):
                a.plan(spans,0,1200)

    def test_failed_render_keeps_sources_and_does_not_create_receipt(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'source.ts'
            p.write_bytes(b'untouched')
            target=Path(d)/'out.ts'
            with patch('noon_assemble.subprocess.run',side_effect=subprocess.CalledProcessError(1,'test')):
                with self.assertRaises(subprocess.CalledProcessError):
                    a.assemble([a.Piece(p,0,1)],target,1,preserve.probe,min_headroom=0)
            self.assertEqual(p.read_bytes(),b'untouched')
            self.assertEqual(list(Path(d).iterdir()),[p])

    def test_worker_patch_preserves_error_and_other_jobs(self):
        source = """import sys
for folder in []:
    expected=[folder/("live-"+str(i)) for i in range(6)]
    if not all(f.is_file() for f in expected):
        continue
    try:
        call("3600")
        part.replace(target)
    except Exception as e:
        fail(e)
for other in []:
    publish(other)
"""
        edited=patch_worker(source)
        self.assertIn('noon_assemble.from_worker',edited)
        self.assertIn('fail(e)',edited)
        self.assertIn('publish(other)',edited)
        self.assertNotIn('expected=',edited)
        with self.assertRaises(ValueError):
            patch_worker(edited)

    def test_actual_3600_second_off_grid_output(self):
        with tempfile.TemporaryDirectory() as d:
            d=Path(d)
            p=d/'source.ts'
            subprocess.run(['ffmpeg','-nostdin','-loglevel','error','-f','lavfi','-i','testsrc2=size=96x64:rate=2',
                            '-f','lavfi','-i','sine=sample_rate=16000','-t','600','-c:v','libx264',
                            '-preset','ultrafast','-g','2','-c:a','aac','-f','mpegts',str(p)],check=True)
            target=d/'ready.ts'
            spans=[(x,x+600,p) for x in range(-599,3002,600)]
            pieces=a.plan(spans,0,3600)
            def verify(path):
                data=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_entries','format=duration:stream=codec_type','-of','json',str(path)]))
                self.assertTrue({'audio','video'} <= {s['codec_type'] for s in data['streams']})
                return float(data['format']['duration'])
            a.assemble(pieces,target,3600,verify,timeout=180,min_headroom=0)
            self.assertAlmostEqual(verify(target),3600,delta=1.0)
            subprocess.run(['ffmpeg','-nostdin','-v','error','-xerror','-threads','1','-i',str(target),'-f','null','-'],check=True)
            with self.assertRaises(FileExistsError):
                a.assemble(pieces,target,3600,preserve.probe,min_headroom=0)

if __name__=='__main__':
    unittest.main()
