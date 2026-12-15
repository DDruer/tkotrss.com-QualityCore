"""QualityCore cloud edition: keeps companies apart where QualityCore's own server shares things between them.

Each company already has its own registers, settings, attachments, drawings and audit trail (api/qc_company.py).
What every company shares is the sign-in: the users table, the role definitions, sign-in sessions and the
whole-database backups. This module answers or checks those requests first, so that from inside a company:

- the people lists (pickers /api/users, "who is online" /api/online, Admin > Users, Admin > Sign-ins) show only
  the people who may open that company;
- an administrator can change, reset, sign out or delete a person only when every company that person can open is
  one the administrator can open too, and never the owner;
- the role definitions, the whole-database backups and the server details are the owner's (they span every company);
- role head-counts count only the company's own people.

Called from api/index.py before QualityCore's own server answers. Standard-library Python only.
"""
import json
import time
import datetime as dt
import urllib.parse

import qc_company as CO
import qc_mail

OWNER_ONLY = 'Only the QualityCore owner can do this: it applies to every company.'


def _path(h):
    return urllib.parse.urlsplit(h.path).path.rstrip('/')


def _scope(S):
    """The user ids of the company this request works in (None outside a company)."""
    comp = CO.current()
    return CO.members(S, comp['id']) if comp else None


def _in(ids):
    ids = sorted(int(x) for x in ids) or [-1]
    return '(%s)' % ','.join(str(x) for x in ids)


def _drain(h):
    """Read the request body before refusing, so the connection is left clean for the next request."""
    try:
        n = int(h.headers.get('Content-Length') or 0)
        if 0 < n <= 40 * 1024 * 1024:
            h.rfile.read(n)
    except Exception:
        pass


def handle(S, h, method):
    """Returns True when the request was answered here; False lets QualityCore's own server answer it
    (after the checks below passed)."""
    try:
        return _handle(S, h, method)
    except S.ApiError:
        if method in ('POST', 'PUT', 'DELETE'):
            _drain(h)
        raise


def _session(S, h, method):
    if method != 'GET':
        h.origin_ok()
    sess = h.session()
    if method != 'GET':
        h.csrf_ok(sess)
    if sess['user']['must_change']:
        raise S.ApiError(403, 'You must change your password first.')
    return sess


def _handle(S, h, method):
    p = _path(h)
    if not (p in ('/api/users', '/api/online') or p.startswith('/api/admin/')):
        return False
    if CO.current() is None:
        return False   # signed out or no company: QualityCore's own answer (sign in / no access) stands
    sess = _session(S, h, method)
    uid = sess['user']['id']
    owner = CO.is_owner(S, uid)
    scope = _scope(S)
    with CO.use(None):
        c = S.db()

        # ---- people pickers and "who is online": this company's people only
        if p == '/api/users' and method == 'GET':
            rows = c.execute('SELECT username, full_name, department FROM users WHERE active=1 AND id IN %s '
                             'ORDER BY full_name' % _in(scope)).fetchall()
            h.send(200, [dict(r) for r in rows])
            return True
        if p == '/api/online':
            rows = c.execute('SELECT DISTINCT u.username, u.full_name FROM sessions s JOIN users u ON u.id=s.user_id '
                             'WHERE s.last_seen > ? AND u.id IN %s' % _in(scope), (time.time() - 300,)).fetchall()
            h.send(200, [dict(r) for r in rows])
            return True

        if not sess['admin']:
            return False   # QualityCore's own server refuses: administrator only

        parts = [x for x in p[len('/api/admin/'):].split('/') if x]
        what = parts[0] if parts else ''

        # ---- Admin > Users
        if what == 'users':
            if method == 'GET' and len(parts) == 1:
                rows = c.execute('SELECT u.id, u.username, u.full_name, u.email, u.department, u.role_id, r.name role, '
                                 'u.active, u.must_change, u.last_login, u.locked_until, u.created_at FROM users u '
                                 'LEFT JOIN roles r ON r.id=u.role_id WHERE u.id IN %s ORDER BY u.username' % _in(scope)).fetchall()
                ax = CO.Access(S)
                out = []
                for r in rows:
                    d = dict(r)
                    d['manageable'] = ax.manages(uid, d['id'])
                    d['owner'] = d['id'] in ax.owners
                    out.append(d)
                h.send(200, out)
                return True
            if len(parts) >= 2 and method in ('PUT', 'DELETE', 'POST'):
                target = _int(S, parts[1])
                if target not in scope and not owner:
                    raise S.ApiError(404, 'User not found.')
                if not CO.manages(S, uid, target):
                    raise S.ApiError(403, 'This person also works in a company you do not manage. Ask the QualityCore owner.')
            return False   # adding a person (POST /admin/users) is fine: they get this company (api/index.py)

        # ---- Admin > Roles: the definitions are shared by every company
        if what == 'roles':
            if method == 'GET':
                out = []
                for r in c.execute('SELECT * FROM roles ORDER BY id').fetchall():
                    d = dict(r)
                    d['perms'] = json.loads(d.get('perms') or '{}')
                    d['users'] = c.execute('SELECT COUNT(*) FROM users WHERE role_id=? AND id IN %s' % _in(scope), (r['id'],)).fetchone()[0]
                    out.append(d)
                h.send(200, out)
                return True
            if not owner:
                raise S.ApiError(403, 'Roles are shared by every company. ' + OWNER_ONLY)
            return False

        # ---- Admin > Sign-ins (sessions)
        if what == 'sessions':
            if method == 'DELETE' and len(parts) > 1:
                target = _int(S, parts[1])
                if (target not in scope and not owner) or not CO.manages(S, uid, target):
                    raise S.ApiError(403, 'This person also works in a company you do not manage. Ask the QualityCore owner.')
                return False
            rows = c.execute('SELECT u.id user_id, u.username, u.full_name, s.ip, s.created, s.last_seen, s.agent FROM sessions s '
                             'JOIN users u ON u.id=s.user_id WHERE u.id IN %s ORDER BY s.last_seen DESC' % _in(scope)).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d['last_seen'] = dt.datetime.fromtimestamp(d['last_seen']).replace(microsecond=0).isoformat(sep=' ')
                out.append(d)
            h.send(200, out)
            return True

        # ---- whole-database backups and server details span every company
        if what in ('backups', 'info') and not owner:
            raise S.ApiError(403, 'Backups hold every company. ' + OWNER_ONLY)
    return False


def _int(S, v):
    try:
        return int(v)
    except (TypeError, ValueError):
        raise S.ApiError(400, 'Bad user id.')



# ------------------------------------------------------------------ account emails: the owner's
# The outbox holds every company's account emails and they go out from the owner's own mailbox, so the connector's
# list_waiting_emails / mark_email_sent (api/qc_mcp.py -> qc_mail.waiting / qc_mail.mark) answer the owner only.
_waiting, _mark = qc_mail.waiting, qc_mail.mark


def _owner_only(S):
    if not CO.is_owner(S, CO.current_user()):
        raise S.ApiError(403, 'Only the QualityCore owner can send account emails: they hold every company\'s.')


def _owner_waiting(S):
    _owner_only(S)
    return _waiting(S)


def _owner_mark(S, *a, **kw):
    _owner_only(S)
    return _mark(S, *a, **kw)


qc_mail.waiting, qc_mail.mark = _owner_waiting, _owner_mark
