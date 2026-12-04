import datetime as dt
import errno
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import preserve

class PreservationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)/'rolling'
        self.root.mkdir()
        self.hold = Path(self.temp.name)/'hold'
        self.file = self.root/'live-20261204-120000--0600.ts'
        self.file.write_bytes(b'video' * 1000)
        self.dest = self.hold/'2026-12-04'/self.file.name
        self.now = dt.datetime(2026,12,4,13,0,tzinfo=preserve.CHICAGO)
    def test_hardlink(self):
        self.assertEqual(preserve.preserve(self.root,self.hold,self.now),[])
        self.assertEqual(self.file.stat().st_ino,self.dest.stat().st_ino)
    def test_cross_device_and_retry(self):
        with patch('preserve.os.link',side_effect=OSError(errno.EXDEV,'cross device')):
            self.assertEqual(preserve.preserve(self.root,self.hold,self.now),[])
            self.assertEqual(self.file.read_bytes(),self.dest.read_bytes())
            self.assertEqual(preserve.preserve(self.root,self.hold,self.now),[])
            self.assertNotEqual(self.file.stat().st_ino,self.dest.stat().st_ino)
        self.file.unlink()
        self.assertEqual(self.dest.read_bytes(),b'video'*1000)
    def test_incomplete_segment(self):
        self.assertEqual(preserve.preserve(self.root,self.hold,self.now.replace(hour=12,minute=5)),[])
        self.assertFalse(self.dest.exists())
    def test_copy_failure(self):
        with patch('preserve.os.link',side_effect=OSError(errno.EXDEV,'cross device')), patch('preserve.shutil.copyfileobj',side_effect=OSError(errno.ENOSPC,'disk full')):
            self.assertEqual(len(preserve.preserve(self.root,self.hold,self.now)),1)
        self.assertFalse(self.dest.exists())
        self.assertEqual(list(self.dest.parent.iterdir()),[])
    def test_existing_size_mismatch(self):
        self.dest.parent.mkdir(parents=True)
        self.dest.write_bytes(b'bad')
        self.assertEqual(len(preserve.preserve(self.root,self.hold,self.now)),1)
        self.assertEqual(self.dest.read_bytes(),b'bad')

if __name__ == '__main__':
    unittest.main()
