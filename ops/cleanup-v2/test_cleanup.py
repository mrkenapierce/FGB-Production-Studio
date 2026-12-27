import unittest,tempfile,os,datetime
from pathlib import Path
import cleanup as c
class Safety(unittest.TestCase):
 def test_read(self):
    with tempfile.TemporaryDirectory() as d:
        p=Path(d)/'clip'
        p.write_bytes(b'a')
        os.utime(p,(1,2))
        before=p.stat()
        p.read_bytes()
        self.assertNotEqual(before,p.stat())
        self.assertEqual(c.identity(before),c.identity(p.stat()))
        p.write_bytes(b'b')
        self.assertNotEqual(c.identity(before),c.identity(p.stat()))
 def test_holds(self):
    for newest,held,windows in [(True,False,[]),(False,True,[]),(False,False,[(599,700)])]:
        self.assertFalse(c.eligible(0,600,600,20000,newest,held,windows))
    self.assertTrue(c.eligible(0,600,600,20000,False,False,[]))
    self.assertFalse(c.eligible(0,600,600,10000,False,False,[]))
 def test_noon(self):
    for month in (1,7):
        t=datetime.datetime(2026,month,1,12,tzinfo=c.ZoneInfo('America/Chicago')).timestamp()
        self.assertTrue(c.noon(t-1,t+1))
        self.assertFalse(c.noon(t+3600,t+4200))
 def test_incomplete(self):
    with self.assertRaises(ValueError): c.pending_windows({})
 def test_isolated_rollout(self):
    from unittest.mock import patch,Mock
    from contextlib import redirect_stdout
    import io,time
    with tempfile.TemporaryDirectory() as d:
        root=Path(d)
        state=root/'state'
        (state/'dependencies').mkdir(parents=True)
        (state/'retention.lock').touch()
        scan=root/'rolling'
        scan.mkdir()
        now=datetime.datetime.now(c.ZoneInfo('America/Chicago')).replace(hour=5,minute=0).timestamp()-172800
        for i in range(3):
            p=scan/f'live-{i}.ts'
            p.touch()
            os.utime(p,(now,now))
        legacy=Mock()
        legacy.start_epoch.side_effect=lambda name:now+int(name[5])*600
        legacy.read_holds.return_value=({'live-1.ts'},True)
        legacy.signed_post.return_value=dict(ok=True,dependencies=dict(complete=True,items=[],snapshotAt=datetime.datetime.now(datetime.timezone.utc).isoformat()))
        with patch.object(c,'ROOT',root),patch.object(c.importlib.util,'spec_from_file_location',return_value=Mock()),patch.object(c.importlib.util,'module_from_spec',return_value=legacy),patch.dict(os.environ,CNT_ARCHIVE_URL='fixture'),patch.object(c.subprocess,'run'),patch.object(c.subprocess,'check_output',return_value=b'600'),redirect_stdout(io.StringIO()):
            self.assertEqual(c.run(False,24),0)
            self.assertEqual(len(list(scan.iterdir())),3)
            self.assertEqual(c.run(True,24),0)
            self.assertEqual(sorted(p.name for p in scan.iterdir()),['live-1.ts','live-2.ts'])
