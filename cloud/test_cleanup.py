"""Test of the one-time duplicate-part clean-up (api/qc_cleanup.py) against a throw-away local SQLite database.
Run: python3 cloud/test_cleanup.py      (standard-library Python only; touches no shared data)
"""
import json
import os
import sqlite3
import sys
import tempfile
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
sys.path.insert(0, os.path.join(ROOT, 'api'))
import qc_cloud  # noqa: E402
import qc_cleanup  # noqa: E402

DB = os.path.join(tempfile.mkdtemp(), 'qc_test.db')


def factory():
    c = sqlite3.connect(DB, timeout=30, check_same_thread=False, isolation_level=None)
    c.row_factory = sqlite3.Row
    return c


S = qc_cloud.setup(os.path.join(ROOT, 'qualitycore-web', 'index.html'), factory)
c = S.db()
P = S.tname('parts')
# start-up no longer runs it (the backup can outlast a server's start-up time)
assert c.execute('SELECT COUNT(*) FROM settings WHERE key=?', (qc_cleanup.KEY,)).fetchone()[0] == 0
# an empty database: the first request's run finds nothing to do and writes no audit noise
assert qc_cleanup.run(S)['removed'] == []
assert c.execute("SELECT COUNT(*) FROM audit WHERE username=?", (qc_cleanup.WHO,)).fetchone()[0] == 0

# the 33 parts as they are in the shared database
keep = {1: ('WCXS0029912', 'AA', '2026-11-01 10:00:00'), 2: ('WCCB0028291', 'AB', '2026-11-01 10:00:00')}
for rid, (pn, rev, created, kid) in qc_cleanup.REMOVE.items():
    if kid not in keep:
        keep[kid] = (pn, rev, '2026-12-05 01:34:26')
for rid, (pn, rev, created) in list(keep.items()) + [(r, v[:3]) for r, v in qc_cleanup.REMOVE.items()]:
    c.execute('INSERT INTO %s(id, part_no, rev, name, version, created_by, created_at, updated_by, updated_at) '
              'VALUES(?,?,?,?,1,?,?,?,?)' % P, (rid, pn, rev, 'name %d' % rid, 'DDruer', created, 'DDruer', created))
assert c.execute('SELECT COUNT(*) FROM %s' % P).fetchone()[0] == 33
# data on the records that stay
c.execute('INSERT INTO %s(part_id, version) VALUES(1, 1)' % S.tname('characteristics'))
c.execute('INSERT INTO %s(part_id, version) VALUES(30, 1)' % S.tname('characteristics'))
c.execute("INSERT INTO files(module, record_id, filename) VALUES('parts', 1, 'drawing.pdf')")
# three duplicates that changed after they were checked: they must be left alone
c.execute('INSERT INTO %s(part_id, version) VALUES(4, 1)' % S.tname('pfmea'))
c.execute("INSERT INTO files(module, record_id, filename) VALUES('parts', 5, 'x.pdf')")
c.execute("UPDATE %s SET version=2, updated_at='2026-12-12 09:00:00' WHERE id=6" % P)

# a preview deployment shares the live database, so it must do nothing at all
os.environ['VERCEL'], os.environ['VERCEL_ENV'] = '1', 'preview'
c.execute('DELETE FROM settings WHERE key=?', (qc_cleanup.KEY,))
assert qc_cleanup.run(S) is None
assert c.execute('SELECT COUNT(*) FROM settings WHERE key=?', (qc_cleanup.KEY,)).fetchone()[0] == 0
assert c.execute('SELECT COUNT(*) FROM %s' % P).fetchone()[0] == 33
assert qc_cleanup.maybe_run(S) is None and c.execute('SELECT COUNT(*) FROM settings WHERE key=?', (qc_cleanup.KEY,)).fetchone()[0] == 0
qc_cleanup._state.update(finished=False, next=0.0)
os.environ['VERCEL_ENV'] = 'production'

# no backup, no deletes (the cloud backup reads Turso results, so it fails against this local SQLite file)
c.execute('DELETE FROM settings WHERE key=?', (qc_cleanup.KEY,))
res = qc_cleanup.run(S)
assert res['removed'] == [] and res['error'].startswith('backup failed'), res
assert c.execute('SELECT COUNT(*) FROM %s' % P).fetchone()[0] == 33
c.execute('DELETE FROM audit')

# a backup that reports success but cannot be found afterwards: still no deletes
S.backup_now = lambda tag='auto': 'qualitycore_missing_%s.db' % tag
c.execute('DELETE FROM settings WHERE key=?', (qc_cleanup.KEY,))
res = qc_cleanup.run(S)
assert res['removed'] == [] and 'not found' in res['error'], res
assert c.execute('SELECT COUNT(*) FROM %s' % P).fetchone()[0] == 33
c.execute('DELETE FROM audit')


def good_backup(tag='auto'):
    name = 'qualitycore_test_%s.db' % tag
    with S.open(os.path.join(S.DATA, 'backups', name), 'wb') as fh:
        fh.write(b'snapshot')
    return name


S.backup_now = good_backup
# another server is on it right now: leave it alone
c.execute('INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)',
          (qc_cleanup.KEY, json.dumps({'running': 'other', 'at': int(time.time())})))
assert qc_cleanup.run(S) is None
assert c.execute('SELECT COUNT(*) FROM %s' % P).fetchone()[0] == 33
# a mark left by a server that was stopped mid-run (no time, as the first version wrote it): taken over
c.execute('INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)', (qc_cleanup.KEY, json.dumps({'running': 'stopped'})))
qc_cleanup._state.update(finished=False, next=0.0)
res = qc_cleanup.maybe_run(S)
print(json.dumps(res, indent=1))
assert sorted(res['removed']) == sorted(set(qc_cleanup.REMOVE) - {4, 5, 6}), res
assert set(res['kept']) == {4, 5, 6}, res
assert res['backup'] and 'before-duplicate-cleanup' in res['backup']
left = {r[0] for r in c.execute('SELECT id FROM %s' % P).fetchall()}
assert left == set(keep) | {4, 5, 6}, left
assert c.execute('SELECT COUNT(*) FROM %s WHERE part_id IN (1,30)' % S.tname('characteristics')).fetchone()[0] == 2
assert c.execute("SELECT COUNT(*) FROM audit WHERE username=? AND action='delete'", (qc_cleanup.WHO,)).fetchone()[0] == 14
assert c.execute("SELECT COUNT(*) FROM audit WHERE username=? AND action='delete skipped'", (qc_cleanup.WHO,)).fetchone()[0] == 3
# runs once only
assert qc_cleanup.run(S) is None
assert qc_cleanup._state['finished'] and qc_cleanup.maybe_run(S) is None
# a removed record can be put back with its id and fields
assert qc_cleanup.restore_parts(S, [17]) == [17]
r = dict(c.execute('SELECT * FROM %s WHERE id=17' % P).fetchone())
assert (r['part_no'], r['rev'], r['created_at'], r['name']) == ('WCXS0029912', 'AA', '2026-12-05 01:20:04', 'name 17'), r
assert qc_cleanup.restore_parts(S, [17]) == []  # already back
print('cleanup test OK')
