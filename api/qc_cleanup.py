"""One-time clean-up: remove the 17 empty duplicate part records left by the 5 Dec 2026 part imports.

The parts list was imported twice (01:20 and 01:34 on 2026-12-05), so 17 part numbers have a second, empty record.
This removes only those 17 ids, and only while each one still matches what was checked by hand:
same part number, rev and created time, never edited (version 1, never approved), no child records in any module,
no attached files, no audit history, and the record that is kept for the same part number still exists.
Any id that no longer matches is left alone and the reason is written to the audit trail.

Safety: a full database backup ("..._before-duplicate-cleanup.db", under Admin > Backups) is taken first; if the
backup fails nothing is removed. Each removed record is written in full to the audit trail, and
`restore_parts(S, ids)` puts records back from it with their original ids.
Runs once per database (settings key below), on the first request the production site answers after this change is
deployed (not at start-up: the backup can take longer than a server is allowed to start). Preview deployments share
the production database, so the clean-up never runs on a preview. The result is written to the runtime log.
"""
import json
import os
import secrets
import threading
import time
import traceback

# v2 was left marked as running when its start-up run was cut off; v3 starts fresh
KEY = 'cleanup_duplicate_parts_2026_12_v3'
STALE = 15 * 60  # a 'running' mark older than this belongs to a server that was stopped, so it may be taken over
RETRY = 5 * 60   # how often one server looks again while another one holds the job
WHO = 'system (duplicate part clean-up)'

# id: (part_no, rev, created_at, id of the record that is kept)
REMOVE = {
    3: ('WACA0028387', 'AA', '2026-12-05 01:20:04', 19),
    4: ('WAXB0029650', 'AA', '2026-12-05 01:20:04', 20),
    5: ('WCXB0030022', 'AA', '2026-12-05 01:20:04', 21),
    6: ('WCXB0030023', 'AA', '2026-12-05 01:20:04', 22),
    7: ('WCXB0030030', 'AA', '2026-12-05 01:20:04', 23),
    8: ('WCXB0030031', 'AA', '2026-12-05 01:20:04', 24),
    9: ('WCXS00787', 'AF', '2026-12-05 01:20:04', 25),
    10: ('WCES0027437', 'AB', '2026-12-05 01:20:04', 26),
    11: ('WCES0027476', 'AB', '2026-12-05 01:20:04', 27),
    12: ('WCES0027867', 'AA', '2026-12-05 01:20:04', 28),
    13: ('WCES0028030', 'AA', '2026-12-05 01:20:04', 29),
    14: ('WCES0028434', 'AA', '2026-12-05 01:20:04', 30),
    15: ('WCFB0028034', 'AA', '2026-12-05 01:20:04', 31),
    16: ('WCXS0029911', 'AA', '2026-12-05 01:20:04', 32),
    17: ('WCXS0029912', 'AA', '2026-12-05 01:20:04', 1),
    18: ('WCCB0028291', 'AB', '2026-12-05 01:34:26', 2),
    33: ('WCXS0029912', 'AA', '2026-12-05 01:34:26', 1),
}


def _why_not(S, c, rid, expect):
    """None when the record is safe to remove, otherwise the reason it is kept."""
    part_no, rev, created, keep = expect
    r = c.execute('SELECT * FROM %s WHERE id=?' % S.tname('parts'), (rid,)).fetchone()
    if not r:
        return 'already gone'
    r = dict(r)
    if (r.get('part_no'), r.get('rev'), r.get('created_at')) != (part_no, rev, created):
        return 'part number, rev or created time changed'
    if int(r.get('version') or 1) != 1 or r.get('approved_at') or (r.get('updated_at') or created) != created:
        return 'record was edited or approved'
    k = c.execute('SELECT part_no, rev FROM %s WHERE id=?' % S.tname('parts'), (keep,)).fetchone()
    if not k or (k[0], k[1]) != (part_no, rev):
        return 'the record kept for this part (id %d) is missing' % keep
    for mod in S.QM.MODULES:
        if mod != 'parts' and c.execute('SELECT COUNT(*) FROM %s WHERE part_id=?' % S.tname(mod), (rid,)).fetchone()[0]:
            return 'has %s records' % mod
    if c.execute("SELECT COUNT(*) FROM files WHERE module='parts' AND record_id=?", (rid,)).fetchone()[0]:
        return 'has attached files'
    if c.execute("SELECT COUNT(*) FROM audit WHERE (module='parts' AND record_id=?) OR part_id=?", (rid, rid)).fetchone()[0]:
        return 'has audit history'
    return None


def _loads(v):
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return None


def run(S, now=None):
    """Remove the duplicates once. Returns the result dict (also saved in settings), or None if not run now."""
    if os.environ.get('VERCEL') and os.environ.get('VERCEL_ENV') != 'production':
        return None  # previews use the live database too; only the merged, production deploy may change it
    c = S.db()
    now = int(now or time.time())
    claim = json.dumps({'running': secrets.token_hex(8), 'at': now})
    row = c.execute('SELECT value FROM settings WHERE key=?', (KEY,)).fetchone()
    if row is None:  # claim the job, so two servers never run it together
        c.execute('INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)', (KEY, claim))
    else:
        old = _loads(row[0])
        if not (isinstance(old, dict) and 'running' in old and now - int(old.get('at') or 0) > STALE):
            return None  # already finished, or another server is on it now
        c.execute('UPDATE settings SET value=? WHERE key=? AND value=?', (claim, KEY, row[0]))
    c.commit()
    if c.execute('SELECT value FROM settings WHERE key=?', (KEY,)).fetchone()[0] != claim:
        return None
    try:
        result = _run(S, c)
    except Exception as e:  # saved, so it is not retried on every request; delete the setting to run it again
        result = {'error': '%s: %s' % (type(e).__name__, e)}
    c.execute('INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)', (KEY, json.dumps(result)))
    c.commit()
    return result


_lock = threading.Lock()
_state = {'finished': False, 'next': 0.0}


def maybe_run(S):
    """Called on every request. Does the work at most once, and logs what it did."""
    if _state['finished'] or time.time() < _state['next']:
        return None
    if not _lock.acquire(blocking=False):
        return None  # this server is already on it in another request
    try:
        _state['next'] = time.time() + RETRY
        try:
            result = run(S)
        except Exception:
            traceback.print_exc()
            return None
        if result is not None:
            print('duplicate part clean-up: ' + json.dumps(result, sort_keys=True), flush=True)
        if os.environ.get('VERCEL') and os.environ.get('VERCEL_ENV') != 'production':
            _state['finished'] = True
        else:
            row = S.db().execute('SELECT value FROM settings WHERE key=?', (KEY,)).fetchone()
            done = row is not None and not (isinstance(_loads(row[0]), dict) and 'running' in _loads(row[0]))
            _state['finished'] = done
        return result
    finally:
        _lock.release()


def _run(S, c):
    result = {'removed': [], 'kept': {}, 'backup': None}
    todo = {}
    for rid, expect in sorted(REMOVE.items()):
        why = _why_not(S, c, rid, expect)
        if why:
            result['kept'][rid] = why
        else:
            todo[rid] = expect
    if todo:
        try:
            result['backup'] = S.backup_now('before-duplicate-cleanup')
            path = os.path.join(S.DATA, 'backups', result['backup'])
            if not (S.os.path.exists(path) and S.os.path.getsize(path) > 0):
                raise RuntimeError('the backup %s was not found after saving' % result['backup'])
        except Exception as e:  # no confirmed backup, no deletes
            result['error'] = 'backup failed, nothing removed: %s' % e
            todo = {}
    for rid, expect in todo.items():
        why = _why_not(S, c, rid, expect)  # checked again right before the delete
        if why:
            result['kept'][rid] = why
            continue
        row = dict(c.execute('SELECT * FROM %s WHERE id=?' % S.tname('parts'), (rid,)).fetchone())
        c.execute('DELETE FROM %s WHERE id=?' % S.tname('parts'), (rid,))
        S.write_audit(WHO, 'delete', 'parts', rid, None,
                      dict(row, reason='empty duplicate of part id %d (%s rev %s)' % (expect[3], expect[0], expect[1])))
        result['removed'].append(rid)
    for rid, why in result['kept'].items():
        if why != 'already gone':
            S.write_audit(WHO, 'delete skipped', 'parts', rid, None, {'reason': why})
    return result


def restore_parts(S, ids):
    """Put removed records back, with their original ids, from the clean-up's audit entries."""
    c = S.db()
    back = []
    for rid in ids:
        a = c.execute("SELECT details FROM audit WHERE module='parts' AND record_id=? AND action='delete' AND username=? "
                      "ORDER BY id DESC LIMIT 1", (rid, WHO)).fetchone()
        if not a or c.execute('SELECT 1 FROM %s WHERE id=?' % S.tname('parts'), (rid,)).fetchone():
            continue
        row = {k: v for k, v in json.loads(a[0]).items() if k != 'reason'}
        cols = [r[1] for r in c.execute('PRAGMA table_info(%s)' % S.tname('parts')).fetchall()]
        row = {k: v for k, v in row.items() if k in cols}
        c.execute('INSERT INTO %s(%s) VALUES(%s)' % (S.tname('parts'), ','.join('"%s"' % k for k in row),
                                                    ','.join('?' * len(row))), list(row.values()))
        S.write_audit(WHO, 'restore', 'parts', rid, None, {'part_no': row.get('part_no'), 'rev': row.get('rev')})
        back.append(rid)
    c.commit()
    return back
