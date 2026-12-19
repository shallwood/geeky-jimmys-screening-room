import json
import os
from pathlib import Path
import tempfile
import unittest
import gpu_monitor as gpu


class IntelMonitor(unittest.TestCase):
    def test_stream(self):
        sample = {'engines':{'Render/3D/0':{'busy':0},'Video/0':{'busy':42.2},
                             'Blitter/0':{'busy':1},'VideoEnhance/0':{'busy':89}},
                  'rc6':{'value':50}}
        for text in [json.dumps([sample,sample],indent=2), (json.dumps(sample)+'\n')*2]:
            results = [gpu.readings(v) for v in gpu.samples(text.splitlines(True))]
            self.assertEqual(results, [dict(render=0,video=42.2,blitter=1,rc6=50)]*2)

    def test_stale_or_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'load.json'
            self.assertIsNone(gpu.latest(path))
            path.write_text('{')
            self.assertIsNone(gpu.latest(path))
            path.write_text('{"render":0,"video":101,"other":5}')
            self.assertEqual(gpu.latest(path), {'render':0})
            os.utime(path,(1,1))
            self.assertIsNone(gpu.latest(path))
