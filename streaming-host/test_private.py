import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch, Mock

import booth
from screening import Session
from test_host import request


class PrivateTests(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env=patch.dict(os.environ,BOOTH_CACHE=temp.name,BOOTH_MEDIA_CACHE=temp.name)
        env.start()
        self.addCleanup(env.stop)
        self.src=Path('test-media/sample.mp4').resolve()
        self.load()

    def load(self):
        s=self.s=Session('Clip',self.src,'https://example.invalid')
        self.p=s.library.prep
        self.p.keys,self.p.ready=self.p.lookup(s.catalog)
        s.library.records=[dict(title='Clip')]
        self.audio=self.p.variant_path(self.src,'audio')
        self.audio.write_bytes(b'audio')
        self.manager=s.private

    def create(self,**kwargs):
        return booth.dispatch(self.s,dict(action='private-create',version=self.s.library.version,title='Clip',**kwargs))

    def wait(self):
        for _ in range(200):
            with self.s.lock:
                self.manager.tick()
                items=self.manager.manage(dict(action='private-list'))[1]['items']
                if all('url' in item for item in items):
                    return items
            time.sleep(.03)
        self.fail([item['status'] for item in items])

    def test_private(self):
        self.assertEqual(self.create(email='bad')[0],400)
        self.assertNotIn('url',self.create(quiet=True)[1]['items'][0])
        self.create()
        self.assertEqual(self.create()[0],409)
        one,two=self.wait()
        url=one['url'].split('.invalid')[1][:-5]
        def status():
            return json.loads(request(self.s,url+'status')[1])
        self.assertTrue(status()['quiet'])
        self.assertEqual(request(self.s,url+'watch')[0],200)
        self.assertEqual(request(self.s,url+'movie.mp4?q=audio')[1],b'audio')
        self.assertEqual(request(self.s,url+'movie.mp4',byte_range='0-1')[0],206)
        self.assertEqual(request(self.s,url+'queue','POST')[0],404)
        self.assertEqual(request(self.s,url+'status','POST')[0],404)
        self.assertEqual(request(self.s,url+'movie.mp4?q=unknown')[0],404)
        self.assertEqual(request(self.s,url+'progress','POST')[0],404)
        h=Mock(path=url+'progress',command='POST',headers={'X-Screening':'1','X-Playback':'Paused',
                'X-Video-Height':'180','X-Position':'42'})
        self.manager.serve(h,b'')
        h.reply.assert_called_once_with(204)
        self.assertEqual(status()['position'],42)
        self.assertEqual(self.manager.rows[two['id']]['position'],0)
        self.s.command('end-session')
        self.assertEqual(status()['position'],42)
        self.load()
        self.wait()
        self.assertEqual(status()['position'],42)
        self.manager.rows[one['id']]['expires']=0
        self.manager.tick()
        self.assertEqual(request(self.s,url+'watch')[0],404)
        self.assertIn(self.src,self.p.private_sources)
        booth.dispatch(self.s,dict(action='private-end',id=two['id']))
        self.assertFalse(self.p.private_sources)
        self.assertTrue(self.src.exists())

    @patch('private_screenings.invite',return_value='Accepted')
    def test_mail(self,send):
        self.create(email='test@example.invalid')
        send.assert_not_called()
        item=self.wait()[0]
        for _ in range(50):
            if send.called:
                break
            time.sleep(.01)
        send.assert_called_once_with('test@example.invalid',item['url'])
        self.load()
        self.wait()
        send.assert_called_once()

    @patch('private_screenings.invite')
    def test_failure(self,send):
        self.create(email='test@example.invalid')
        self.p.keys.clear()
        self.manager.tick()
        item=self.manager.manage(dict(action='private-list'))[1]['items'][0]
        self.assertIn('unavailable',item['status'])
        self.assertNotIn('url',item)
        send.assert_not_called()

    @patch('private_screenings.http.client.HTTPSConnection')
    def test_mailjet_request(self,https):
        import private_screenings
        response=https.return_value.getresponse.return_value
        response.status=200
        response.read.return_value=b'{"Messages":[{"Status":"success"}]}'
        with patch.dict(os.environ,MAILJET_API_KEY='example',MAILJET_SECRET_KEY='test',
                        MAILJET_FROM_EMAIL='sender@example.invalid'):
            result=private_screenings.invite('test@example.invalid','https://example.invalid/watch')
        self.assertIn('accepted',result)
        method,route,body,headers=https.return_value.request.call_args.args
        self.assertEqual((method,route),('POST','/v3.1/send'))
        self.assertIn('https://example.invalid/watch',json.loads(body)['Messages'][0]['TextPart'])
        self.assertTrue(headers['Authorization'].startswith('Basic '))

    def test_low_copy_protection(self):
        self.create()
        item=self.wait()[0]
        low=self.p.variant_path(self.src,'480')
        low.write_bytes(b'low')
        self.assertEqual(self.p.finish_low_copies(self.src),0)
        self.assertTrue(low.is_file())
        booth.dispatch(self.s,dict(action='private-end',id=item['id']))
        self.assertFalse(low.exists())
        self.assertTrue(self.audio.exists())
