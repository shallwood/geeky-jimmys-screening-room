import os
import tempfile
import time
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch
from screening import Session
import prepare


class Acceleration(unittest.TestCase):
    @patch.dict(os.environ, BOOTH_VAAPI='/dev/dri/renderD128', BOOTH_WORKERS='')
    def test_gpu_priority(self):
        for broken in (True,False):
            attempts=[]
            def convert(src,dest,job,plan):
                attempts.append(job.get('vaapi'))
                if broken and job.get('vaapi'):
                    raise ValueError
            with patch.object(prepare,'gpu_test',return_value=True), patch.object(prepare,'convert',side_effect=convert):
                prepare.dispatch('src','dest',{},(0,False,True))
                self.assertEqual(attempts,['/dev/dri/renderD128']+([None] if broken else []))
                attempts.clear()
                prepare.dispatch('src','dest',{},(0,True,False))
                self.assertEqual(attempts,[None])

    @patch.dict(os.environ, BOOTH_FAST_START='1', BOOTH_WORKERS='')
    def test_opening(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d).resolve()
            p=root/'Test.mkv'
            subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=blue:size=160x90:rate=5',
                '-f','lavfi','-i','anullsrc=r=44100:cl=stereo','-t','183','-c:v','libx264',
                '-g','10','-c:a','aac',str(p)],check=True)
            s=Session('Test',p,'https://example.invalid')
            prep=s.library.prep
            prep.cache=root
            prep.resume_at=0
            original=prepare.dispatch
            transitions=[]
            def handoff(src,dest,job,plan):
                self.assertTrue(s.snapshot()['opening'])
                self.assertEqual(s.state,'playing')
                self.assertFalse(prep.pending)
                self.assertNotIn(p,prep.ready)
                s.anchor=time.monotonic()-130
                self.assertTrue(s.snapshot()['waiting_for_media'])
                s.control('pause')
                transitions.append((s.token,s.position(),s.path))
                original(src,dest,job,plan)
            prep.pending=[('Test',p)]
            prep.job={'busy':True,'automatic':True}
            with patch.object(prepare,'dispatch',side_effect=handoff):
                prep.run_queue(s)
            self.assertNotIn('error',prep.job)
            token,position,clip=transitions[0]
            self.assertFalse(clip.exists())
            self.assertEqual(s.token,token)
            self.assertEqual(s.state,'paused')
            self.assertEqual(s.position(),position)
            self.assertEqual(s.media_revision,1)
            self.assertEqual(s.path,prep.ready[p])
            self.assertFalse(s.queue)
            self.assertGreater(s.duration,180)
            self.assertIsNone(s.opening_limit)
            s.command('stop')
            prep.ready.clear()
            prep.resolve(p)
            self.assertFalse(s.token)
