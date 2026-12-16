import unittest
from pathlib import Path
from screening import Session
from test_host import request
from booth import Guest


class BandwidthTests(unittest.TestCase):
    def test_interval(self):
        g=Guest('Guest 01',10)
        self.assertIsNone(g.view(10)['mbps'])
        g.add(1000000)
        g.add(1500000)
        g.sample(15)
        self.assertEqual(g.view(15)['mbps'],4)
        g.sample(20)
        self.assertEqual(g.view(20)['mbps'],0)
        self.assertEqual(g.view(20)['sent'],2500000)

    def test_range_accounting(self):
        s=Session('Clip',Path('test-media/sample.mp4'),'https://example.invalid')
        self.assertEqual(s.command('stream','Clip',party=True)[0],200)
        a,b='a'*24,'b'*24
        s.monitor.heartbeat(a,'Playing','720')
        s.monitor.heartbeat(b,'Paused','unknown')
        path='/'+s.token+'/movie.mp4?v=0'
        for suffix in ('&g='+a,'&g='+b,'&g='+a,''):
            self.assertEqual(request(s,path+suffix,byte_range='0-999')[0],206)
        self.assertEqual(request(s,path+'&g='+a,method='HEAD')[0],200)
        self.assertEqual(request(s,path.replace('v=0','v=1')+'&g='+a,byte_range='0-10')[0],404)
        s.monitor.sample(s)
        rows=s.monitor.view(s)['guests']
        self.assertEqual([r['sent'] for r in rows],[2000,1000])
        self.assertEqual([r['height'] for r in rows],[720,None])
        self.assertNotIn(a,str(rows))
        self.assertNotIn('guests',s.snapshot())
        s.command('stop')
        self.assertFalse(s.monitor.people)

    def test_host_activity(self):
        s=Session('Clip',Path('test-media/sample.mp4'),'https://example.invalid')
        self.assertEqual(s.command('stream','Clip',party=True)[0],200)
        base='/'+s.token+'/'
        ident='f'*24
        for key in ('invalid',s.host_key):
            code,data=request(s,base+'status',key=key,viewer=ident)
            self.assertEqual(code,200)
            self.assertNotIn(b'"hosts"',data)
        for tag,end in [('h',999),('g',499)]:
            self.assertEqual(request(s,base+'movie.mp4?v=0&'+tag+'='+ident,byte_range='0-'+str(end))[0],206)
        s.monitor.sample(s)
        report=s.monitor.view(s)
        self.assertEqual(report['hosts'][0]['name'],'Host 01')
        self.assertEqual(report['hosts'][0]['sent'],1000)
        self.assertEqual(report['hosts'][0]['height'],720)
        self.assertIsNotNone(report['hosts'][0]['mbps'])
        self.assertEqual(report['guests'][0]['sent'],500)
        self.assertEqual(report['rows'][-1]['guests'],1)
        self.assertEqual(report['stats']['joined'],1)
        s.command('stop')
