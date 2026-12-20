import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import prepare
import workers


class MacTest(unittest.TestCase):
    def test_private_takes_next_encoder_then_room_resumes(self):
        lock=threading.Lock()
        lock.acquire()
        private=dict(private=True,source=Path('/media/movie.mkv'))
        room={}
        order=[]
        def encode(src,dest,job,plan):
            order.append(src)
        def launch(src,job):
            t=threading.Thread(target=prepare.dispatch,args=(src,'output',job,(0,False,True)),daemon=True)
            t.start()
            for _ in range(200):
                if job.get('mode')=='Waiting for worker':
                    return t
                time.sleep(.01)
            self.fail('Job did not wait for the occupied encoder')
        with patch.object(prepare,'_local_video_lock',lock),patch.object(workers,'pool',return_value=None),patch.object(prepare,'local_convert',side_effect=encode):
            try:
                standard=launch(Path('/tv/episode.mkv'),room)
                workers.prioritize(private)
                priority=launch(private['source'],private)
                lock.release()
                priority.join(3)
                standard.join(3)
                self.assertEqual(order,[private['source'],Path('/tv/episode.mkv')])
            finally:
                workers.release_priority(private)
                room['cancelled']=private['cancelled']=True

    def test_private_reserves_compatible_mac_then_releases_priority(self):
        private=dict(private=True,source=Path('/media/movie.mkv'))
        workers.prioritize(private)
        try:
            self.assertTrue(workers.private_first(Path('/tv/episode.mkv'),{},dict(roots=['movies','tv'])))
            self.assertFalse(workers.private_first(Path('/tv/episode.mkv'),{},dict(roots=['tv'])))
            self.assertFalse(workers.private_first(private['source'],{}))
            workers.release_priority(private)
            self.assertFalse(workers.private_first(Path('/tv/episode.mkv'),{},dict(roots=['movies','tv'])))
        finally:
            workers.release_priority(private)

    def test_waiting_conversion_rechecks_mac(self):
        lock=threading.Lock()
        lock.acquire()
        with patch.object(prepare,'_local_video_lock',lock),patch.object(workers,'pool',return_value=True),patch.object(workers,'request',side_effect=[False,True]) as request,patch.object(prepare,'local_convert') as local:
            prepare.dispatch(Path('/tv/episode.mkv'),'output',{},(0,False,True))
            self.assertEqual(request.call_count,2)
            local.assert_not_called()

    def test_worker_preferred(self):
        with patch.dict(os.environ,BOOTH_WORKERS='/unused'), patch.object(workers,'request',return_value=True) as request, patch.object(prepare,'convert') as local:
            for plan,mode in [((0,True,True),'Remuxing'),((0,True,False),'Converting audio'),((0,False,True),'Converting video')]:
                prepare.dispatch('source','dest',{},plan)
                self.assertEqual(request.call_args.kwargs['mode'],mode)
            local.assert_not_called()

    def test_fallback(self):
        with patch.dict(os.environ,BOOTH_WORKERS='/unused'), patch.object(workers,'request',return_value=False) as request, patch.object(prepare,'convert') as local:
            prepare.dispatch('source','dest',{},(0,False,False))
            prepare.dispatch('source','dest',{},(0,True,True))
            self.assertEqual(request.call_count,2)
            self.assertEqual(local.call_count,2)

    @unittest.skipUnless(sys.platform=='darwin','Mac hardware integration')
    def test_handoff(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,BOOTH_WORKERS=tmp):
            root=Path(tmp).resolve()
            source=root/'test.avi'
            subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=size=640x360:duration=3','-c:v','mpeg4',str(source)],check=True)
            proc=subprocess.Popen([sys.executable,'-B','mac_worker.py','--spool',tmp,'--movies',tmp])
            try:
                for _ in range(50):
                    if workers.available():
                        break
                    time.sleep(.1)
                self.assertTrue(workers.request(source,root/'out.mp4',{},root))
                self.assertTrue(all(prepare.inspect(root/'out.mp4')[1:]))
                for audio in ('ac3','aac'):
                    src=root/(audio+'.mkv')
                    subprocess.run(['ffmpeg','-v','error','-i',str(root/'out.mp4'),'-f','lavfi','-i','sine=duration=3','-c:v','copy','-c:a',audio,str(src)],check=True)
                    dest=root/(audio+'.mp4')
                    for _ in range(60):
                        if any(not m['busy'] for m in workers.available().values()):
                            break
                        time.sleep(.1)
                    mode=prepare.preparation_mode(prepare.inspect(src))
                    self.assertTrue(workers.request(src,dest,{},root,mode=mode))
                    self.assertTrue(all(prepare.inspect(dest)[1:]))
            finally:
                proc.terminate()
                proc.wait()

    def test_skip_during_conversion(self):
        import threading
        from types import SimpleNamespace
        prep=prepare.Preparation()
        prep.job=dict(automatic=True,busy=True)
        prep.pending=[('One',1),('Two',2),('Three',3)]
        prep.resume_at=90
        s=SimpleNamespace(metadata=unittest.mock.Mock(),captions=unittest.mock.Mock(),library=SimpleNamespace(detail_revision=0),lock=threading.RLock(),token=True,queue=[],queue_revision=0,
                          monitor=unittest.mock.Mock(),advance=lambda:None)
        def resolve(p):
            if p==1:
                old=prep.pending_id
                self.assertTrue(prep.remove_pending(0,old))
                self.assertFalse(prep.remove_pending(0,old))
                raise InterruptedError
            return p
        with patch.object(prep,'resolve',side_effect=resolve), patch.object(prepare.engine,'duration',return_value=10):
            prep.run_queue(s)
        self.assertEqual([x[0] for x in s.queue],['Two','Three'])
        self.assertEqual(prep.resume_at,0)

    def test_install(self):
        import mac_worker
        from unittest.mock import Mock
        parser=Mock()
        with patch.object(mac_worker.shutil,'which',side_effect=[None,None,'brew',None,None,'ffmpeg','ffprobe']), patch.object(sys.stdin,'isatty',return_value=True), patch('builtins.input',return_value='y'), patch.object(subprocess,'run',return_value=Mock(returncode=0)) as run:
            mac_worker.ensure_tools(parser)
            run.assert_called_once_with(['brew','install','ffmpeg'])
            parser.error.assert_not_called()

    def test_keep_open_heartbeat(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ('worker.mac','status.json'):
                path=Path(tmp)/name
                workers.publish(path,{'name':'M'*300})
                with path.open() as reader:
                    workers.publish(path,{'busy':True})
                    import json
                    self.assertEqual(json.load(reader),{'busy':True})
                self.assertFalse(path.with_suffix('.tmp').exists())

    def test_smb_replace_denied(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ('worker.mac','status.json','request.json'):
                path=Path(tmp)/name
                workers.publish(path,{'value':1})
                with patch.object(Path,'replace',side_effect=PermissionError):
                    if name=='request.json':
                        with self.assertRaises(PermissionError):
                            workers.publish(path,{'value':2})
                        self.assertEqual(workers.read(path)['value'],1)
                    else:
                        workers.publish(path,{'value':2})
                        self.assertEqual(workers.read(path)['value'],2)


class ConcurrentScanTest(unittest.TestCase):
    def test_scan_during_job(self):
        import threading
        from screening import Session
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            media=root/'media'
            media.mkdir()
            first=media/'First.mp4'
            first.write_bytes(b'first')
            second=media/'Second.mkv'
            second.write_bytes(b'second')
            s=Session('First',first,'https://example.invalid')
            lib=s.library
            lib.root=media
            prep=lib.prep
            prep.cache=root
            lib.scan(s)
            prep.job=dict(busy=True,automatic=True,percent=44)
            prep.pending=[('Second',second)]
            (media/'New.mp4').write_bytes(b'new')
            entered=threading.Event()
            resume=threading.Event()
            lookup=prep.lookup
            def pause(mapping,copies=None):
                snapshot=lookup(mapping,copies)
                entered.set()
                resume.wait(4)
                return snapshot
            with patch.object(prep,'lookup',side_effect=pause):
                with s.lock:
                    self.assertTrue(lib.start(s))
                self.assertTrue(entered.wait(3))
                with s.lock:
                    self.assertFalse(lib.start(s))
                    dest=prep.keys[second]
                    dest.write_bytes(b'prepared')
                    prep.ready[second]=dest
                    s.queue.append(('Second',dest,20))
                    prep.pending.clear()
                resume.set()
                for _ in range(100):
                    if not lib.info['running']:
                        break
                    time.sleep(.02)
            self.assertIn('New',s.catalog)
            self.assertEqual(prep.ready[second],dest)
            self.assertEqual(s.queue,[('Second',dest,20)])
            self.assertEqual(prep.job['percent'],44)
            second.unlink()
            lib.scan(s)
            self.assertIn('retained',lib.info['error'])
            self.assertEqual(s.catalog['Second'],second)


class WorkerRecovery(unittest.TestCase):
    def test_status_gap(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            status=folder/'status.json'
            workers.publish(status,{'percent':5})
            with patch.object(workers.time,'monotonic',return_value=100):
                data,last,deadline=workers.poll_status(folder,None,110)
            self.assertEqual(deadline,145)
            self.assertEqual(data['percent'],5)
            status.unlink()
            self.assertEqual(workers.poll_status(folder,last,deadline),({},last,145))
            workers.publish(status,{'percent':8})
            self.assertEqual(workers.poll_status(folder,last,deadline)[0]['percent'],8)

    def test_lease_gap(self):
        from mac_worker import lease_active
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            job={'seen':0}
            (folder/'lease').touch()
            self.assertTrue(lease_active(folder,job,1))
            self.assertFalse(lease_active(folder,job,52))
            (folder/'lease').unlink()
            self.assertTrue(lease_active(folder,job,5))
            self.assertFalse(lease_active(folder,job,12))
