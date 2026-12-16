import json
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import booth
import subtitles
from screening import Session
from test_host import request

VTT=b'WEBVTT\n\n00:00:00.100 --> 00:00:01.000\nHello\n'
SRT='1\n00:00:00,100 --> 00:00:01,000\nHello\n'


def wait(pool):
    for _ in range(500):
        if not pool.running:
            return
        time.sleep(.02)
    raise AssertionError('subtitle timeout')


class TestSubtitles(unittest.TestCase):
    def test_local_and_embedded(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder).resolve()
            side=root/'Film.en.srt'
            side.write_text(SRT)
            movie=root/'Film.mp4'
            subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=size=128x96:rate=5',
                '-i',str(side),'-t','3','-c:v','libx264','-c:s','mov_text','-metadata:s:s:0','language=urd',str(movie)],check=True)
            s=Session('Film',movie,'https://example.invalid')
            code,links=s.command('stream','Film',party=True)
            self.assertEqual(code,200)
            base='/'+s.token+'/subtitles/0/'
            wait(s.captions)
            self.assertEqual(s.snapshot()['captions']['states'],{'en':'ready','ur':'available'})
            self.assertEqual(request(s,base+'ur','POST')[0],404)
            self.assertEqual(request(s,base+'ur','POST',subtitle=True)[0],202)
            wait(s.captions)
            for lang in ('en','ur'):
                status,body=request(s,base+lang)
                self.assertEqual(status,200)
                self.assertIn(b'Hello',body)
            self.assertEqual(request(s,base.replace('/0/','/9/')+'en')[0],404)
            self.assertEqual(request(s,'/invalid/subtitles/0/en')[0],404)
            s.command('stop')
            self.assertEqual(request(s,base+'en')[0],404)
            self.assertEqual(side.read_text(),SRT)
            self.assertFalse(s.captions.entries)

    def test_options_and_provider(self):
        p=Path('test-media/sample.mp4')
        s=Session('Sample',p,'https://example.invalid')
        for langs in ([],['en','en'],['en','ur','fr','es','hi'],['../']):
            self.assertEqual(booth.dispatch(s,dict(action='subtitle-settings',languages=langs))[0],400)
        self.assertEqual(booth.dispatch(s,dict(action='subtitle-settings',languages=['en','ur']))[0],200)
        pool=s.captions
        pool.url='https://example.invalid'
        with patch('subtitles.sources',return_value={}), patch('subtitles.fetch',return_value=VTT) as provider:
            pool.prepare(p,300)
            wait(pool)
            for _ in range(8):
                self.assertTrue(pool.request(p,'fr'))
            wait(pool)
            self.assertEqual(provider.call_count,3)
            self.assertEqual(pool.get(p,'fr'),VTT)

    def test_language_errors(self):
        from urllib.error import HTTPError
        pool=Session('Sample',Path('test-media/sample.mp4'),'https://example.invalid').captions
        pool.url='https://example.invalid'
        pool.opensubs=None
        pool.languages=['en','fr']
        path=Path('test-media/sample.mp4')
        errors=[HTTPError('private',401,'private',{},None),LookupError('private')]
        with patch('subtitles.sources',return_value={}), patch('subtitles.fetch',side_effect=errors):
            pool.prepare(path,300)
            wait(pool)
        self.assertEqual(pool.status(path)['reasons'],{'en':'Subtitle service denied access.',
                                                      'fr':'No matching subtitles found.'})
        self.assertNotIn('private',pool.provider_status)
        self.assertNotEqual(subtitles.failure_reason(KeyError('data')),pool.status(path)['reasons']['fr'])

    def test_validation(self):
        self.assertEqual(subtitles.validate(VTT,10),VTT)
        for raw in (b'WEBVTT',b'wrong',VTT.replace(b'00.100',b'02.000'),VTT.replace(b'00:00:',b'01:00:')):
            with self.assertRaises(ValueError):
                subtitles.validate(raw,10)
