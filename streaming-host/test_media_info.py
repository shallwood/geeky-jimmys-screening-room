from pathlib import Path
import tempfile
import subprocess
import unittest
from unittest.mock import patch
import media_info
import caption_writer
import booth
from screening import Session
from test_host import request


class MediaInfoTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.enterContext(patch.dict(media_info.MEDIA_ROOTS,{'movies':self.root}))
        self.enterContext(patch.object(caption_writer,'send',side_effect=lambda p,c,d:caption_writer.save(p,c,d,[self.root])))

    def test_nfo(self):
        movie=self.root/'How.to.Train.Your.Dragon.2010.UHD.BluRay.2160p.mkv'
        movie.touch()
        title,_=media_info.resolve(movie)
        self.assertEqual(title,'How to Train Your Dragon (2010)')
        side=movie.with_suffix('.nfo')
        self.assertEqual(media_info.read(side).findtext('year'),'2010')
        side.write_text('<movie><title>Film &amp; Friends</title><year>1995</year></movie>')
        self.assertEqual(media_info.resolve(movie)[0],'Film & Friends (1995)')
        with self.assertRaises(FileExistsError):
            caption_writer.save(movie,'nfo',b'<movie><title>Other</title></movie>',[self.root])
        side.write_text('<broken>')
        media_info.resolve(movie)
        self.assertEqual(side.read_text(),'<broken>')

    def test_episode(self):
        path=self.root/'SG1'/'Season 1'/'SG1.S01E03.The.Enemy.Within.1080p.mkv'
        path.parent.mkdir(parents=True)
        path.touch()
        (path.parent.parent/'tvshow.nfo').write_text('<tvshow><title>Stargate SG-1</title></tvshow>')
        self.assertEqual(media_info.resolve(path)[0],'Stargate SG-1 · S01E03 · The Enemy Within')
        self.assertEqual(media_info.read(path.with_suffix('.nfo')).tag,'episodedetails')

    def test_public_movie_across_shares(self):
        import catalogue
        movies=self.root/'movies'
        smb=self.root/'smb'
        movie=movies/'Public'/'How to Train Your Dragon 2025 1080p.mkv'
        other=movies/'Public'/'Unrelated 2020.mp4'
        collection=smb/'how to train your dragon'
        for item in (movie,other,collection/'Dragon 2010.mp4',collection/'Dragon 2 2014.mp4'):
            item.parent.mkdir(parents=True,exist_ok=True)
            item.write_bytes(b'x')
        side=movie.with_suffix('.nfo')
        side.write_text('<episodedetails><title>How to Train Your Dragon</title><year>2025</year>'
                        '<showtitle>Dragon</showtitle><episode>2025</episode></episodedetails>')
        self.assertEqual(media_info.resolve(movie)[0],'How to Train Your Dragon (2025)')
        for roots in ([(movies,False),(smb,False)],[(smb,False),(movies,False)]):
            files,rows=catalogue.index_files(roots,{})
            groups={files[r['title']]:r['group'] for r in rows}
            self.assertEqual(groups[movie],collection.name)
            self.assertEqual(groups[other],'')

    def test_cover(self):
        path=self.root/'Film.mp4'
        path.touch()
        subprocess.run(['ffmpeg','-loglevel','error','-f','lavfi','-i','color=s=96x128','-frames:v','1',str(self.root/'Film-poster.jpg')],check=True)
        art=media_info.resolve(path)[1]
        self.assertTrue(art.startswith(b'\xff\xd8'))
        s=Session('Test',path,'https://example.invalid')
        s.local_only=False
        s.token='guest'
        s.host_key='private'
        s.anchor=None
        s.offset=0
        s.duration=30
        s.metadata.cache[path]=('Film','abc',art)
        self.assertEqual(request(s,'/guest/artwork?v=abc')[1],art)
        self.assertEqual(request(s,'/guest/artwork?v=old')[0],404)
        self.assertEqual(request(s,'/other/artwork?v=abc')[0],404)
        self.assertEqual(booth.dispatch(s,dict(action='artwork',key='abc')),(200,art))
        s.clear()
        self.assertEqual(request(s,'/guest/artwork?v=abc')[0],404)
