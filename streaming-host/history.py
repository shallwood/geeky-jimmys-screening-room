"""Host-only history. The session lock serializes these operations."""
import os
import sqlite3
import threading
import weakref
import time
from pathlib import Path


class History:
    def __init__(self, directory=None):
        folder = directory or os.getenv('BOOTH_CACHE')
        self.db = sqlite3.connect(str(Path(folder)/'history.sqlite') if folder else ':memory:',
                                  timeout=0.25, check_same_thread=False)
        weakref.finalize(self,self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute('''CREATE TABLE IF NOT EXISTS plays(
            id INTEGER PRIMARY KEY, title TEXT, source TEXT, started INTEGER,
            updated INTEGER, position REAL, duration REAL, state TEXT)''')
        self.db.execute("""CREATE TABLE IF NOT EXISTS room(
            id INTEGER PRIMARY KEY CHECK(id=1), guest TEXT, host TEXT, code TEXT)""")
        self.active = None
        self.last = None
        self.revision = 0
        self.failed = False

    def start(self, s):
        """Keep playback durable independently of telemetry and connected viewers."""
        done = threading.Event()
        def checkpoint():
            while not done.wait(2):
                with s.lock:
                    if not done.is_set():
                        self.save(s)
        threading.Thread(target=checkpoint, name='playback-history', daemon=True).start()
        return done

    def begin(self,s):
        self.active = None
        self.last = None
        self.save(s)

    def save(self,s,closing=None):
        if not s.host_key:
            return
        pos = s.position()
        if pos <= 0 and s.anchor is None and self.active is None:
            return
        state = 'ended' if pos>=s.duration else closing or s.state
        if self.last == (state,pos):
            return
        if state=='ended':
            removed=s.library.prep.finish_low_copies(s.source_file())
            if removed:
                s.monitor.event(f'Cleared {removed} low-resolution copies at completion')
        stamp = int(time.time())
        source = str(s.catalog.get(s.title,s.path))
        try:
            row = self.active
            with self.db:
                if row is None:
                    row = self.db.execute(
                        'INSERT INTO plays(title,source,started) VALUES (?,?,?)',
                        (s.title,source,stamp)).lastrowid
                self.db.execute('UPDATE plays SET updated=?,position=?,duration=?,state=? WHERE id=?',
                                (stamp,pos,s.duration,state,row))
            self.active = row
            self.failed = False
            self.last = (state,pos)
            self.revision += 1
        except sqlite3.Error:
            if not self.failed:
                s.monitor.event('Could not save play history')
            self.failed = True

    def recent(self):
        return [dict(row) for row in self.db.execute(
            'SELECT title,updated,position,duration,state FROM plays ORDER BY id DESC LIMIT 100')]

    def progress(self):
        return {r['source']:dict(order=r["id"],position=r['position'],duration=r['duration'],ended=r['state']=='ended')
                for r in self.db.execute('SELECT * FROM plays WHERE id IN (SELECT MAX(id) FROM plays GROUP BY source)')}
