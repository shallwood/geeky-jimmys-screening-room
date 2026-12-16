import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import workers
import worker_https


class Sleep(unittest.TestCase):
    def test_wake_or_takeover(self):
        for outcome in ('wake','takeover','timeout'):
            with self.subTest(outcome=outcome),tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,BOOTH_WORKERS=tmp,WORKER_IP=''):
                root=Path(tmp).resolve()
                source=root/'title.mp4'
                source.touch()
                dest=root/'prepared.mp4'
                job={}
                ids=[]
                def worker(name,busy=False):
                    return dict(name=name,https=True,busy=busy,roots=['movies'])
                def available():
                    if not ids:
                        return {'a':worker('MacBook')}
                    return {'b':worker('Mini',outcome!='takeover')}
                def poll(folder,last,deadline):
                    if not ids:
                        ids.append(folder.name)
                        return {'percent':42},1,0
                    if outcome=='takeover':
                        self.assertNotEqual(ids[0],folder.name)
                        self.assertIsNone(worker_https.assignment('a',ids[0]))
                        self.assertEqual(job['assigned'],'Mini')
                        self.assertEqual(job['percent'],0)
                    else:
                        self.assertEqual(ids[0],folder.name)
                        self.assertEqual(job['mode'],'Waiting for reconnect · MacBook')
                    (folder/'result.mp4').write_bytes(b'finished')
                    return {'done':True},2,999
                with patch.object(workers,'available',side_effect=available),patch.object(workers,'poll_status',side_effect=poll),patch.object(workers.time,'monotonic',return_value=100),patch.object(workers.time,'sleep'),patch.object(workers.engine,'duration',return_value=30),patch('prepare.inspect',return_value=(0,True,True)),patch.object(workers,'WAKE_GRACE',0 if outcome=='timeout' else 600):
                    ok=workers.request(source,dest,job,root,mode='Remuxing')
                self.assertEqual(ok,outcome!='timeout')
                self.assertEqual(dest.exists(),ok)
                self.assertFalse(workers._reservations)
