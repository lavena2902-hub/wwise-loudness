"""Bounded cache of file measurements, never of Wwise gains or routed Output."""
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import threading


SCHEMA = 1
MAX_ENTRIES = 10000


def fingerprint(path):
    """Detect replacement, edits and truncation, including subsecond edits."""
    canonical = os.path.normcase(os.path.realpath(path))
    stat = os.stat(canonical)
    return [canonical, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]


def engine_identity(path):
    try:
        return fingerprint(path)
    except OSError:
        return [os.path.normcase(os.path.abspath(path))]


def default_path():
    override = os.environ.get('WWISE_AUDIO_CACHE_PATH')
    if override:
        return Path(override)
    return Path(os.environ.get('LOCALAPPDATA', Path.home() / '.cache')) / 'WwiseLoudness' / 'audio-cache.sqlite3'


class MeasurementCache:
    """SQLite access is optional and fails open if the cache is unavailable."""
    def __init__(self, path=None):
        self.lock = threading.Lock()
        self.db = None
        self.writes = 0
        try:
            path = Path(path) if path is not None else default_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(path, timeout=.05, check_same_thread=False)
            self.db.execute('PRAGMA journal_mode=WAL')
            self.db.execute('PRAGMA synchronous=NORMAL')
            self.db.execute('PRAGMA wal_autocheckpoint=128')
            self.db.execute('CREATE TABLE IF NOT EXISTS measurements '
                            '(key TEXT PRIMARY KEY, value TEXT NOT NULL, updated INTEGER NOT NULL)')
            self.db.commit()
        except (OSError, sqlite3.Error):
            self.close()

    @staticmethod
    def key(file_signature, engine, padding=None):
        params = [SCHEMA, 'ebur128-truepeak-m-i-v1', file_signature, engine, padding]
        return hashlib.sha256(json.dumps(params, ensure_ascii=True, separators=(',', ':')).encode()).hexdigest()

    def get(self, key):
        if self.db is None:
            return None
        try:
            with self.lock:
                row = self.db.execute('SELECT value FROM measurements WHERE key=?', (key,)).fetchone()
            value = json.loads(row[0]) if row else None
            if not isinstance(value, dict) or value.get('error'):
                return None
            for name in ('max_m', 'integrated', 'peak', 'dur', 'pad_bias'):
                number = value.get(name)
                if number is not None and (not isinstance(number, (int, float)) or not math.isfinite(number)):
                    return None
            return value
        except (sqlite3.Error, ValueError, TypeError):
            return None

    def put(self, key, value):
        # Do not preserve failures; missing decoders/files may be fixed later.
        if self.db is None or value.get('error') or all(value.get(k) is None for k in ('max_m', 'integrated')):
            return
        try:
            payload = json.dumps(value, allow_nan=False, separators=(',', ':'))
            with self.lock:
                self.db.execute('INSERT OR REPLACE INTO measurements VALUES (?, ?, unixepoch())', (key, payload))
                self.writes += 1
                if self.writes % 128 == 0:
                    self.db.execute('DELETE FROM measurements WHERE key IN '
                                    '(SELECT key FROM measurements ORDER BY updated DESC, rowid DESC LIMIT -1 OFFSET ?)',
                                    (MAX_ENTRIES,))
                self.db.commit()
        except (sqlite3.Error, ValueError, TypeError):
            pass

    def close(self):
        if self.db is not None:
            try:
                self.db.close()
            except sqlite3.Error:
                pass
            self.db = None
