"""TKOT Training accounts (tkotrss.com/site/training-account.html): clients and TKOT/RSS staff sign up, log in, and see
the training orders they placed while logged in.

These accounts are NOT QualityCore users: own tables (train_*), own cookie, no way into any QualityCore company.
"Staff" is only a request until the site owner confirms it in the admin panel, because email addresses typed into the
sign-up form are not verified.

    POST /api/training/signup   {name, company, email, phone, kind: client|staff, password, website}   anyone
    POST /api/training/login    {email, password}                                                       anyone
    POST /api/training/logout
    GET  /api/training/me       -> {user: {...}|null}
    POST /api/training/registered {ref, course, people, format, total}  a portal registration, for the person's own list
    GET  /api/training/orders   -> {orders: [...]}                                                      logged in
    POST /api/training/forgot   {email}      queues a one-time link in the email outbox                 anyone
    POST /api/training/reset    {token, password}                                                       with a link
    GET  /api/training/admin/users                                                                      site owner
    PUT  /api/training/admin/users/<id>  {action: confirm|client|off|on|link}                           site owner
Standard-library Python only.
"""
import hashlib
import http.cookies
import json
import re
import secrets
import time
import urllib.parse

import qc_contact

DDL = '''
CREATE TABLE IF NOT EXISTS train_users(id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL UNIQUE, name TEXT,
    company TEXT, phone TEXT, kind TEXT DEFAULT 'client', staff_ok INTEGER DEFAULT 0, pw_hash TEXT, pw_salt TEXT,
    active INTEGER DEFAULT 1, failed INTEGER DEFAULT 0, locked_until REAL, created TEXT, last_login TEXT);
CREATE TABLE IF NOT EXISTS train_sessions(token_hash TEXT PRIMARY KEY, user_id INTEGER, created REAL, last_seen REAL);
CREATE TABLE IF NOT EXISTS train_links(token_hash TEXT PRIMARY KEY, user_id INTEGER, expires REAL, used REAL);
CREATE TABLE IF NOT EXISTS train_orders(contact_id INTEGER PRIMARY KEY, user_id INTEGER);
CREATE TABLE IF NOT EXISTS train_regs(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, created TEXT, title TEXT,
    message TEXT);
CREATE TABLE IF NOT EXISTS train_tries(id INTEGER PRIMARY KEY AUTOINCREMENT, what TEXT, ip_hash TEXT, ts REAL);
'''
COOKIE = 'tkot_training'
SESSION_DAYS = 14        # logged out after this long without a visit
LINK_HOURS = 72
PAGE = 'https://www.tkotrss.com/site/training-account.html'
# generous, because an office shares one address and everybody on the portal page may arrive through one
PER_IP_HOUR = {'signup': 40, 'login': 150, 'forgot': 10, 'reset': 40}
PORTAL = 'https://rss-portal.vercel.app'   # its Quality Training page uses these accounts (its vercel.json passes /api/account/ here)
ALL_HOUR = {'signup': 200, 'forgot': 40}                              # everybody together
MAX_FAILED, LOCK_MIN = 8, 15
_ready = {}


def ensure_tables(S):
    if not _ready.get('tables'):
        S.db().executescript(DDL)
        qc_contact.ensure_tables(S)
        _ready['tables'] = True


def _sha(t):
    return hashlib.sha256(t.encode('utf-8')).hexdigest()


def _token(h):
    try:
        m = http.cookies.SimpleCookie(h.headers.get('Cookie') or '').get(COOKIE)
    except http.cookies.CookieError:
        return ''
    return m.value if m else ''


def _cookie(tok):
    return {'Set-Cookie': '%s=%s; Path=/api; Max-Age=%d; HttpOnly; Secure; SameSite=Strict'
            % (COOKIE, tok, SESSION_DAYS * 86400 if tok else 0)}


def current(S, h):
    """The training account this browser is logged in to, or None."""
    tok = _token(h)
    if not tok:
        return None
    ensure_tables(S)
    c, t = S.db(), time.time()
    r = c.execute('SELECT u.*, s.last_seen FROM train_sessions s JOIN train_users u ON u.id=s.user_id '
                  'WHERE s.token_hash=? AND u.active=1', (_sha(tok),)).fetchone()
    if not r or t - r['last_seen'] > SESSION_DAYS * 86400:
        return None
    if t - r['last_seen'] > 3600:
        c.execute('UPDATE train_sessions SET last_seen=? WHERE token_hash=?', (t, _sha(tok)))
        c.commit()
    return dict(r)


def link_order(S, h, contact_id):
    """Called when a training order was stored: remember whose it is. Never stops the order."""
    try:
        u = current(S, h)
        if u and contact_id:
            S.db().execute('INSERT OR IGNORE INTO train_orders(contact_id, user_id) VALUES(?,?)', (contact_id, u['id']))
    except Exception as e:
        print('training order not linked to the account: %s' % e)


def _public(u):
    return {'name': u['name'], 'company': u['company'], 'email': u['email'], 'phone': u['phone'],
            'kind': u['kind'], 'staff_ok': bool(u['staff_ok'])}


def _start(S, uid):
    tok, t, c = secrets.token_urlsafe(32), time.time(), S.db()
    c.execute('DELETE FROM train_sessions WHERE last_seen<?', (t - SESSION_DAYS * 86400,))
    c.execute('INSERT INTO train_sessions(token_hash, user_id, created, last_seen) VALUES(?,?,?,?)', (_sha(tok), uid, t, t))
    c.execute('UPDATE train_users SET failed=0, locked_until=NULL, last_login=? WHERE id=?', (S.now(), uid))
    c.commit()
    return tok


def _too_many(S, h, what):
    c, t, ip = S.db(), time.time(), qc_contact._ip_hash(h)
    c.execute('DELETE FROM train_tries WHERE ts<?', (t - 3600,))
    mine = c.execute('SELECT COUNT(*) FROM train_tries WHERE what=? AND ip_hash=?', (what, ip)).fetchone()[0]
    full = what in ALL_HOUR and c.execute('SELECT COUNT(*) FROM train_tries WHERE what=?', (what,)).fetchone()[0] >= ALL_HOUR[what]
    if mine >= PER_IP_HOUR[what] or full:
        return True
    c.execute('INSERT INTO train_tries(what, ip_hash, ts) VALUES(?,?,?)', (what, ip, t))
    c.commit()
    return False


def _new_link(S, uid):
    tok, c, t = secrets.token_urlsafe(32), S.db(), time.time()
    c.execute('UPDATE train_links SET used=? WHERE user_id=? AND used IS NULL', (t, uid))
    c.execute('INSERT INTO train_links(token_hash, user_id, expires) VALUES(?,?,?)', (_sha(tok), uid, t + LINK_HOURS * 3600))
    c.commit()
    return PAGE + '#reset=' + tok   # after the #, so the token never reaches a server log


def _queue(S, kind, to, subject, body, link=''):
    """Into the account-email outbox. Holds no text a visitor typed (only their address, as the recipient)."""
    import qc_mail
    qc_mail.ensure_tables(S)
    c = S.db()
    if kind == 'training_reset':   # a newer link replaces an unsent older one
        c.execute("UPDATE mail_outbox SET status='failed', link='', body='', note='replaced by a newer link' "
                  "WHERE kind=? AND status='waiting' AND to_email=?", (kind, to))
    elif c.execute("SELECT 1 FROM mail_outbox WHERE kind=? AND status='waiting' AND to_email=?", (kind, to)).fetchone():
        return
    c.execute('INSERT INTO mail_outbox(kind, user_id, to_email, to_name, subject, body, link, status, created, created_by) '
              "VALUES(?, NULL, ?, '', ?, ?, ?, 'waiting', ?, 'website')", (kind, to, subject, body, link, S.now()))
    c.commit()


def _signup(S, h, d):
    if qc_contact._clean(d.get('website'), 200):   # hidden field only robots fill in
        return 200, {'ok': True, 'user': None}, None
    f = {k: qc_contact._clean(d.get(k), n) for k, n in (('name', 120), ('company', 160), ('phone', 40), ('email', 200))}
    email, kind, pw = f['email'].lower(), d.get('kind'), d.get('password')
    miss = []
    if not f['name']:
        miss.append('your name')
    if kind not in ('client', 'staff'):
        miss.append('whether you are a client or TKOT / RSS staff')
    if not qc_contact.EMAIL_RE.match(email):
        miss.append('a valid email')
    if len(re.sub(r'\D', '', f['phone'])) < 7:
        miss.append('a phone number')
    if miss:
        return 400, {'error': 'Please add ' + ', '.join(miss) + '.'}, None
    if not isinstance(pw, str) or len(pw) > 200:
        return 400, {'error': 'Please choose a password.'}, None
    if S.pw_problem(pw):
        return 400, {'error': S.pw_problem(pw)}, None
    if _too_many(S, h, 'signup'):
        return 429, {'error': 'Too many sign-ups were made just now. Please try again later.'}, None
    c = S.db()
    taken = (409, {'error': 'There is already an account with this email. Log in, or use "Forgot your password?".'}, None)
    if c.execute('SELECT 1 FROM train_users WHERE email=?', (email,)).fetchone():
        return taken
    hp, salt = S.hash_pw(pw)
    cur = c.execute('INSERT OR IGNORE INTO train_users(email, name, company, phone, kind, pw_hash, pw_salt, created) '
                    'VALUES(?,?,?,?,?,?,?,?)', (email, f['name'], f['company'], f['phone'], kind, hp, salt, S.now()))
    if cur.rowcount == 0:   # the same email signed up at the same moment
        return taken
    c.commit()
    u = dict(c.execute('SELECT * FROM train_users WHERE email=?', (email,)).fetchone())
    if kind == 'staff':
        _queue(S, 'training_staff', qc_contact.NOTIFY_TO[0][0], 'A training account is waiting for your confirmation',
               'Hi Derek,\n\nSomeone signed up for TKOT Training as TKOT / RSS staff. Confirm or decline it in the admin '
               'panel, under Training accounts:\nhttps://www.tkotrss.com/site/admin.html#training-accounts\n\n- TKOT website')
    return 200, {'ok': True, 'user': _public(u)}, _cookie(_start(S, u['id']))


def _login(S, h, d):
    email, pw = qc_contact._clean(d.get('email'), 200).lower(), d.get('password')
    if not email or not isinstance(pw, str) or not pw or len(pw) > 200:
        return 400, {'error': 'Please enter your email and password.'}, None
    if _too_many(S, h, 'login'):
        return 429, {'error': 'Too many attempts. Please try again in an hour, or call 226-280-5733.'}, None
    c, t = S.db(), time.time()
    bad = (401, {'error': 'That email and password do not match a training account. After %d wrong tries an account is '
                          'locked for %d minutes.' % (MAX_FAILED, LOCK_MIN)}, None)
    u = c.execute('SELECT * FROM train_users WHERE email=?', (email,)).fetchone()
    if not u:
        S.hash_pw(pw)   # same time as a real check, so an address cannot be probed by timing
        return bad
    right = S.check_pw(pw, u['pw_hash'], u['pw_salt'])
    if (u['locked_until'] or 0) > t:
        return bad
    if not right:
        n = (u['failed'] or 0) + 1
        lock = n >= MAX_FAILED
        c.execute('UPDATE train_users SET failed=?, locked_until=? WHERE id=?',
                  (0 if lock else n, t + LOCK_MIN * 60 if lock else None, u['id']))
        c.commit()
        return bad
    if not u['active']:
        return 403, {'error': 'This account is turned off. Please call 226-280-5733.'}, None
    return 200, {'ok': True, 'user': _public(u)}, _cookie(_start(S, u['id']))


def _forgot(S, h, d):
    email = qc_contact._clean(d.get('email'), 200).lower()
    if not qc_contact.EMAIL_RE.match(email):
        return 400, {'error': 'Please enter your email.'}, None
    if _too_many(S, h, 'forgot'):
        return 429, {'error': 'Too many requests. Please try again later, or call 226-280-5733.'}, None
    u = S.db().execute('SELECT id FROM train_users WHERE email=? AND active=1', (email,)).fetchone()
    if u:
        link = _new_link(S, u['id'])
        _queue(S, 'training_reset', email, 'Your TKOT Training password',
               'Hello,\n\nSomeone asked for a new password for the TKOT Training account with this email address.\n\n'
               'Choose a new password here (the link works once, for %d hours):\n%s\n\n'
               'If it was not you, ignore this email; your password stays the same.\n\nTKOT & RSS International\n'
               '226-280-5733' % (LINK_HOURS, link), link)
    return 200, {'ok': True}, None   # the same answer whether or not there is an account


def _reset(S, h, d):
    tok, pw = str(d.get('token') or '')[:100], d.get('password')
    if _too_many(S, h, 'reset'):
        return 429, {'error': 'Too many attempts. Please try again later.'}, None
    c, t = S.db(), time.time()
    r = c.execute('SELECT l.user_id, u.active FROM train_links l JOIN train_users u ON u.id=l.user_id WHERE l.token_hash=? '
                  'AND l.used IS NULL AND l.expires>?', (_sha(tok), t)).fetchone()
    if not r or not r['active']:
        return 410, {'error': 'This link was already used or is too old. Ask for a new one.'}, None
    if not isinstance(pw, str) or len(pw) > 200 or S.pw_problem(pw):
        return 400, {'error': S.pw_problem(pw if isinstance(pw, str) else '') or 'Password is too long.'}, None
    hp, salt = S.hash_pw(pw)
    if c.execute('UPDATE train_links SET used=? WHERE token_hash=? AND used IS NULL', (t, _sha(tok))).rowcount == 0:
        return 410, {'error': 'This link was already used. Ask for a new one.'}, None
    c.execute('UPDATE train_users SET pw_hash=?, pw_salt=? WHERE id=?', (hp, salt, r['user_id']))
    c.execute('DELETE FROM train_sessions WHERE user_id=?', (r['user_id'],))
    c.commit()
    u = c.execute('SELECT * FROM train_users WHERE id=?', (r['user_id'],)).fetchone()
    return 200, {'ok': True, 'user': _public(u)}, _cookie(_start(S, u['id']))


def _admin(S, h, method, p, d):
    if not h._is_owner():
        return 403, {'error': 'Only the site owner can manage training accounts.'}, None
    c = S.db()
    if method == 'GET' and p == '/api/training/admin/users':
        rows = c.execute('SELECT id, email, name, company, phone, kind, staff_ok, active, created, last_login, '
                         '(SELECT COUNT(*) FROM train_orders o WHERE o.user_id=train_users.id) AS orders '
                         'FROM train_users ORDER BY id DESC LIMIT 1000').fetchall()
        return 200, {'users': [dict(r) for r in rows]}, None
    m = re.match(r'^/api/training/admin/users/(\d+)$', p)
    if method != 'PUT' or not m:
        return 404, {'error': 'Not found.'}, None
    sess = h.session()
    h.csrf_ok(sess)
    uid, act = int(m.group(1)), d.get('action')
    if not c.execute('SELECT 1 FROM train_users WHERE id=?', (uid,)).fetchone():
        return 404, {'error': 'Account not found.'}, None
    sql = {'confirm': "UPDATE train_users SET kind='staff', staff_ok=1 WHERE id=?",
           'client': "UPDATE train_users SET kind='client', staff_ok=0 WHERE id=?",
           'off': 'UPDATE train_users SET active=0 WHERE id=?',
           'on': 'UPDATE train_users SET active=1, failed=0, locked_until=NULL WHERE id=?'}.get(act)
    out = {'ok': True}
    if act == 'link':
        out['link'] = _new_link(S, uid)
    elif sql:
        c.execute(sql, (uid,))
        if act == 'off':
            c.execute('DELETE FROM train_sessions WHERE user_id=?', (uid,))
    else:
        return 400, {'error': 'Unknown action.'}, None
    S.write_audit(sess['user']['username'], 'training account ' + act, 'train_users', uid, None, {}, '')
    c.commit()
    return 200, out, None


def handle(S, h, method):
    p = urllib.parse.urlsplit(h.path).path.rstrip('/')
    if not p.startswith('/api/training/'):
        return False
    try:
        status, body, headers = _handle(S, h, method, p)
    except S.ApiError as e:
        status, body, headers = e.status, {'error': e.msg}, None
    h.send(status, body, headers=headers)
    return True


def _handle(S, h, method, p):
    n = int(h.headers.get('Content-Length') or 0)
    if n > 10000:
        return 413, {'error': 'Request too large.'}, None
    raw = h.rfile.read(n) if n else b''
    d = {}
    if method != 'GET':
        if not qc_contact._origin_ok(h) and h.headers.get('Origin') != PORTAL:
            return 403, {'error': 'Cross-site request blocked.'}, None
        if 'application/json' not in (h.headers.get('Content-Type') or '').lower():
            return 415, {'error': 'Bad request.'}, None
        try:
            d = json.loads(raw.decode('utf-8') or '{}')
        except ValueError:
            d = None
        if not isinstance(d, dict):
            return 400, {'error': 'Bad request.'}, None
    ensure_tables(S)
    if p.startswith('/api/training/admin/'):
        return _admin(S, h, method, p, d)
    if method == 'GET':
        u = current(S, h)
        if p == '/api/training/me':
            return 200, {'user': _public(u) if u else None}, None
        if p == '/api/training/orders':
            if not u:
                return 401, {'error': 'Please log in.'}, None
            rows = S.db().execute('SELECT w.id, w.created, w.message, w.status FROM train_orders o JOIN web_contacts w '
                                  'ON w.id=o.contact_id WHERE o.user_id=? ORDER BY w.id DESC LIMIT 100', (u['id'],)).fetchall()
            regs = S.db().execute('SELECT created, title, message FROM train_regs WHERE user_id=? ORDER BY id DESC LIMIT 100',
                                  (u['id'],)).fetchall()
            out = [dict(r) for r in rows] + [dict(r, status='new') for r in regs]
            return 200, {'orders': sorted(out, key=lambda o: str(o['created']), reverse=True)}, None
    if method == 'POST':
        act = {'/api/training/signup': _signup, '/api/training/login': _login, '/api/training/forgot': _forgot,
               '/api/training/reset': _reset}.get(p)
        if act:
            return act(S, h, d)
        if p == '/api/training/registered':   # shown only to this person; the real registration is in the portal
            u = current(S, h)
            if not u:
                return 401, {'error': 'Please log in.'}, None
            v = {k: qc_contact._clean(d.get(k), 200) for k in ('ref', 'course', 'people', 'format', 'total')}
            c = S.db()
            if c.execute('SELECT COUNT(*) FROM train_regs WHERE user_id=?', (u['id'],)).fetchone()[0] < 500:
                c.execute('INSERT INTO train_regs(user_id, created, title, message) VALUES(?,?,?,?)', (u['id'], S.now(), v['course'],
                          'Reference: %(ref)s\nCourse: %(course)s\nPeople: %(people)s\nFormat: %(format)s\nTOTAL: %(total)s' % v))
                c.commit()
            return 200, {'ok': True}, None
        if p == '/api/training/logout':
            c = S.db()
            c.execute('DELETE FROM train_sessions WHERE token_hash=?', (_sha(_token(h)),))
            c.commit()
            return 200, {'ok': True}, _cookie('')
    return 404, {'error': 'Not found.'}, None
