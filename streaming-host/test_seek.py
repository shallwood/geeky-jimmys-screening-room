import json
from pathlib import Path
import unittest
from unittest.mock import patch
from screening import Session
from test_host import request


class SeekTests(unittest.TestCase):
    def test_shared_seek(self):
        s=Session('Clip',Path('test-media/sample.mp4'),'https://example.invalid')
        with patch('screening.time.monotonic',return_value=100) as clock:
            self.assertEqual(s.command('stream','Clip',party=True)[0],200)
            base='/'+s.token+'/'
            def seek(pos,key=s.host_key,rev=s.media_revision):
                body=json.dumps(dict(position=pos,revision=rev)).encode()
                return request(s,base+'seek','POST',key=key,body=body)[0]
            self.assertEqual(seek(30,s.token),403)
            self.assertEqual(seek(30,''),403)
            self.assertEqual(seek(30,rev=99),409)
            for invalid in (True,-1,None,'20',s.duration,float('nan')):
                self.assertEqual(seek(invalid),400)
            self.assertEqual(s.position(),0)
            self.assertEqual(seek(45),200)
            clock.return_value=110
            self.assertEqual(s.position(),45)
            self.assertEqual(s.state,'paused')
            self.assertEqual(s.history.last,('paused',45))
            s.control('resume')
            self.assertEqual(seek(10),200)
            clock.return_value=115
            data=json.loads(request(s,base+'status')[1])
            self.assertEqual(data['position'],15)
            self.assertEqual(data['state'],'playing')
            self.assertEqual(data['seek_revision'],2)
            s.opening_limit=50
            self.assertEqual(seek(60),409)
            self.assertEqual(s.position(),15)
            s.command('stop')
