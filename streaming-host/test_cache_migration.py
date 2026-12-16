from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import migrate_media
import prepare
import worker_https
import workers


class MigrationTest(unittest.TestCase):
    def test_split(self):
        with patch.dict('os.environ',BOOTH_MEDIA_CACHE='/media-cache',BOOTH_CACHE='/booth-cache',WORKER_IP='1'):
            self.assertEqual(prepare.Preparation().cache,Path('/media-cache'))
            self.assertEqual(workers.pool(),Path('/media-cache/https-jobs'))
            self.assertEqual(worker_https.credentials(),Path('/booth-cache/worker-keys'))

    def test_move(self):
        with tempfile.TemporaryDirectory() as a,tempfile.TemporaryDirectory() as b:
            old,new=Path(a),Path(b)
            video=old/('a'*64+'.mp4')
            video.write_bytes(b'video')
            db=old/'history.sqlite'
            db.write_bytes(b'history')
            migrate_media.migrate(old,new,False)
            self.assertTrue(video.exists())
            migrate_media.migrate(old,new,True)
            self.assertFalse(video.exists())
            self.assertEqual((new/video.name).read_bytes(),b'video')
            self.assertTrue(db.exists())
            video.write_bytes(b'different')
            with self.assertRaises(ValueError):
                migrate_media.migrate(old,new,True)
            self.assertEqual(video.read_bytes(),b'different')
