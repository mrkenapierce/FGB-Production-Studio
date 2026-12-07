import tempfile, unittest
from pathlib import Path
from unittest.mock import patch
import private_upload as u

class PrivateRecoveryTests(unittest.TestCase):
    def test_restrict_upload_session_origin(self):
        valid='https://www.googleapis.com/upload/youtube/v3/videos?upload_id=test'
        self.assertTrue(u.session_url(valid))
        for v in [valid.replace('https','http'),valid.replace('www.googleapis.com','other.example'),valid.replace('www.','bad@www.'),valid.replace('/upload/','/v1/'),valid+'#fragment']:
            self.assertFalse(u.session_url(v))
    def test_offsets_fail_closed(self):
        self.assertEqual(u.offset_of({'Range':'bytes=0-19'},100,10),20)
        with self.assertRaises(RuntimeError): u.offset_of({'Range':'bytes=0-19'},100,21)
        with self.assertRaises(RuntimeError): u.offset_of({'Range':'bytes=0-100'},100,0)
    def test_private_status_not_public_or_other_channel(self):
        for channel,privacy in [(u.TARGET,'public'),('wrong','private')]:
            with patch.object(u,'youtube',return_value={'items':[{'id':'ABCDEFGHIJK','snippet':{'channelId':channel},'status':{'privacyStatus':privacy}}]}):
                with self.assertRaises(RuntimeError):u.verify({},'ABCDEFGHIJK')
    def test_duplicate_scan_fails_closed(self):
        with patch.object(u,'youtube',return_value={'items':[{'snippet':{'title':'Match','resourceId':{'videoId':'ABCDEFGHIJK'}}}]}):
            with self.assertRaisesRegex(RuntimeError,'already present'):u.scan({},'playlist','match')
    def test_ambiguous_receipt_never_initiates(self):
        with tempfile.TemporaryDirectory() as root:
            root=Path(root); p=root/'A.private-receipt.json'
            p.write_text('{"sha256":"v","initiating":true}')
            with patch.object(u,'READY',root),patch.object(u,'check_source',return_value=(root/'A.mp4',{'sha256':'v','bytes':100})),patch.object(u,'local_run',return_value=(('job','owner'),'title','desc')),patch.object(u,'authorize',return_value={}),patch.object(u,'identity',return_value='playlist'),patch.object(u,'request') as request:
                with self.assertRaisesRegex(RuntimeError,'ambiguous'):u.upload('A',b'safe')
                request.assert_not_called()
    def test_upload_only_private_records_only_one_remote_video(self):
        with tempfile.TemporaryDirectory() as root:
            root=Path(root); p=root/'A.mp4';p.write_bytes(b'synthetic')
            vid='ABCDEFGHIJK'; path='https://www.googleapis.com/upload/youtube/v3/videos?upload_id=fake'
            calls=[]
            def remote(url,method='GET',headers=None,data=None,timeout=0):
                calls.append(method)
                if method=='POST':
                    self.assertEqual(u.parse(data)['status']['privacyStatus'],'private')
                    self.assertIn('notifySubscribers=false',url)
                    return 200,{'Location':path},b''
                if data==b'':return 308,{},b''
                self.assertEqual(b''.join(data),b'synthetic')
                return 201,{},u.encode({'id':vid})
            with patch.object(u,'READY',root),patch.object(u,'check_source',return_value=(p,{'sha256':'v','bytes':9})),patch.object(u,'local_run',return_value=(('job','owner'),'title','desc')),patch.object(u,'authorize',return_value={}),patch.object(u,'identity',return_value='playlist'),patch.object(u,'scan'),patch.object(u,'verify',return_value=('PT1M','processing','uploaded')),patch.object(u,'request',side_effect=remote):
                u.upload('A',b'safe')
                u.upload('A',b'safe')
            self.assertEqual(calls,['POST','PUT','PUT'])
            self.assertEqual(u.parse((root/'A.private-receipt.json').read_bytes())['videoId'],vid)

if __name__=='__main__': unittest.main()
