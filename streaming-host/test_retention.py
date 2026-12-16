import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from history import History
from prepare import Preparation


class Retention(unittest.TestCase):
    def test_only_stale_watched(self):
        with tempfile.TemporaryDirectory() as tmp:
            prep=Preparation()
            prep.cache=Path(tmp)
            h=History(tmp)
            self.addCleanup(h.db.close)
            lib=SimpleNamespace(info={'running':False},bump=Mock(),detail_revision=0)
            s=SimpleNamespace(library=lib,history=h,monitor=Mock(),active={},token='room',state='paused')
            old=int(time.time())-73*3600
            src=[Path(tmp)/f'{i}.mkv' for i in range(12)]
            for p in src:
                p.touch()
            prep.keys,_=prep.lookup(dict(enumerate(src)))
            prep.ready=prep.keys.copy()
            paths=[prep.ready[p] for p in src]
            for i,path in enumerate(paths):
                path.touch()
                if i!=6:
                    os.utime(path,(old,old))
                if i!=5:
                    h.db.execute('INSERT INTO plays(source,updated,position,state) VALUES(?,?,?,?)',(str(src[i]),old,20,'ended'))
            h.db.execute('INSERT INTO plays(source,updated,position,state) VALUES(?,?,?,?)',(str(src[1]),time.time(),40,'ended'))
            for i,state in enumerate(['stopped','skipped','playing','paused'],8):
                h.db.execute('INSERT INTO plays(source,updated,position,state) VALUES(?,?,?,?)',
                             (str(src[i]),old+1,10,state))
            s.path=paths[2]
            s.queue=[('queued',paths[3],60)]
            prep.pending=[('pending',src[4])]
            prep.ready[src[7]]=src[7]
            audio=prep.variant_path(src[0],'audio')
            audio.touch()
            os.utime(audio,(old,old))
            prep.job['busy']=True
            self.assertEqual(prep.expire_watched(s),60)
            self.assertTrue(paths[0].exists())
            prep.job.clear()
            prep.expire_watched(s)
            self.assertFalse(paths[0].exists())
            self.assertFalse(audio.exists())
            self.assertNotIn(src[0],prep.ready)
            self.assertTrue(all(p.exists() for p in paths[1:]+src))
            self.assertEqual(h.progress()[str(src[0])]['position'],20)
            lib.bump.assert_called_once()

    def test_low_copies_at_completion(self):
        from screening import Session
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            src=root/'movie.mp4'
            src.touch()
            s=Session('Demo',src,'https://example.invalid')
            prep=s.library.prep
            prep.cache=root
            prep.keys,_=prep.lookup(s.catalog)
            paths=[prep.variant_path(src,q) for q in ('480','720','audio')]
            high=prep.keys[src]
            for p in paths+[high]:
                p.touch()
            s.host_key=s.token='room'
            s.duration=60
            s.offset=30
            s.anchor=None
            s.auto=False
            s.advance()
            s.history.save(s,'stopped')
            self.assertTrue(all(p.exists() for p in paths))
            job=prep.variants[paths[0]]={}
            s.offset=60
            s.advance()
            self.assertTrue(job['cancelled'] and job['discard'])
            self.assertFalse(any(p.exists() for p in paths[:2]))
            self.assertTrue(all(p.exists() for p in [src,high,paths[2]]))
            self.assertEqual(s.token,'room')
