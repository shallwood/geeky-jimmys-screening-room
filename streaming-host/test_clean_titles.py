import sqlite3
import tempfile
import unittest
from pathlib import Path
import catalogue
import clean_titles as ct
import media_info


class TitleTests(unittest.TestCase):
    def test_names(self):
        path = Path('/tv/Knight Rider S01-S04 1080p BluRay x264-OFT/Season 1/Knight.Rider.S01E06.Just.My.Bill.1080p.mkv')
        info = catalogue.classify(path, Path('/tv'), True, set())
        self.assertEqual((info['group'],info['name']), ('Knight Rider','Just My Bill'))
        self.assertEqual(ct.normalize('Stargate.SG-1.S01-S10', series=True), 'Stargate SG-1')
        for name in ['The 100','1917','WALL·E','Dr. No','Blade Runner 2049']:
            self.assertEqual(ct.history_title(name),name)

    def test_preview_cases(self):
        self.assertEqual(ct.history_title('Meet Draculaura(360p H 264-AAC)'), 'Meet Draculaura')
        technical = 'MPEG-4 AVC Video / 21930 kbps / 1080p / 23.976 fps'
        self.assertEqual(ct.normalize(technical), technical)

    def test_repair(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'show.nfo'
            raw = b'<episodedetails><showtitle>Knight Rider S01-S04 1080p</showtitle><title>A &amp; B</title><plot>1080p</plot></episodedetails>'
            path.write_bytes(raw)
            self.assertTrue(ct.repair(path,False))
            self.assertEqual(path.read_bytes(),raw)
            self.assertTrue(ct.repair(path,True))
            self.assertEqual(path.read_bytes(), raw.replace(b' S01-S04 1080p',b''))
            self.assertEqual(Path(str(path)+'.bak').read_bytes(),raw)
            self.assertFalse(ct.repair(path,True))

    def test_history(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'history.sqlite'
            db = sqlite3.connect(path)
            old = 'Knight Rider S01-S04 1080p BluRay S01E06 · Just My Bill [12345678]'
            db.execute('CREATE TABLE plays(id INTEGER PRIMARY KEY,title TEXT,position REAL,source TEXT)')
            db.execute("INSERT INTO plays VALUES(1,?,42,'original')",(old,))
            db.commit()
            self.assertEqual(ct.history(path,False),1)
            self.assertEqual(db.execute('SELECT title FROM plays').fetchone()[0],old)
            self.assertEqual(ct.history(path,True),1)
            self.assertEqual(db.execute('SELECT * FROM plays').fetchone(),(1,'Knight Rider S01E06 · Just My Bill [12345678]',42,'original'))
            self.assertEqual(ct.history(path,True),0)
            db.close()
