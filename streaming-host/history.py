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
        self.db.execute("""CREATE TABLE IF NOT EXISTS media_checks(
            source BLOB PRIMARY KEY, fingerprint TEXT NOT NULL, version INTEGER NOT NULL,
            requirement TEXT NOT NULL, video TEXT NOT NULL, audio TEXT NOT NULL,
            width INTEGER, height INTEGER, size INTEGER NOT NULL, seconds INTEGER NOT NULL)""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS media_copies(
            name TEXT PRIMARY KEY, signature TEXT, resolution TEXT)""")
        self.active = None
        self.last = None
        self.revision = 0
        self.failed = False

    # Increment when the probe fields or compatibility rules change.
    CHECK_VERSION = 1

    def media_checks(self, fingerprints):
        sources={os.fsencode(path):path for path in fingerprints}
        result={}
        stale=[]
        for row in self.db.execute('SELECT * FROM media_checks'):
            path=sources.get(row['source'])
            if path is None or row['version']!=self.CHECK_VERSION or row['fingerprint']!=fingerprints[path]:
                stale.append((row['source'],))
            else:
                result[path]={field:row[field] for field in
                              ('requirement','video','audio','width','height','size','seconds')}
        if stale:
            with self.db:
                self.db.executemany('DELETE FROM media_checks WHERE source=?',stale)
        return result

    def save_media_check(self,path,fingerprint,info):
        with self.db:
            self.db.execute("""INSERT OR REPLACE INTO media_checks
                (source,fingerprint,version,requirement,video,audio,width,height,size,seconds)
                VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (os.fsencode(path),fingerprint,self.CHECK_VERSION,info['requirement'],
                 info['video'],info['audio'],info['width'],info['height'],info['size'],info['seconds']))

    def sync_copies(self,names):
        # Only filenames generated from source fingerprints. Never load a playback path from SQLite.
        known={row[0] for row in self.db.execute('SELECT name FROM media_copies')}
        if names!=known:
            with self.db:
                self.db.executemany('DELETE FROM media_copies WHERE name=?',((n,) for n in known-names))
                self.db.executemany('INSERT INTO media_copies(name) VALUES(?)',((n,) for n in names-known))

    def note_copy(self,path,removed=False):
        try:
            with self.db:
                if removed:
                    self.db.execute('DELETE FROM media_copies WHERE name=?',(path.name,))
                else:
                    self.db.execute('INSERT OR IGNORE INTO media_copies(name) VALUES(?)',(path.name,))
        except sqlite3.Error:
            pass  # A later inventory reconciles the index with disk.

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
        return {r['source']:dict(order=r["id"],last_played=r["updated"] or r["started"],
                                 position=r['position'],duration=r['duration'],ended=r['state']=='ended')
                for r in self.db.execute('SELECT * FROM plays WHERE id IN (SELECT MAX(id) FROM plays GROUP BY source)')}
