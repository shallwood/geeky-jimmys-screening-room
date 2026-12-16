import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import caption_writer
import opensubtitles_api as api
import subtitles
from test_subtitles import wait, SRT


@patch.dict(os.environ,dict(OPENSUBTITLES_API_KEY='dummy',OPENSUBTITLES_USERNAME='test',
                           OPENSUBTITLES_PASSWORD='dummy',SUBTITLE_PROVIDER=''))
class OpenSubsTests(unittest.TestCase):
    def test_download_save_and_reuse(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            path=root/'Example.2025.1080p.mkv'
            path.write_bytes(bytes(131072))
            db=sqlite3.connect(':memory:')
            self.addCleanup(db.close)
            attrs=dict(language='en',files=[dict(file_id=11)],moviehash_match=True)
            replies=[dict(data=[dict(attributes=attrs)]),dict(token='test-token'),
                     dict(link='https://www.opensubtitles.com/download/test')]
            with patch.object(api,'read',side_effect=[json.dumps(r).encode() for r in replies]+[SRT.encode()]) as read, patch.object(caption_writer,'send',side_effect=lambda p,c,d:caption_writer.save(p,c,d,[root])):
                for i in range(2):
                    pool=subtitles.Subtitles(db)
                    pool.prepare(path,20)
                    wait(pool)
                    self.assertIn(b'Hello',pool.get(path,'en'))
                    self.assertEqual(read.call_count,4)
                self.assertTrue((root/'Example.2025.1080p.en.vtt').is_file())
                self.assertEqual(read.call_args_list[2].args[0].get_header('Authorization'),'Bearer test-token')
                self.assertEqual(list(read.call_args.args[0].headers),['User-agent'])

    def test_wrong_episode(self):
        attrs=dict(language='en',files=[dict(file_id=1)],feature_details=dict(parent_title='Show',season_number=1,episode_number=2))
        with patch.object(api,'movie_hash',return_value=None), patch.object(api,'api',return_value=dict(data=[dict(attributes=attrs)])):
            with self.assertRaises(LookupError):
                api.find(Path('Show.S01E03.mkv'),'en')
            self.assertEqual(api.find(Path('Show.S01E02.mkv'),'en'),1)

    def test_reject_untrusted_download(self):
        with patch.object(api,'find',return_value=5),patch.object(api,'api',side_effect=[dict(token='dummy'),dict(link='https://example.com/sub')]),patch.object(api,'read') as read:
            with self.assertRaises(ValueError):
                api.Provider().fetch(Path('Film.mp4'),'en',10)
            read.assert_not_called()


class RedirectTests(unittest.TestCase):
    def redirect(self,url):
        from urllib.error import HTTPError
        return HTTPError('https://api.opensubtitles.com',301,'Moved',{'Location':url},None)

    @patch.object(api,'build_opener')
    def test_login_redirect(self,build):
        from io import BytesIO
        op=build.return_value.open
        op.side_effect=[self.redirect('/api/v1/login/'),BytesIO(b'{}')]
        with patch.dict(os.environ,OPENSUBTITLES_API_KEY='test'):
            api.api('/login',dict(username='example'))
        first,second=[c.args[0] for c in op.call_args_list]
        self.assertEqual(second.get_method(),'POST')
        self.assertEqual(first.data,second.data)
        self.assertEqual(second.get_header('Api-key'),'test')

    @patch.object(api,'build_opener')
    def test_file_redirect(self,build):
        from io import BytesIO
        op=build.return_value.open
        op.side_effect=[self.redirect('https://dl.opensubtitles.org/track'),BytesIO(b'track')]
        self.assertEqual(api.read(api.Request('https://www.opensubtitles.com/download')),b'track')
        self.assertEqual(op.call_args.args[0].header_items(),[('User-agent',api.AGENT)])

    @patch.object(api,'build_opener')
    def test_block_redirects(self,build):
        op=build.return_value.open
        for url in ('https://evil.example/api/v1/login','https://cdn.opensubtitles.com/api/v1/login',
                    'http://api.opensubtitles.com/api/v1/login','https://api.opensubtitles.com/api/v1/download',
                    'https://api.opensubtitles.com/api/v1/login'):
            op.reset_mock()
            op.side_effect=self.redirect(url)
            with patch.dict(os.environ,OPENSUBTITLES_API_KEY='test'),self.assertRaises(api.HTTPError):
                api.api('/login',dict(username='example'))
            self.assertEqual(op.call_count,1)


class MovieLookupTests(unittest.TestCase):
    def test_movie_id_fallback(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            path=root/'Baby Girl (2018) 1080p.mp4'
            path.touch()
            (root/'movie.nfo').write_text('<movie><year>2018</year><imdbid>tt6450428</imdbid></movie>')
            def result(number):
                return dict(attributes=dict(language='en',files=[dict(file_id=number)],
                            feature_details=dict(feature_type='Movie',title='Alternate title',imdb_id=number)))
            with patch.object(api,'api',side_effect=[dict(data=[]),dict(data=[result(11),result(6450428)])]) as call:
                self.assertEqual(api.find(path,'en'),6450428)
                self.assertEqual(call.call_args.args[0],'/subtitles?imdb_id=6450428&languages=en')
            (root/'Other.mp4').touch()
            with patch.object(api,'api',return_value=dict(data=[])) as call:
                with self.assertRaises(LookupError):
                    api.find(path,'fr')
                self.assertEqual(call.call_count,1)
