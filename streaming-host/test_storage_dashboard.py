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

    def test_cache_controls(self):
        from screening import Session
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            src=root/'episode.mkv'
            src.write_bytes(b'original')
            s=Session('Pilot',src,'https://example.invalid')
            self.addCleanup(s.history.db.close)
            lib=s.library
            lib.records=[dict(title='Pilot',kind='show',group='Show',season=2)]
            prep=lib.prep
            prep.cache=root
            prep.keys,_=prep.lookup(s.catalog)
            main=prep.keys[src]
            main.write_bytes(b'main')
            prep.ready[src]=main
            audio=prep.variant_path(src,'audio')
            audio.write_bytes(b'audio')
            main.with_suffix('.480.mp4').symlink_to(src)
            main.with_suffix('.partial.mp4').touch()
            def listing():
                return {r['quality']:r for r in booth.dispatch(s,{'action':'cache-list'})[1]['items']}
            def delete(uid):
                return booth.dispatch(s,{'action':'cache-delete','id':uid})[0]
            with patch('booth.subprocess.check_output',return_value=b'1920x800\n'):
                rows=listing()
                s.monitor.dimensions.jobs.join()
            self.assertEqual(set(rows),{'main','audio'})
            self.assertEqual(listing()['main']['resolution'],'1920×800')
            self.assertEqual(rows['main']['group'],'Show · Season 2')
            self.assertEqual(rows['audio']['size'],5)
            uid=rows['main']['id']
            self.assertEqual(delete(str(src)),400)
            s.queue=[('Pilot',main,100)]
            self.assertEqual(listing()['audio']['protected'],'Queued')
            self.assertEqual(delete(uid),409)
            s.queue=[]
            prep.variants[audio]={'finished':False}
            self.assertEqual(delete(uid),409)
            prep.variants.clear()
            s.token='active'
            self.assertEqual(delete(uid),409)
            s.token=''
            self.assertEqual(delete(rows['audio']['id']),200)
            self.assertTrue(main.exists())
            self.assertEqual(delete(uid),200)
            self.assertNotIn(src,prep.ready)
            self.assertFalse(s.history.db.execute('SELECT name FROM media_copies').fetchall())
            self.assertEqual(delete(uid),409)
            self.assertEqual(src.read_bytes(),b'original')

    def test_saved_copy_resolution(self):
        from screening import Session
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ,BOOTH_CACHE=folder):
            root=Path(folder).resolve()
            src=root/'Pilot.mkv'
            src.write_bytes(b'original')
            def restart():
                s=Session('Pilot',src,'https://example.invalid')
                self.addCleanup(s.history.db.close)
                p=s.library.prep
                p.cache=root
                p.keys,p.ready=p.lookup(s.catalog)
                return s
            def listing(s):
                return booth.dispatch(s,dict(action='cache-list'))[1]['items'][0]
            s=restart()
            movie=s.library.prep.keys[src]
            movie.write_bytes(b'first')
            with patch('booth.subprocess.check_output',return_value=b'1920x1080') as probe:
                listing(s)
                s.monitor.dimensions.jobs.join()
                s=restart()
                self.assertEqual(listing(s)['resolution'],'1920×1080')
                self.assertEqual(probe.call_count,1)
                movie.write_bytes(b'replaced-file')
                probe.return_value=b'1280x720'
                self.assertIsNone(listing(s)['resolution'])
                s.monitor.dimensions.jobs.join()
                self.assertEqual(listing(s)['resolution'],'1280×720')
                self.assertEqual(probe.call_count,2)
                movie.unlink()
                self.assertFalse(booth.dispatch(s,dict(action='cache-list'))[1]['items'])
                self.assertNotIn(src,s.library.prep.ready)
                self.assertFalse(s.history.db.execute('SELECT name FROM media_copies').fetchall())

    def test_persistent_locks(self):
        from screening import Session
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            src=root/'film.mkv'
            src.touch()
            def session():
                s=Session('Film',src,'https://example.invalid')
                self.addCleanup(s.history.db.close)
                prep=s.library.prep
                prep.cache=root
                prep.keys,prep.ready=prep.lookup(s.catalog)
                return s
            s=session()
            base=s.library.prep.keys[src]
            old=int(time.time())-80*3600
            for suffix in ('.mp4','.audio.mp4','.480.mp4','.720.mp4'):
                path=base.with_suffix(suffix)
                path.touch()
                os.utime(path,(old,old))
            def listing():
                return {i['quality']:i for i in booth.dispatch(s,dict(action='cache-list'))[1]['items']}
            def lock(uid,value):
                return booth.dispatch(s,dict(action='cache-lock',id=uid,locked=value))[0]
            s.queue=[('Film',base,100)]
            rows=listing()
            self.assertEqual(lock(rows['main']['id'],'false'),400)
            for q in ('main','audio','480'):
                self.assertEqual(lock(rows[q]['id'],True),200)
            s=session()
            prep=s.library.prep
            self.assertTrue(listing()['main']['locked'])
            self.assertEqual(booth.dispatch(s,dict(action='cache-delete',id=rows['main']['id']))[0],409)
            self.assertEqual(prep.finish_low_copies(src),1)
            s.history.db.execute('INSERT INTO plays(source,updated,state) VALUES(?,?,?)',(str(src),old,'ended'))
            self.assertEqual(booth.storage_snapshot(s)['due_count'],0)
            prep.expire_watched(s)
            self.assertEqual(set(listing()),{'main','audio','480'})
            self.assertEqual(lock(rows['audio']['id'],False),200)
            prep.expire_watched(s)
            self.assertEqual(set(listing()),{'main','480'})
            s.monitor.dimensions.jobs.join()
