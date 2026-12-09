"""Shared, persistent per-user notification throttle for signal senders.

A claim precedes network delivery: ambiguous retries may repeat message data,
but never intentionally repeat its mention. Both processes on the same host
use this database, including across restarts.
"""
import os
from contextlib import closing
from pathlib import Path
import sqlite3
import time


def claim_mention(user_id, event_key, now=None, cooldown=60):
    now = time.time() if now is None else now
    path = Path(os.environ.get('SIGNAL_MENTION_DB', str(Path.home()/'.local'/'state'/'signal-mentions.sqlite')))
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS users (id TEXT PRIMARY KEY, last_ping REAL NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS claims (user TEXT, event TEXT, created REAL, PRIMARY KEY(user,event))')
        db.execute('BEGIN IMMEDIATE')
        key = str(user_id)
        if db.execute('SELECT 1 FROM claims WHERE user=? AND event=?', (key,event_key)).fetchone():
            return False
        db.execute('INSERT INTO claims VALUES (?,?,?)', (key,event_key,now))
        prior = db.execute('SELECT last_ping FROM users WHERE id=?',(key,)).fetchone()
        if prior and now-prior[0] < cooldown:
            return False
        db.execute('INSERT OR REPLACE INTO users VALUES (?,?)',(key,now))
        return True
