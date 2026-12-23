"""TKOT Training accounts (tkotrss.com/site/training-account.html): clients, employees, company profile
admins and TKOT/RSS staff sign up, log in, and see the training orders they placed while logged in.

These accounts are NOT QualityCore users: own tables (train_*), own cookie, no way into any QualityCore company.
New accounts wait for a training administrator. The master training account, and any account marked admin,
can approve employees, review new user requests, and keep company and AIAG customer/user profiles.

    POST /api/training/signup   {name, company, email, phone, kind, role, title, department, password, website}
    POST /api/training/login    {email, password}
    POST /api/training/logout
    GET  /api/training/me       -> {user: {...}|null}
    POST /api/training/registered {ref, course, people, format, total}
    GET  /api/training/orders   -> {orders: [...]}
    POST /api/training/forgot   {email}
    POST /api/training/reset    {token, password}
    GET  /api/training/admin/users
    PUT  /api/training/admin/users/<id>
    GET  /api/training/admin/overview
    GET/POST /api/training/admin/companies
    PUT  /api/training/admin/companies/<id>
    GET/PUT /api/training/admin/settings
Standard-library Python only.
"""
import hashlib
import hmac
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
CREATE TABLE IF NOT EXISTS train_companies(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, legal_name TEXT,
    dba TEXT, address TEXT, city TEXT, region TEXT, postal TEXT, country TEXT, phone TEXT, email TEXT, website TEXT,
    customer_code TEXT, supplier_code TEXT, oem TEXT, iatf TEXT, iso9001 TEXT, iso14001 TEXT, iso45001 TEXT,
    csr TEXT, quality_contact TEXT, purchasing_contact TEXT, billing_contact TEXT, training_coordinator TEXT,
    currency TEXT, language TEXT, employee_count TEXT, sites TEXT, ppap_level TEXT, special_chars TEXT,
    status TEXT DEFAULT 'approved', notes TEXT, created TEXT, updated TEXT);
CREATE TABLE IF NOT EXISTS train_settings(key TEXT PRIMARY KEY, value TEXT);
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
MASTER_EMAILS = {'ddruer@tkotrss.com', 'druer.tkot@outlook.com'}
ROLES = ('student', 'employee', 'company_admin', 'instructor', 'staff')
USER_COLS = {
    'approved': 'INTEGER DEFAULT 1',
    'admin': 'INTEGER DEFAULT 0',
    'role': "TEXT DEFAULT 'student'",
    'status': "TEXT DEFAULT 'approved'",
    'company_id': 'INTEGER',
    'title': 'TEXT',
    'department': 'TEXT',
    'employee_no': 'TEXT',
    'language': 'TEXT',
    'oem': 'TEXT',
    'csr': 'TEXT',
    'ppap_level': 'TEXT',
    'notes': 'TEXT',
}
SESSION_COLS = {'csrf': 'TEXT'}
COMPANY_FIELDS = (
    ('name', 160), ('legal_name', 160), ('dba', 160), ('address', 200), ('city', 80), ('region', 80),
    ('postal', 20), ('country', 80), ('phone', 40), ('email', 200), ('website', 160), ('customer_code', 40),
    ('supplier_code', 40), ('oem', 80), ('iatf', 40), ('iso9001', 40), ('iso14001', 40), ('iso45001', 40),
    ('csr', 500), ('quality_contact', 120), ('purchasing_contact', 120), ('billing_contact', 120),
    ('training_coordinator', 120), ('currency', 8), ('language', 40), ('employee_count', 20), ('sites', 20),
    ('ppap_level', 8), ('special_chars', 200), ('notes', 500),
)
SETTING_DEFAULTS = {
    'require_approval': '1',
    'default_currency': 'CAD',
    'default_language': 'English',
    'default_ppap_level': '3',
    'oem_choices': 'Ford, GM, Stellantis, Honda, Toyota, Other',
    'csr_note': 'Record the customer-specific requirements that apply to this company, including AIAG Core Tools and OEM CSRs.',
    'profile_note': 'Company and user profiles follow the details AIAG customers usually ask for: legal name, codes, contacts, certification and CSR.',
}
_ready = {}


def ensure_tables(S):
    if not _ready.get('tables'):
        S.db().executescript(DDL)
        qc_contact.ensure_tables(S)
        _migrate(S)
        _ready['tables'] = True
    else:
        _promote_masters(S)


def _cols(S, table):
    return {r['name'] for r in S.db().execute('PRAGMA table_info(%s)' % table)}


def _add_cols(S, table, cols):
    have = _cols(S, table)
    for name, decl in cols.items():
        if name not in have:
            S.db().execute('ALTER TABLE %s ADD COLUMN %s %s' % (table, name, decl))


def _migrate(S):
    c = S.db()
    _add_cols(S, 'train_users', USER_COLS)
    _add_cols(S, 'train_sessions', SESSION_COLS)
    c.execute("UPDATE train_users SET approved=1 WHERE approved IS NULL")
    c.execute("UPDATE train_users SET admin=0 WHERE admin IS NULL")
    c.execute("UPDATE train_users SET role=CASE WHEN kind='staff' THEN 'staff' ELSE 'student' END WHERE role IS NULL OR role=''")
    c.execute("UPDATE train_users SET status=CASE WHEN approved=1 THEN 'approved' ELSE 'pending' END WHERE status IS NULL OR status=''")
    for key, value in SETTING_DEFAULTS.items():
        c.execute('INSERT OR IGNORE INTO train_settings(key, value) VALUES(?,?)', (key, value))
    c.commit()
    _promote_masters(S)


def _promote_masters(S):
    c = S.db()
    for email in MASTER_EMAILS:
        c.execute("""UPDATE train_users SET admin=1, approved=1, status='approved', kind='staff', staff_ok=1,
                     role='staff', active=1 WHERE email=?""", (email,))
    c.commit()


def _sha(t):
    return hashlib.sha256(t.encode('utf-8')).hexdigest()


def _token(h):
    try:
        m = http.cookies.SimpleCookie(h.headers.get('Cookie') or '').get(COOKIE)
    except http.cookies.CookieError:
        return ''
    return m.value if m else ''


def _secure_cookie(h):
    proto = (h.headers.get('X-Forwarded-Proto') or '').split(',')[0].strip().lower() if h else ''
    host = ((h.headers.get('Host') if h else '') or '').split(':')[0].lower()
    if proto == 'https':
        return True
    return host not in ('127.0.0.1', 'localhost')


def _cookie(tok, h=None):
    secure = '; Secure' if _secure_cookie(h) else ''
    return {'Set-Cookie': '%s=%s; Path=/api; Max-Age=%d; HttpOnly%s; SameSite=Strict'
            % (COOKIE, tok, SESSION_DAYS * 86400 if tok else 0, secure)}


def current(S, h):
    """The training account this browser is logged in to, or None."""
    tok = _token(h)
    if not tok:
        return None
    ensure_tables(S)
    c, t = S.db(), time.time()
    r = c.execute('SELECT u.*, s.last_seen, s.csrf FROM train_sessions s JOIN train_users u ON u.id=s.user_id '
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


def _public(u, csrf=None):
    if not u:
        return None
    out = {'id': u['id'], 'name': u['name'], 'company': u['company'], 'email': u['email'], 'phone': u['phone'],
           'kind': u['kind'], 'staff_ok': bool(u['staff_ok']), 'admin': bool(u.get('admin')),
           'approved': bool(u.get('approved', 1)), 'status': u.get('status') or 'approved',
           'role': u.get('role') or ('staff' if u['kind'] == 'staff' else 'student'),
           'title': u.get('title') or '', 'department': u.get('department') or '',
           'employee_no': u.get('employee_no') or '', 'language': u.get('language') or '',
           'company_id': u.get('company_id'), 'oem': u.get('oem') or '', 'csr': u.get('csr') or '',
           'ppap_level': u.get('ppap_level') or '', 'notes': u.get('notes') or ''}
    if csrf:
        out['csrf'] = csrf
    return out


def _start(S, uid):
    tok, csrf, t, c = secrets.token_urlsafe(32), secrets.token_urlsafe(24), time.time(), S.db()
    c.execute('DELETE FROM train_sessions WHERE last_seen<?', (t - SESSION_DAYS * 86400,))
    c.execute('INSERT INTO train_sessions(token_hash, user_id, created, last_seen, csrf) VALUES(?,?,?,?,?)',
              (_sha(tok), uid, t, t, csrf))
    c.execute('UPDATE train_users SET failed=0, locked_until=NULL, last_login=? WHERE id=?', (S.now(), uid))
    c.commit()
    return tok, csrf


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


def _role_of(d, kind):
    role = str(d.get('role') or '').strip().lower()
    if role in ROLES:
        return role
    if kind == 'staff':
        return 'staff'
    return 'student'


def _kind_of(d):
    kind = d.get('kind')
    role = str(d.get('role') or '').strip().lower()
    if kind in ('client', 'staff'):
        return kind
    if role == 'staff':
        return 'staff'
    if role in ROLES:
        return 'client'
    return None


def _signup(S, h, d):
    if qc_contact._clean(d.get('website'), 200):   # hidden field only robots fill in
        return 200, {'ok': True, 'user': None}, None
    f = {k: qc_contact._clean(d.get(k), n) for k, n in (
        ('name', 120), ('company', 160), ('phone', 40), ('email', 200), ('title', 80), ('department', 80))}
    email, kind, pw = f['email'].lower(), _kind_of(d), d.get('password')
    role = _role_of(d, kind)
    miss = []
    if not f['name']:
        miss.append('your name')
    if kind not in ('client', 'staff'):
        miss.append('whether you are a client, employee, company profile admin or TKOT / RSS staff')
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
    master = email in MASTER_EMAILS
    settings = _settings(S)
    need_approval = settings.get('require_approval', '1') != '0'
    staff_signup = (not master) and kind == 'staff'
    approved = 1 if master or (not need_approval and not staff_signup) else 0
    status = 'approved' if approved else 'pending'
    cur = c.execute('''INSERT OR IGNORE INTO train_users(email, name, company, phone, kind, pw_hash, pw_salt, created,
                       approved, admin, role, status, title, department, staff_ok, language, ppap_level)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (email, f['name'], f['company'], f['phone'], 'staff' if master else kind, hp, salt, S.now(),
                     approved, 1 if master else 0, 'staff' if master else role, status, f['title'], f['department'],
                     1 if master else 0, settings.get('default_language') or 'English',
                     settings.get('default_ppap_level') or '3'))
    if cur.rowcount == 0:   # the same email signed up at the same moment
        return taken
    c.commit()
    u = dict(c.execute('SELECT * FROM train_users WHERE email=?', (email,)).fetchone())
    if not master and (status == 'pending' or staff_signup):
        _queue(S, 'training_staff', qc_contact.NOTIFY_TO[0][0], 'A training account is waiting for your approval',
               'Hi Derek,\n\nSomeone asked for a TKOT Training account. Review the request, company profile and role '
               'in Training admin:\nhttps://www.tkotrss.com/site/training-account.html\n\n- TKOT website')
    tok, csrf = _start(S, u['id'])
    return 200, {'ok': True, 'user': _public(u, csrf)}, _cookie(tok, h)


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
    if (u['status'] or '') == 'declined':
        return 403, {'error': 'This account request was declined. Please call 226-280-5733.'}, None
    _promote_masters(S)
    u = dict(c.execute('SELECT * FROM train_users WHERE email=?', (email,)).fetchone())
    tok, csrf = _start(S, u['id'])
    return 200, {'ok': True, 'user': _public(u, csrf)}, _cookie(tok, h)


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
    u = dict(c.execute('SELECT * FROM train_users WHERE id=?', (r['user_id'],)).fetchone())
    tok, csrf = _start(S, u['id'])
    return 200, {'ok': True, 'user': _public(u, csrf)}, _cookie(tok, h)


def _owner(h):
    try:
        return bool(h._is_owner())
    except Exception:
        return False


def _admin_user(S, h):
    if _owner(h):
        return {'owner': True, 'user': None}
    u = current(S, h)
    if u and u.get('admin') and u.get('approved', 1) and u.get('active', 1):
        return {'owner': False, 'user': u}
    return None


def _need_admin(S, h):
    who = _admin_user(S, h)
    if not who:
        return None, (403, {'error': 'Only a training administrator can manage training accounts.'}, None)
    return who, None


def _csrf_admin(S, h, who):
    if who['owner']:
        sess = h.session()
        h.csrf_ok(sess)
        return sess['user']['username'] if sess and sess.get('user') else 'owner'
    got = h.headers.get('X-CSRF') or ''
    expect = (who['user'] or {}).get('csrf') or ''
    if not expect or not hmac.compare_digest(got, expect):
        raise ValueError('csrf')
    return who['user']['email']


def _settings(S):
    rows = {r['key']: r['value'] for r in S.db().execute('SELECT key, value FROM train_settings')}
    out = dict(SETTING_DEFAULTS)
    out.update(rows)
    return out


def _company_row(r):
    return dict(r) if r else None


def _user_admin_row(r):
    d = dict(r)
    d.pop('pw_hash', None)
    d.pop('pw_salt', None)
    d['staff_ok'] = bool(d.get('staff_ok'))
    d['admin'] = bool(d.get('admin'))
    d['approved'] = bool(d.get('approved', 1))
    d['active'] = bool(d.get('active', 1))
    return d


def _save_user_profile(S, uid, d):
    c = S.db()
    fields = {}
    if 'role' in d and str(d.get('role') or '') in ROLES:
        fields['role'] = d['role']
        fields['kind'] = 'staff' if d['role'] == 'staff' else 'client'
        if d['role'] == 'staff':
            fields['staff_ok'] = 1
    for key, n in (('title', 80), ('department', 80), ('employee_no', 40), ('language', 40),
                   ('company', 160), ('oem', 80), ('csr', 500), ('ppap_level', 8), ('notes', 500),
                   ('name', 120), ('phone', 40)):
        if key in d:
            fields[key] = qc_contact._clean(d.get(key), n)
    if 'company_id' in d:
        cid = d.get('company_id')
        fields['company_id'] = int(cid) if str(cid or '').isdigit() else None
        if fields['company_id']:
            row = c.execute('SELECT name FROM train_companies WHERE id=?', (fields['company_id'],)).fetchone()
            if row:
                fields['company'] = row['name']
    if 'admin' in d:
        fields['admin'] = 1 if d.get('admin') in (1, True, '1', 'true') else 0
    if not fields:
        return
    sets = ', '.join('%s=?' % k for k in fields)
    c.execute('UPDATE train_users SET %s WHERE id=?' % sets, list(fields.values()) + [uid])


def _company_payload(d):
    out = {k: qc_contact._clean(d.get(k), n) for k, n in COMPANY_FIELDS}
    if not out['name']:
        return None
    status = str(d.get('status') or 'approved')
    out['status'] = status if status in ('pending', 'approved', 'declined') else 'approved'
    return out


def _admin(S, h, method, p, d):
    who, err = _need_admin(S, h)
    if err:
        return err
    c = S.db()
    if method == 'GET' and p == '/api/training/admin/overview':
        users = [_user_admin_row(r) for r in c.execute(
            'SELECT id, email, name, company, phone, kind, staff_ok, active, created, last_login, approved, admin, '
            'role, status, company_id, title, department, employee_no, language, oem, csr, ppap_level, notes, '
            '(SELECT COUNT(*) FROM train_orders o WHERE o.user_id=train_users.id) AS orders '
            'FROM train_users ORDER BY id DESC LIMIT 1000')]
        companies = [_company_row(r) for r in c.execute('SELECT * FROM train_companies ORDER BY name LIMIT 500')]
        pending = [u for u in users if u['status'] == 'pending' or (u['kind'] == 'staff' and not u['staff_ok'] and u['active'])]
        return 200, {'users': users, 'companies': companies, 'settings': _settings(S),
                     'pending': len(pending), 'admin': True}, None
    if method == 'GET' and p == '/api/training/admin/users':
        rows = c.execute('SELECT id, email, name, company, phone, kind, staff_ok, active, created, last_login, approved, '
                         'admin, role, status, company_id, title, department, employee_no, language, oem, csr, ppap_level, notes, '
                         '(SELECT COUNT(*) FROM train_orders o WHERE o.user_id=train_users.id) AS orders '
                         'FROM train_users ORDER BY id DESC LIMIT 1000').fetchall()
        return 200, {'users': [_user_admin_row(r) for r in rows]}, None
    if method == 'GET' and p == '/api/training/admin/companies':
        return 200, {'companies': [_company_row(r) for r in c.execute('SELECT * FROM train_companies ORDER BY name LIMIT 500')]}, None
    if method == 'GET' and p == '/api/training/admin/settings':
        return 200, {'settings': _settings(S)}, None
    if method in ('POST', 'PUT'):
        try:
            actor = _csrf_admin(S, h, who)
        except ValueError:
            return 403, {'error': 'Security token missing or expired - please reload the page.'}, None
        except Exception as e:
            if getattr(e, 'status', None):
                return e.status, {'error': e.msg}, None
            raise
    else:
        actor = 'owner'
    if method == 'POST' and p == '/api/training/admin/companies':
        payload = _company_payload(d)
        if not payload:
            return 400, {'error': 'Please add the company name.'}, None
        cols = list(payload) + ['created', 'updated']
        vals = list(payload.values()) + [S.now(), S.now()]
        cur = c.execute('INSERT INTO train_companies(%s) VALUES(%s)' % (','.join(cols), ','.join('?' * len(cols))), vals)
        c.commit()
        row = c.execute('SELECT * FROM train_companies WHERE id=?', (cur.lastrowid,)).fetchone()
        return 200, {'ok': True, 'company': _company_row(row)}, None
    mco = re.match(r'^/api/training/admin/companies/(\d+)$', p)
    if method == 'PUT' and mco:
        cid = int(mco.group(1))
        if not c.execute('SELECT 1 FROM train_companies WHERE id=?', (cid,)).fetchone():
            return 404, {'error': 'Company profile not found.'}, None
        payload = _company_payload(d)
        if not payload:
            return 400, {'error': 'Please add the company name.'}, None
        sets = ', '.join('%s=?' % k for k in payload) + ', updated=?'
        c.execute('UPDATE train_companies SET %s WHERE id=?' % sets, list(payload.values()) + [S.now(), cid])
        c.commit()
        return 200, {'ok': True, 'company': _company_row(c.execute('SELECT * FROM train_companies WHERE id=?', (cid,)).fetchone())}, None
    if method == 'PUT' and p == '/api/training/admin/settings':
        for key in SETTING_DEFAULTS:
            if key in d:
                c.execute('INSERT OR REPLACE INTO train_settings(key, value) VALUES(?,?)',
                          (key, qc_contact._clean(d.get(key), 500)))
        c.commit()
        return 200, {'ok': True, 'settings': _settings(S)}, None
    m = re.match(r'^/api/training/admin/users/(\d+)$', p)
    if method != 'PUT' or not m:
        return 404, {'error': 'Not found.'}, None
    uid, act = int(m.group(1)), d.get('action')
    row = c.execute('SELECT * FROM train_users WHERE id=?', (uid,)).fetchone()
    if not row:
        return 404, {'error': 'Account not found.'}, None
    out = {'ok': True}
    if act == 'link':
        out['link'] = _new_link(S, uid)
    elif act in ('confirm', 'approve'):
        _save_user_profile(S, uid, d)
        role = d.get('role') if d.get('role') in ROLES else (row['role'] or ('staff' if row['kind'] == 'staff' or act == 'confirm' else 'student'))
        staff = 1 if role == 'staff' or act == 'confirm' else int(row['staff_ok'] or 0)
        kind = 'staff' if role == 'staff' or act == 'confirm' else 'client'
        c.execute("""UPDATE train_users SET approved=1, status='approved', active=1, role=?, kind=?, staff_ok=? WHERE id=?""",
                  (role, kind, staff, uid))
    elif act == 'decline':
        c.execute("UPDATE train_users SET approved=0, status='declined' WHERE id=?", (uid,))
        c.execute('DELETE FROM train_sessions WHERE user_id=?', (uid,))
    elif act == 'client':
        c.execute("UPDATE train_users SET kind='client', staff_ok=0, role='student', approved=1, status='approved' WHERE id=?", (uid,))
    elif act == 'off':
        c.execute('UPDATE train_users SET active=0 WHERE id=?', (uid,))
        c.execute('DELETE FROM train_sessions WHERE user_id=?', (uid,))
    elif act == 'on':
        c.execute("UPDATE train_users SET active=1, failed=0, locked_until=NULL, status=CASE WHEN status='declined' THEN 'approved' ELSE status END WHERE id=?", (uid,))
    elif act == 'save':
        _save_user_profile(S, uid, d)
    elif act == 'admin':
        if uid == (who['user'] or {}).get('id') and not d.get('admin'):
            return 400, {'error': 'You cannot remove your own training admin access.'}, None
        c.execute('UPDATE train_users SET admin=? WHERE id=?', (1 if d.get('admin') in (1, True, '1', 'true') else 0, uid))
    else:
        sql = {'confirm': "UPDATE train_users SET kind='staff', staff_ok=1 WHERE id=?"}.get(act)
        if not sql:
            return 400, {'error': 'Unknown action.'}, None
        c.execute(sql, (uid,))
    try:
        S.write_audit(actor, 'training account ' + str(act), 'train_users', uid, None, {}, '')
    except Exception:
        pass
    c.commit()
    fresh = c.execute('SELECT * FROM train_users WHERE id=?', (uid,)).fetchone()
    out['user'] = _user_admin_row(fresh) if fresh else None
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
    if n > 20000:
        return 413, {'error': 'Request too large.'}, None
    raw = h.rfile.read(n) if n else b''
    d = {}
    if method != 'GET':
        origin = h.headers.get('Origin') or ''
        host = (h.headers.get('Host') or '').lower()
        local_ok = (host.startswith('127.0.0.1') or host.startswith('localhost')) and (
            origin.startswith('http://127.0.0.1') or origin.startswith('http://localhost') or not origin)
        if not qc_contact._origin_ok(h) and origin != PORTAL and not local_ok:
            return 403, {'error': 'Cross-site request blocked.'}, None
        if method != 'GET' and 'application/json' not in (h.headers.get('Content-Type') or '').lower():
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
            return 200, {'user': _public(u, u.get('csrf') if u else None) if u else None}, None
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
            return 200, {'ok': True}, _cookie('', h)
    return 404, {'error': 'Not found.'}, None
