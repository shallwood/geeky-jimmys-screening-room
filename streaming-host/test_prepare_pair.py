import threading
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import prepare
from screening import Session


class Pair(unittest.TestCase):
    def test_second_finishes_first(self):
        for mode in ('season','separate','prepare-selection'):
            with self.subTest(mode=mode),tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp).resolve()
                a,b=root/'a.mkv',root/'b.mkv'
                a.touch()
                b.touch()
                s=Session('First',a,'https://example.invalid')
                s.catalog={'First':a,'Second':b}
                s.library.records=[dict(title=t) for t in s.catalog]
                s.host_key=s.token='room'
                s.duration=100
                prep=s.library.prep
                prep.cache=root
                prep.keys,_=prep.lookup(s.catalog)
                started,second,release=[threading.Event() for _ in range(3)]
                audio=[]
                def encode(src,dest,job):
                    audio.append(src)
                    dest.touch()
                def handoff(src,dest,job,mode):
                    job.update(assigned='MacBook' if src==a else 'Mini',percent=25)
                    if src==a:
                        if job.get('on_assignment'):
                            job['on_assignment']()
                        started.set()
                        release.wait(5)
                    else:
                        second.set()
                    dest.touch()
                    return True
                with patch.object(prepare,'convert',side_effect=encode),patch.object(prepare.workers,'pool',return_value=root),patch.object(prepare.workers,'request',side_effect=handoff) as requests,patch.object(prepare,'inspect',return_value=(0,False,False)),patch.object(prepare.engine,'duration',return_value=100),patch.object(s.metadata,'prepare'),patch.object(s.captions,'prepare'),patch.object(s.monitor,'view',return_value={}):
                    with s.lock:
                        if mode=='prepare-selection':
                            self.assertEqual(prep.start(s,mode,[0,1])[0],200)
                        else:
                            self.assertEqual(prep.select(s,[0] if mode=='separate' else [0,1],False)[0],200)
                    try:
                        self.assertTrue(started.wait(2))
                        if mode=='separate':
                            with s.lock:
                                self.assertEqual(prep.select(s,[1],False)[0],200)
                        self.assertTrue(second.wait(2))
                        if mode=='prepare-selection':
                            for _ in range(100):
                                if b in prep.ready:
                                    break
                                threading.Event().wait(.01)
                            self.assertIn(a,prep.background)
                        else:
                            self.assertTrue(prep.ahead['done'].wait(2))
                        for _ in range(100):
                            if prep.variant_path(b,'audio').is_file():
                                break
                            threading.Event().wait(.01)
                        self.assertCountEqual(audio,[a,b])
                        self.assertTrue(prep.variant_path(b,'audio').is_file())
                        self.assertIn(b,prep.ready)
                        self.assertEqual(s.queue,[])
                    finally:
                        release.set()
                    for _ in range(100):
                        if not prep.job.get('busy') and not prep.background:
                            break
                        threading.Event().wait(.02)
                    self.assertFalse(prep.job.get('busy'))
                    self.assertFalse(prep.background)
                    self.assertCountEqual(audio,[a,b])
                    self.assertEqual(requests.call_count,2)
                    self.assertEqual(set(prep.ready),{a,b})
                    self.assertEqual([t for t,_,_ in s.queue],[] if mode=='prepare-selection' else ['First','Second'])


    def test_background_yields_and_resumes_without_changing_playback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            src,other,third=[root/name for name in ('Feature.mkv','Extra.mkv','Third.mkv')]
            for path in (src,other,third):
                path.touch()
            s=Session('Feature',src,'https://example.invalid')
            s.catalog={'Feature':src,'Extra':other,'Third':third}
            s.library.records=[dict(title=t) for t in s.catalog]
            p=s.library.prep
            p.cache=root
            p.keys,_=p.lookup(s.catalog)
            s.token=s.host_key='room'
            s.queue=[('First',src,60)]
            p.pending=[('Third',third)]
            p.job=dict(automatic=True,busy=True,mode='Checking media')
            owner=p.job
            called=threading.Event()
            release=threading.Event()
            def convert(path,*,job):
                called.set()
                release.wait(4)
                p.keys[path].touch()
                return p.keys[path]
            with patch.object(p,'resolve',side_effect=convert) as resolve, patch.object(
                    p,'prepare_audio'),patch.object(s.monitor,'view',return_value={}),patch.object(
                    s.metadata,'prepare'),patch.object(s.captions,'prepare'):
                with s.lock:
                    self.assertEqual(p.start(s,'prepare-selection',[1,1])[0],200)
                    self.assertEqual(p.start(s,'prepare-selection',[1])[0],409)
                    self.assertEqual(p.status()['background'],['Extra'])
                try:
                    self.assertFalse(called.wait(.35))
                    with s.lock:
                        s.queue.append(('Second',src,60))
                        owner['mode']='Waiting for next slot'
                    self.assertTrue(called.wait(2))
                    self.assertIs(p.job,owner)
                    self.assertEqual(p.pending,[('Third',third)])
                    self.assertEqual([entry[0] for entry in s.queue],['First','Second'])
                    job=p.background_jobs[other]
                    with s.lock:
                        s.queue.pop(0)
                        self.assertTrue(job['defer']())
                        self.assertFalse(prepare.workers.claim_local(other,job,threading.Lock()))
                        owner.update(source=third,assigned='Mini')
                        self.assertFalse(job['defer']())
                        owner.pop('assigned')
                        self.assertFalse(p.defer_background(s,third))
                finally:
                    release.set()
                for _ in range(200):
                    if not p.background:
                        break
                    threading.Event().wait(.01)
                self.assertFalse(p.background)
                self.assertEqual(p.ready[other],p.keys[other])
                self.assertEqual(resolve.call_count,1)
                self.assertIs(p.job,owner)
                self.assertEqual(p.pending,[('Third',third)])
                self.assertEqual(s.queue,[('Second',src,60)])

    def test_background_cannot_claim_private_capacity(self):
        private=dict(private=True,source=Path('/media/private.mkv'))
        prep=prepare.Preparation()
        source=Path('/media/background.mkv')
        job=dict(defer=lambda:False)
        lock=threading.Lock()
        prepare.workers.prioritize(private)
        try:
            self.assertFalse(prepare.workers.claim_local(source,job,lock))
            self.assertTrue(prepare.workers.private_first(source,job,dict(roots=['movies'])))
        finally:
            prepare.workers.release_priority(private)
        self.assertTrue(prepare.workers.claim_local(source,job,lock))
        lock.release()
