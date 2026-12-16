import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import booth
import prepare
from screening import Session


class ParallelPlay(unittest.TestCase):
    def test_play_during_conversion(self):
        for manual in (True,False):
            with self.subTest(manual=manual), tempfile.TemporaryDirectory() as folder:
                root=Path(folder).resolve()
                ready=root/'Ready.mp4'
                other=root/'Other.mkv'
                prepared=root/'Converted.mp4'
                for path in (ready,other,prepared):
                    path.touch()
                s=Session('Ready',ready,'https://example.invalid')
                s.catalog={'Ready':ready,'Other':other}
                lib=s.library
                lib.records=[dict(title=t) for t in s.catalog]
                prep=lib.prep
                prep.cache=root
                started=threading.Event()
                finish=threading.Event()
                def convert(path,*args):
                    started.set()
                    finish.wait(5)
                    return prepared
                def request(action,index):
                    return booth.dispatch(s,dict(action=action,indices=[index],version=lib.version))[0]
                with patch.object(prep,'resolve',side_effect=convert), patch.object(prepare.engine,'duration',return_value=120), patch.object(prepare,'inspect',return_value=(0,True,True)), patch.object(s.metadata,'prepare'), patch.object(s.captions,'prepare'):
                    self.assertEqual(request('prepare-selection' if manual else 'play-selection',1),200)
                    self.assertTrue(started.wait(2))
                    job=prep.job
                    try:
                        self.assertEqual(request('play-selection',0),200)
                        self.assertEqual(s.state,'playing')
                        self.assertEqual(s.title,'Ready')
                        self.assertIs(prep.job,job)
                        self.assertTrue(job['busy'])
                        if manual:
                            self.assertEqual(request('queue-selection',1),200)
                            self.assertTrue(prep.remove_pending(0,prep.pending_id))
                            self.assertFalse(job.get('cancelled'))
                    finally:
                        finish.set()
                    if manual:
                        import time
                        for _ in range(100):
                            if not job['busy']:
                                break
                            time.sleep(.02)
                        self.assertEqual(prep.ready[other],prepared)
                    else:
                        prep.worker.join(3)
                        self.assertEqual(s.queue,[('Other',prepared,120)])
                    self.assertEqual(s.title,'Ready')
                    s.command('stop')
