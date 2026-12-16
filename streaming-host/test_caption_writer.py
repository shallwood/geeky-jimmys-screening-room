import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
import caption_writer as writer
from test_subtitles import VTT
import subtitles


class WriterTests(unittest.TestCase):
    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            movie=root/'Movie (2025).mkv'
            movie.write_bytes(b'original')
            client,server=socket.socketpair()
            class Connected(socket.socket):
                def connect(self,address):
                    pass
            with server, patch.object(writer.socket,'socket',return_value=Connected(fileno=client.detach())), patch.object(writer,'save',side_effect=lambda p,c,d,save=writer.save:save(p,c,d,[root])):
                task=threading.Thread(target=writer.handle,args=(server,),daemon=True)
                task.start()
                writer.send(movie,'en',VTT)
                task.join(2)
            side=root/'Movie (2025).en.vtt'
            self.assertEqual(side.read_bytes(),VTT)
            self.assertIn((side,0),subtitles.sources(movie,'fr')['en'])
            with self.assertRaises(FileExistsError):
                writer.save(movie,'en',VTT.replace(b'Hello',b'Other'),[root])
            self.assertEqual(side.read_bytes(),VTT)
            self.assertEqual(movie.read_bytes(),b'original')

    def test_rejections(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            movie=root/'Movie.mp4'
            movie.touch()
            (root/'link').symlink_to(root)
            for path in (root/'link'/movie.name,root/'..'/root.name/movie.name,root.parent/movie.name):
                with self.assertRaises((OSError,ValueError)):
                    writer.save(path,'en',VTT,[root])
            with self.assertRaises(ValueError):
                writer.save(movie,'en',b'bad',[root])
            self.assertFalse(list(root.glob('*.vtt')))
