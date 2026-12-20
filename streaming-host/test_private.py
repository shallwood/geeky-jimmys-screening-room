import json
import threading
import prepare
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

    def test_private_preserves_parked_queue(self):
        s,p=self.s,self.p
        s.token='active'
        s.queue=[('First',self.src,300),('Second',self.src,300)]
        p.pending=[('Third',self.src)]
        self.create()
        with s.lock:
            p.start_queue(s)
            original=p.worker
            self.manager.tick()
            self.assertIn('job',next(iter(self.manager.live.values())))
        try:
            self.wait()
            self.assertTrue(original.is_alive())
            self.assertIs(p.worker,original)
            self.assertEqual([x[0] for x in s.queue],['First','Second'])
            self.assertEqual(p.pending,[('Third',self.src)])
            self.assertEqual(p.job['mode'],'Waiting for next slot')
        finally:
            with s.lock:
                p.cancel()
            p.worker.join(2)

    def exercise_concurrency(self,private_first,same=False,cancel=False,idle=False):
        s,p=self.s,self.p
        other=self.src if same else p.cache/'Episode.mkv'
        if not same:
            other.touch()
            s.catalog['Episode']=other
            s.library.records.append(dict(title='Episode'))
            p.keys,_=p.lookup(s.catalog)
            p.variant_path(other,'audio').touch()
        if idle:
            episode2=p.cache/'Second.mkv'
            episode2.touch()
            s.catalog['Second']=episode2
            s.library.records.append(dict(title='Second'))
            p.keys,_=p.lookup(s.catalog)
            p.variant_path(episode2,'audio').touch()
        else:
            s.token=s.host_key='room'
            s.duration=300
        started={src:threading.Event() for src in s.catalog.values()}
        release=threading.Event()
        first=self.src if private_first else other
        def worker(src,dest,job,mode):
            job.update(assigned='MacBook' if src==first else 'Mini',percent=20)
            prepare.workers.release_priority(job)
            started[src].set()
            if src==first:
                release.wait(8)
            dest.touch()
            return True
        def private():
            self.assertEqual(self.create()[0],200)
            with s.lock:
                self.manager.tick()
        def room():
            with s.lock:
                indices=[1,2] if idle else [0 if same else 1]
                self.assertEqual(p.select(s,indices,idle)[0],200)
        with patch.object(prepare.workers,'pool',return_value=p.cache), patch.object(
                prepare.workers,'request',side_effect=worker) as requests, patch.object(
                prepare,'inspect',return_value=(0,False,True)), patch.object(
                prepare.engine,'duration',return_value=300), patch.object(
                s.metadata,'prepare'), patch.object(s.captions,'prepare'), patch.object(s.monitor,'view',return_value={}):
            try:
                (private if private_first else room)()
                self.assertTrue(started[first].wait(2))
                (room if private_first else private)()
                if same:
                    for _ in range(100):
                        if p.job.get('mode')=='Waiting for shared conversion':
                            break
                        time.sleep(.01)
                    self.assertEqual(p.job['mode'],'Waiting for shared conversion')
                    if cancel:
                        with s.lock:
                            p.cancel()
                        p.worker.join(2)
                        self.assertFalse(p.worker.is_alive())
                        self.assertTrue(p.private_jobs[self.src]['busy'])
                elif private_first:
                    self.assertTrue(started[other].wait(2))
                    p.worker.join(2)
                    if idle:
                        self.assertEqual((s.state,s.title),('playing','Episode'))
                        self.assertEqual(s.queue,[('Second',p.keys[episode2],300)])
                    else:
                        self.assertEqual(s.queue,[('Episode',p.keys[other],300)])
                    self.assertEqual(p.status()['private_jobs'][0]['assigned'],'MacBook')
                else:
                    self.assertTrue(started[self.src].wait(2))
                    self.wait()
                    self.assertTrue(p.job['busy'])
                    self.assertFalse(s.queue)
            finally:
                release.set()
            self.wait()
            p.worker.join(2)
            self.assertFalse(p.worker.is_alive())
            self.assertEqual(requests.call_count,len(s.catalog))
            expected='Second' if idle else 'Clip' if same else 'Episode'
            self.assertEqual([t for t,_,_ in s.queue],[] if cancel else [expected])
            if idle:
                s.command('stop')
            self.assertFalse(p.pending)

    def test_series_starts_while_private_is_converting(self):
        self.exercise_concurrency(True,idle=True)

    def test_room_during_private(self):
        self.exercise_concurrency(True)

    def test_private_during_room(self):
        self.exercise_concurrency(False)

    def test_shared_conversion(self):
        self.exercise_concurrency(True,same=True)

    def test_cancel_room_during_shared_conversion(self):
        self.exercise_concurrency(True,same=True,cancel=True)

    def test_quiet_cache_label(self):
        self.create(quiet=True)
        item=self.wait()[0]
        low=self.p.variant_path(self.src,'480')
        low.write_bytes(b'video')
        low.with_suffix('.mp4.lock').touch()
        def flags():
            return {r['quality']:r['quiet_session'] for r in booth.cache_inventory(self.s)[1]['items']}
        self.assertEqual(flags(),{'480':True,'audio':False})
        booth.dispatch(self.s,dict(action='private-end',id=item['id']))
        self.assertFalse(flags()['480'])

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
