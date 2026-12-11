"""Durable single-host queue. Monetary amounts are integer USD millionths."""
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import json
import re
import sqlite3
from time import time
from uuid import uuid4


SCHEMA = """
CREATE TABLE IF NOT EXISTS permission (
  owner TEXT PRIMARY KEY, enabled INTEGER NOT NULL,
  lot INTEGER NOT NULL, day INTEGER NOT NULL, month INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY, owner TEXT NOT NULL, case_id TEXT NOT NULL, seal TEXT NOT NULL,
  status TEXT NOT NULL, created INTEGER NOT NULL, lease_until INTEGER, lease TEXT,
  reserved INTEGER NOT NULL DEFAULT 0, spent INTEGER, charged_on TEXT,
  result TEXT, UNIQUE(owner, case_id, seal)
);
CREATE INDEX IF NOT EXISTS jobs_claim ON jobs(status,created);
CREATE INDEX IF NOT EXISTS jobs_budget ON jobs(owner,charged_on);
"""


class QueueBlocked(RuntimeError):
    pass


class AnalysisQueue:
    def __init__(self, database):
        self.path = Path(database)
        if not self.path.is_absolute() or self.path.is_symlink() or self.path.parent.stat().st_mode & 0o077:
            raise ValueError('Use an absolute path in a private persistent directory.')
        with self.transaction() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute('BEGIN IMMEDIATE')
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def authorize(self, owner, *, lot, day, month):
        if any(type(v) is not int for v in (lot, day, month)) or not 0 < lot <= min(40_000, day) or not day <= month <= 1_000_000_000:
            raise ValueError('Invalid limits.')
        with self.transaction() as db:
            db.execute('INSERT OR REPLACE INTO permission VALUES (?,1,?,?,?)', (owner, lot, day, month))

    def revoke(self, owner):
        with self.transaction() as db:
            db.execute('UPDATE permission SET enabled=0 WHERE owner=?', (owner,))

    def enabled(self, owner):
        with self.transaction() as db:
            row = db.execute('SELECT enabled FROM permission WHERE owner=?', (owner,)).fetchone()
            return bool(row and row['enabled'])

    def enqueue(self, owner, case_id, seal, *, refresh_revision=None):
        if not re.fullmatch('[0-9a-f]{32}', case_id) or not re.fullmatch('[0-9a-f]{64}', seal):
            raise ValueError('Invalid case or seal.')
        with self.transaction() as db:
            db.execute("INSERT OR IGNORE INTO jobs(id,owner,case_id,seal,status,created) VALUES (?,?,?,?,'QUEUED',?)",
                       (uuid4().hex, owner, case_id, seal, int(time())))
            if refresh_revision in (2, 3, 4, 5, 6, 7):
                db.execute("""UPDATE jobs SET status='QUEUED',lease=NULL,lease_until=NULL
                    WHERE owner=? AND case_id=? AND seal=? AND status='IMPORTED'
                    AND reserved=0 AND spent IS NULL AND charged_on IS NULL AND result IS NOT NULL
                    AND (json_extract(result,'$.recognition_revision') IS NULL
                         OR (typeof(json_extract(result,'$.recognition_revision')) = 'integer'
                             AND json_extract(result,'$.recognition_revision') BETWEEN 2 AND ? - 1))""", (owner, case_id, seal, refresh_revision))
            return dict(db.execute('SELECT * FROM jobs WHERE owner=? AND case_id=? AND seal=?',
                                   (owner, case_id, seal)).fetchone())

    def claim(self):
        now = int(time())
        with self.transaction() as db:
            db.execute("UPDATE jobs SET status='QUEUED', lease=NULL WHERE status='PREPARING' AND lease_until<=?", (now,))
            db.execute("UPDATE jobs SET status='RECONCILE' WHERE status='IN_FLIGHT' AND lease_until<=?", (now,))
            row = db.execute("SELECT * FROM jobs WHERE status='QUEUED' ORDER BY created,id LIMIT 1").fetchone()
            if not row:
                return None
            token = uuid4().hex
            db.execute("UPDATE jobs SET status='PREPARING',lease=?,lease_until=? WHERE id=?", (token, now+600, row['id']))
            return dict(row) | {'lease': token, 'status': 'PREPARING'}

    def begin_paid(self, job, ceiling):
        now = int(time())
        day = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
        if type(ceiling) is not int or ceiling <= 0:
            raise ValueError('Invalid cost.')
        with self.transaction() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=? AND status='PREPARING' AND lease=? AND lease_until>?",
                             (job['id'], job['lease'], now)).fetchone()
            if not row:
                raise QueueBlocked('LEASE_LOST')
            if row['result'] is not None:
                raise QueueBlocked('NOT_AUTHORIZED')
            grant = db.execute('SELECT * FROM permission WHERE owner=?', (row['owner'],)).fetchone()
            if not grant or not grant['enabled'] or ceiling > grant['lot']:
                raise QueueBlocked('NOT_AUTHORIZED')
            for prefix, limit in ((day, grant['day']), (day[:7], grant['month'])):
                used = db.execute('SELECT COALESCE(SUM(COALESCE(spent,reserved)),0) FROM jobs WHERE owner=? AND charged_on LIKE ?',
                                  (row['owner'], prefix+'%')).fetchone()[0]
                if used + ceiling > limit:
                    raise QueueBlocked('BUDGET_LIMIT')
            db.execute("UPDATE jobs SET status='IN_FLIGHT',reserved=?,charged_on=?,lease_until=? WHERE id=?",
                       (ceiling, day, now+600, row['id']))

    def finish(self, job, result, spent=None):
        serialized = json.dumps(result, ensure_ascii=False)
        if len(serialized.encode()) > 256_000:
            raise ValueError('Result too large.')
        with self.transaction() as db:
            row = db.execute('SELECT * FROM jobs WHERE id=? AND lease=?', (job['id'], job['lease'])).fetchone()
            if not row or row['status'] not in {'PREPARING','IN_FLIGHT','RECONCILE'}:
                raise QueueBlocked('LEASE_LOST')
            if ((row['status']=='PREPARING' and spent is not None)
                    or (row['status']!='PREPARING' and (type(spent) is not int or not 0 <= spent <= row['reserved']))):
                raise QueueBlocked('UNVERIFIED_CHARGE')
            if row['status']=='PREPARING' and row['lease_until'] <= int(time()):
                raise QueueBlocked('LEASE_LOST')
            db.execute("UPDATE jobs SET status='RESULT_READY',result=?,spent=? WHERE id=?", (serialized, spent, row['id']))

    def reject(self, job):
        with self.transaction() as db:
            db.execute("UPDATE jobs SET status='REVIEW' WHERE id=? AND lease=? AND status='PREPARING'",
                       (job['id'], job['lease']))

    def lookup(self, owner, case_id, seal):
        with self.transaction() as db:
            row = db.execute('SELECT id,status FROM jobs WHERE owner=? AND case_id=? AND seal=?',
                             (owner,case_id,seal)).fetchone()
            return dict(row) if row else None

    def ready_cases(self, owner):
        with self.transaction() as db:
            return [row['case_id'] for row in db.execute(
                "SELECT DISTINCT case_id FROM jobs WHERE owner=? AND status='RESULT_READY' ORDER BY case_id",
                (owner,))]

    def results(self, owner, case_id):
        with self.transaction() as db:
            return [dict(row) for row in db.execute("SELECT * FROM jobs WHERE owner=? AND case_id=? AND status='RESULT_READY' ORDER BY created,id", (owner,case_id))]

    def imported(self, job):
        with self.transaction() as db:
            db.execute("UPDATE jobs SET status='IMPORTED' WHERE id=? AND status='RESULT_READY'", (job['id'],))
