import json
import unittest
from pathlib import Path
from unittest.mock import patch
from screening import Session
from test_host import request


class HostQueue(unittest.TestCase):
    def test_extended_view(self):
        clip=Path('test-media/sample.mp4')
        s=Session('Clip',clip,'https://example.invalid')
        with patch.object(s,'prepare_captions'):
            s.command('stream','Clip',party=True)
        def post(action,auth=True,**params):
            code,body=request(s,'/'+s.token+'/queue'+action,'POST',
                body=json.dumps(dict(extended=True,**params)).encode(),key=s.host_key if auth else '')
            return code,json.loads(body) if body else None
        prep=s.library.prep
        s.library.records=[dict(title='Clip',fresh=True)]
        prep.pending=[(str(i),clip) for i in range(20)]
        prep.job=dict(automatic=True,busy=True,title='0',mode='Converting video',percent=36)
        prep.failed.add('Skipped')
        for action in ('','-scan','-cancel','-dismiss','-add','-next'):
            self.assertEqual(post(action,False)[0],403)
        code,data=post('')
        self.assertEqual(code,200)
        self.assertEqual(data['fresh'],[0])
        self.assertEqual((len(data['pending']),data['percent'],data['failed']),(20,36,['Skipped']))
        self.assertNotIn('pending',s.snapshot())
        self.assertEqual(post('-cancel',index=10,pending_id=data['pending_id'])[0],200)
        self.assertEqual(post('-cancel',index=10,pending_id=data['pending_id'])[0],409)
        self.assertEqual(post('-add',title='Clip',prepare=True,catalog_version=s.library.version)[0],200)
        self.assertEqual(prep.pending[-1][0],'Clip')
        self.assertEqual(post('-dismiss',title='Skipped')[0],200)
        with patch.object(s.library,'start',return_value=True) as scan:
            self.assertEqual(post('-scan')[0],200)
            scan.assert_called_once_with(s)
        self.assertEqual(post('-cancel',index=0,pending_id=prep.pending_id)[0],200)
        self.assertTrue(prep.job['skip'])
