import json
import os
import subprocess
import tempfile
import time
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import prepare
from screening import Session
from test_host import request


class Quality(unittest.TestCase):
    def test_skip_duplicate_preserves_current_audio(self):
        src=Path('test-media/sample.mp4')
        s=Session('Clip',src,'https://example.invalid')
        s.token='active'
        prep=s.library.prep
        prep.keys[src]=Path('cache.mp4')
        path=prep.variant_path(src,'audio')
        job=prep.variants[path]=dict(quality='audio')
        prep.pending=[('Clip',src)]
        self.assertTrue(prep.remove_pending(0,prep.pending_id,s))
        self.assertIs(prep.variants[path],job)
        self.assertFalse(job.get('cancelled'))
        prep.stop_variants()
        self.assertTrue(job['cancelled'])

    def test_video_during_audio(self):
        with tempfile.TemporaryDirectory() as tmp:
            prep=prepare.Preparation()
            src=Path(tmp)/'movie.mp4'
            prep.keys[src]=Path(tmp)/'cache.mp4'
            audio=threading.Event()
            video={q:threading.Event() for q in ('480','720')}
            release=threading.Event()
            def encode(*args):
                args[2]['percent']=38
                args[2]['performance']={'speed':2.5}
                audio.set()
                release.wait(5)
            def dispatch(*args):
                video[args[2]['quality']].set()
                release.wait(5)
            with patch.object(prepare,'convert',encode), patch.object(prepare,'dispatch',side_effect=dispatch) as calls:
                try:
                    prep.request_variant(src,'audio','Demo')
                    self.assertTrue(audio.wait(2))
                    job=prep.status()['quality_jobs'][0]
                    self.assertEqual((job['title'],job['percent'],job['quality']),('Demo',38,'audio'))
                    self.assertEqual(job['performance']['speed'],2.5)
                    self.assertGreaterEqual(job['elapsed'],0)
                    prep.request_variant(src,'480')
                    self.assertTrue(video['480'].wait(2))
                    prep.request_variant(src,'720')
                    self.assertTrue(video['720'].wait(2))
                    prep.request_variant(src,'720')
                    self.assertEqual(calls.call_count,2)
                finally:
                    prep.stop_variants()
                    release.set()
                with prep.variant_locks['480'], prep.variant_locks['720'], prep.variant_locks['audio']:
                    pass

    @patch.dict(os.environ, BOOTH_WORKERS='', BOOTH_VAAPI='', WORKER_IP='')
    def test_party_variants(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            source=root/'source.mp4'
            subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=blue:size=3840x2160:rate=2',
                '-f','lavfi','-i','sine=frequency=440','-t','3','-c:v','libx264','-preset','ultrafast',
                '-c:a','aac',str(source)],check=True)
            s=Session('Demo',source,'https://example.invalid')
            prep=s.library.prep
            prep.cache=root
            prep.keys,_=prep.lookup(s.catalog)
            self.assertEqual(prep.resolve(source),source)
            self.assertEqual(s.command('stream','Demo',party=True)[0],200)
            base='/'+s.token+'/'
            rev=str(s.media_revision)
            def ready(q):
                for _ in range(200):
                    status=prep.variant_status(source).get(q)
                    if status in ('ready','failed'):
                        break
                    time.sleep(.1)
                self.assertEqual(status,'ready')
                return prep.variant_path(source,q)
            def streams(path):
                return json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams',
                    '-of','json',str(path)]))['streams']
            audio=ready('audio')
            tracks=streams(audio)
            self.assertEqual(len(tracks),1)
            self.assertEqual(tracks[0]['codec_name'],'aac')
            self.assertLess(abs(int(tracks[0]['bit_rate'])-96000),12000)
            self.assertEqual(request(s,base+'movie.mp4?v='+rev+'&q=audio&g='+'a'*24,
                byte_range='0-15'),(206,audio.read_bytes()[:16]))
            self.assertNotIn('720',prep.variant_status(source))
            self.assertEqual(request(s,base+'quality/'+rev+'/720','POST')[0],404)
            for q,h in [('720',720),('480',480)]:
                url=base+'quality/'+rev+'/'+q
                for _ in range(2):
                    self.assertEqual(request(s,url,'POST',quality=True)[0],202)
                self.assertEqual(streams(ready(q))[0]['height'],h)
            high=root/'encoded.mp4'
            prepare.convert(source,high,{},(0,False,True))
            self.assertEqual(streams(high)[0]['height'],1080)
            self.assertEqual(s.path,source)
            s.command('stop')

    def test_worker_reservations(self):
        import workers
        from concurrent.futures import ThreadPoolExecutor
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,BOOTH_WORKERS=tmp,WORKER_IP=''):
            root=Path(tmp).resolve()
            src=root/'src.mp4'
            src.touch()
            def beacon(key,busy):
                workers.publish(root/(key*32+'.mac'),dict(name=key,busy=busy,roots=['movies'],renditions=True))
            beacon('a',False)
            beacon('b',True)
            jobs=[dict(quality=q) for q in ('720','480')]
            def wait_for(condition):
                for _ in range(80):
                    if condition():
                        return
                    time.sleep(.05)
                self.fail('Worker assignment timeout')
            with ThreadPoolExecutor(2) as pool:
                try:
                    first=pool.submit(workers.request,src,root/'720.mp4',jobs[0],root)
                    wait_for(lambda:jobs[0].get('assigned')=='a')
                    second=pool.submit(workers.request,src,root/'480.mp4',jobs[1],root)
                    wait_for(lambda:jobs[1].get('mode')=='Waiting for worker')
                    self.assertEqual(len(list(root.glob('*/request.json'))),1)
                    beacon('b',False)
                    wait_for(lambda:jobs[1].get('assigned')=='b')
                    self.assertEqual(len(list(root.glob('*/request.json'))),2)
                finally:
                    for job in jobs:
                        job['cancelled']=True
                for task in (first,second):
                    with self.assertRaises(InterruptedError):
                        task.result(timeout=4)
            self.assertFalse(workers._reservations)
