import unittest
from unittest.mock import patch
import telemetry as t


class TelemetryTests(unittest.TestCase):
    def test_progress(self):
        self.assertEqual(t.progress(dict(fps='24',speed='2.0x',out_time_us='4000000'),10),
                         dict(fps=24,speed=2,eta=3))
        self.assertIsNone(t.progress(dict(speed='N/A'),10)['eta'])

    def test_bounds(self):
        values=t.clean(dict(cpu=0,gpu=101,video='nan'),t.LOAD)
        self.assertEqual(values['cpu'],0)
        self.assertIsNone(values['gpu'])
        self.assertIsNone(values['video'])

    @patch.object(t.sys,'platform','linux')
    @patch.object(t,'linux_gpu',return_value={})
    @patch.object(t,'cpu_ticks',return_value=None)
    @patch.object(t,'intel_ticks',side_effect=[dict(video=n) for n in (10,60,80)])
    @patch.object(t.time,'monotonic_ns',side_effect=[100,200,300])
    def test_video_delta(self,*mocks):
        s=t.Sampler()
        self.assertIsNone(s.sample(1)['video'])
        self.assertEqual(s.sample(1)['video'],50)
        self.assertIsNone(s.sample(2)['video'])
