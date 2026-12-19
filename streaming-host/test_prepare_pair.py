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
                        self.assertTrue(prep.ahead['done'].wait(2))
                        for _ in range(100):
                            if prep.variant_path(b,'audio').is_file():
                                break
                            threading.Event().wait(.01)
                        self.assertEqual(audio,[a,b])
                        self.assertTrue(prep.variant_path(b,'audio').is_file())
                        self.assertIn(b,prep.ready)
                        self.assertEqual(s.queue,[])
                    finally:
                        release.set()
                    for _ in range(100):
                        if not prep.job['busy']:
                            break
                        threading.Event().wait(.02)
                    self.assertFalse(prep.job['busy'])
                    self.assertEqual(audio,[a,b])
                    self.assertEqual(requests.call_count,2)
                    self.assertEqual(set(prep.ready),{a,b})
                    self.assertEqual([t for t,_,_ in s.queue],[] if mode=='prepare-selection' else ['First','Second'])
