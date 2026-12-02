"""Durable capture before coalescing; archive acknowledgment follows PG commit."""
from contextlib import contextmanager
from pathlib import Path
import gzip
import hashlib
import json
import os
import sqlite3
import threading
import time
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[3]
from app.lite_paths import STATE
PATH=STATE/'market-archive-outbox.sqlite3'


def packed(raw,media):
    return {'sha256':hashlib.sha256(raw).hexdigest(),'media_type':media,'compression':'gzip',
            'raw_bytes':len(raw),'data':gzip.compress(raw,compresslevel=3,mtime=0)}


class Spool:
    def __init__(self,path=PATH,clock=time.time):
        self.path=Path(path);self.clock=clock;self.lock=threading.RLock();self.ready=False
        self.failures=0;self.last_failure=None

    @contextmanager
    def connect(self):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        db=sqlite3.connect(self.path,timeout=15)
        try:
            with self.lock:
                if not self.ready:
                    db.execute('PRAGMA journal_mode=WAL')
                    db.executescript('''
                    CREATE TABLE IF NOT EXISTS payloads (sha TEXT PRIMARY KEY, media TEXT, raw_bytes INTEGER, data BLOB);
                    CREATE TABLE IF NOT EXISTS outbox (seq INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT UNIQUE, metadata TEXT, sha TEXT REFERENCES payloads(sha), claimed TEXT, expires REAL DEFAULT 0);
                    CREATE INDEX IF NOT EXISTS outbox_due ON outbox(expires,seq);
                    CREATE INDEX IF NOT EXISTS outbox_payload ON outbox(sha);
                    CREATE TABLE IF NOT EXISTS cursors (name TEXT PRIMARY KEY, value TEXT);
                    CREATE TABLE IF NOT EXISTS leases (name TEXT PRIMARY KEY, owner TEXT, expires REAL);
                    ''')
                    db.commit();os.chmod(self.path,0o600);self.ready=True
            with db:yield db
        finally:db.close()

    def put(self,meta,raw,media='application/json',event_id=None):
        payload=packed(raw,media);meta={**meta,'received_at':meta.get('received_at',self.clock())}
        meta.setdefault('observed_at',meta['received_at']);meta['payload_media_type']=media
        identity=event_id or uuid4().hex
        with self.connect() as db:
            db.execute('INSERT OR IGNORE INTO payloads VALUES (?,?,?,?)',(payload['sha256'],media,payload['raw_bytes'],payload['data']))
            db.execute('INSERT OR IGNORE INTO outbox(event_id,metadata,sha) VALUES (?,?,?)',(identity,json.dumps(meta,allow_nan=False),payload['sha256']))
        return identity,payload['sha256']

    def claim(self,owner,limit=32,max_bytes=16*1024*1024):
        with self.lock,self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            rows=db.execute('SELECT o.seq,o.event_id,o.metadata,o.sha,p.media,p.raw_bytes,p.data FROM outbox o JOIN payloads p ON p.sha=o.sha WHERE o.expires<=? ORDER BY o.seq LIMIT ?',(self.clock(),limit)).fetchall()
            chosen=[];size=0
            for row in rows:
                if chosen and size+row[5]>max_bytes:break
                chosen.append(row);size+=row[5]
            db.executemany('UPDATE outbox SET claimed=?,expires=? WHERE seq=?',[(owner,self.clock()+300,r[0]) for r in chosen])
        return [dict(seq=r[0],event_id=r[1],meta=json.loads(r[2]),payload={'sha256':r[3],'media_type':r[4],'raw_bytes':r[5],'data':r[6],'compression':'gzip'}) for r in chosen]

    def ack(self,owner,rows):
        with self.connect() as db:
            db.executemany('DELETE FROM outbox WHERE seq=? AND claimed=?',[(r['seq'],owner) for r in rows])
            for sha in {r['payload']['sha256'] for r in rows}:
                db.execute('DELETE FROM payloads WHERE sha=? AND NOT EXISTS(SELECT 1 FROM outbox WHERE sha=?)',(sha,sha))

    def retry(self,owner):
        with self.connect() as db:db.execute('UPDATE outbox SET claimed=NULL,expires=0 WHERE claimed=?',(owner,))

    def cursor(self,name,value=None):
        with self.connect() as db:
            if value is not None:db.execute('INSERT INTO cursors VALUES (?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value',(name,json.dumps(value)))
            row=db.execute('SELECT value FROM cursors WHERE name=?',(name,)).fetchone()
        return json.loads(row[0]) if row else None

    def lease(self,owner,ttl=60):
        with self.lock,self.connect() as db:
            db.execute('BEGIN IMMEDIATE');row=db.execute('SELECT owner,expires FROM leases WHERE name="export"').fetchone()
            if row and row[0]!=owner and row[1]>self.clock():return False
            db.execute('INSERT INTO leases VALUES ("export",?,?) ON CONFLICT(name) DO UPDATE SET owner=excluded.owner,expires=excluded.expires',(owner,self.clock()+ttl))
        return True

    def release(self,owner):
        with self.connect() as db:db.execute('DELETE FROM leases WHERE owner=?',(owner,))

    def record_failure(self,message):
        self.failures+=1;self.last_failure=message
        try:
            with self.connect() as db:
                row=db.execute('SELECT value FROM cursors WHERE name="capture_failures"').fetchone()
                previous=json.loads(row[0]) if row else {}
                value={'count':previous.get('count',0)+1,'message':message,'at':self.clock()}
                db.execute('INSERT INTO cursors VALUES ("capture_failures",?) ON CONFLICT(name) DO UPDATE SET value=excluded.value',(json.dumps(value),))
        except (OSError,sqlite3.Error):pass  # A failed disk cannot persist its own error.

    def status(self):
        with self.connect() as db:
            count=db.execute('SELECT COUNT(*) FROM outbox').fetchone()[0]
            size=db.execute('SELECT COALESCE(SUM(LENGTH(data)),0) FROM payloads').fetchone()[0]
            first=db.execute('SELECT metadata FROM outbox ORDER BY seq LIMIT 1').fetchone()
        failures=self.cursor('capture_failures') or {}
        return {'queued_events':count,'queued_bytes':size,'oldest_pending_at':json.loads(first[0]).get('received_at') if first else None,
                'capture_failures':max(self.failures,failures.get('count',0)),'last_capture_error':self.last_failure or failures.get('message'),'export':self.cursor('export') or {},'legacy_import':self.cursor('legacy_import') or {}}


SPOOL=Spool()
