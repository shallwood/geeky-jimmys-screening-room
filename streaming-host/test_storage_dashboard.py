import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import booth
from history import History
from prepare import Preparation, GIB


class StorageDashboard(TestCase):
    def test_thresholds(self):
        for free,expected in [(40,'ok'),(9,'low'),(3,'low'),(2,'critical')]:
            with patch('booth.shutil.disk_usage',return_value=(100*GIB,(100-free)*GIB,free*GIB)):
                self.assertEqual(booth.disk_status('/test')['level'],expected)
        with patch('booth.shutil.disk_usage',side_effect=OSError):
            self.assertIsNone(booth.disk_status('/test'))

    def test_media_and_eligibility(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            cache=root/'media'
            cache.mkdir()
            with patch.dict(os.environ,BOOTH_CACHE=tmp,BOOTH_MEDIA_CACHE=str(cache)):
                prep=Preparation()
                history=History(tmp)
                self.addCleanup(history.db.close)
                s=SimpleNamespace(lock=threading.RLock(),library=SimpleNamespace(prep=prep,info={'running':False}),
                                  history=history,active={},queue=[],token='')
                src=root/'film.mkv'
                src.touch()
                prep.keys,_=prep.lookup({'Film':src})
                prep.ready=prep.keys.copy()
                movie=prep.ready[src]
                movie.write_bytes(b'12345')
                old=int(time.time())-80*3600
                os.utime(movie,(old,old))
                movie.with_suffix('.partial.mp4').write_bytes(b'123')
                (cache/'other.mp4').touch()
                snap=booth.storage_snapshot(s)
                self.assertEqual((snap['count'],snap['size'],snap['migrated']),(1,5,True))
                self.assertIsNone(snap['next_due'])
                history.db.execute('INSERT INTO plays(source,updated,state) VALUES(?,?,?)',(str(src),old,'ended'))
                s.queue=[('Film',movie,100)]
                self.assertEqual(booth.storage_snapshot(s)['due_count'],0)
                s.queue.clear()
                snap=booth.storage_snapshot(s)
                self.assertEqual((snap['due_count'],snap['due_size']),(1,5))
                self.assertEqual(snap['next_due'],old+72*3600)
                self.assertTrue(movie.exists())
                history.db.execute('UPDATE plays SET updated=?',(old+20*3600,))
                snap=booth.storage_snapshot(s)
                self.assertEqual(snap['due_count'],0)
                self.assertEqual(snap['next_due'],old+92*3600)
