"""QualityCore cloud edition: several companies in one shared database.

Every company has its own copy of the company tables (parts and every register m_*, settings, audit trail,
attachment list, Shop CAD drawings). The first company - the data that was here before - keeps the plain table
names; each added company gets its own table prefix (e.g. c4k9x2a_m_parts). Sign-ins, roles and the Claude
connector are shared: one sign-in, and an administrator decides which companies each person may open.

The QualityCore owner (the user whose email is in QC_OWNERS, by default ddruer@tkotrss.com) opens every company,
adds companies and looks after what every company shares (api/qc_tenant.py). Any other administrator works only in
the companies they were given, and manages only the people who work in nothing but those companies.

How it works: at the start of every request the person's current company is looked up and remembered for this
thread; the database connection (qc_cloud.Connection) then rewrites the company table names in every SQL
statement with that company's prefix. The engine's own code does not change.

    GET  /api/companies                 -> {current, companies, admin}       the companies this sign-in may open
    POST /api/companies/switch {id}     -> open another company
    POST /api/companies {name}          -> add a company (administrator)
    GET  /api/companies/manage          -> every company with who may open it (administrator)
    PUT  /api/companies/<id> {name, users} -> rename / choose who may open it (administrator)
Standard-library Python only.
"""
import json
import os
import re
import secrets
import threading
import time
import urllib.parse

MAIN = 'main'
COMPANY_TABLES = {'settings', 'audit', 'files', 'shopcad'}   # plus every register table m_* and index ix_*
# settings that belong to one company and are not copied into a new one
OWN_SETTINGS = {'company_name', 'company_address', 'supplier_code', 'company_logo', 'cloud_engine', 'cloud_imported'}

REGISTRY_DDL = [
    'CREATE TABLE IF NOT EXISTS cloud_companies(id TEXT PRIMARY KEY, name TEXT NOT NULL, prefix TEXT NOT NULL, '
    'created TEXT, created_by TEXT)',
    'CREATE TABLE IF NOT EXISTS cloud_company_access(user_id INTEGER NOT NULL, company_id TEXT NOT NULL, '
    'PRIMARY KEY(user_id, company_id))',
    'CREATE TABLE IF NOT EXISTS cloud_user_company(user_id INTEGER PRIMARY KEY, company_id TEXT NOT NULL)',
]

_ctx = threading.local()
_lock = threading.Lock()
_ready = {'registry': False}
_schema_ok = set()     # companies whose tables were checked against the engine version by this instance


# ------------------------------------------------------------------ the per-request company -----------------
def prefix():
    return getattr(_ctx, 'prefix', '')


def current():
    return getattr(_ctx, 'company', None)


def set_company(company):
    """company: a registry row as dict, or None for the first company (plain table names)."""
    _ctx.company = company
    _ctx.prefix = (company or {}).get('prefix') or ''


def leave():
    set_company(None)
    _ctx.uid = None


def current_user():
    """The user id this request works for (set by enter_user; None when signed out)."""
    return getattr(_ctx, 'uid', None)


class use:
    """with use(company): ... - run code against another company, then go back."""

    def __init__(self, company):
        self.company = company

    def __enter__(self):
        self.old = current()
        set_company(self.company)

    def __exit__(self, *a):
        set_company(self.old)


_TOKEN = re.compile(r"""('(?:[^']|'')*')|("(?:[^"]|"")*")|([A-Za-z_][A-Za-z0-9_]*)""")


def _is_company_table(name):
    n = name.lower()
    return n in COMPANY_TABLES or n.startswith('m_') or n.startswith('ix_')


def rewrite(sql, pfx=None):
    """Give the company table names in one SQL statement (or script) the current company's prefix.
    Text in quotes ('...') is left alone, so are column references after a dot and named parameters."""
    pfx = prefix() if pfx is None else pfx
    if not pfx or not isinstance(sql, str):
        return sql

    def sub(m):
        if m.group(1):
            return m.group(1)
        start = m.start()
        if start and sql[start - 1] in '.:@$':
            return m.group(0)
        if m.group(2):
            # quoted: only register tables and indexes - "settings" in quotes is the column of the studies register
            inner = m.group(2)[1:-1]
            low = inner.lower()
            return '"%s%s"' % (pfx, inner) if low.startswith(('m_', 'ix_')) else m.group(2)
        w = m.group(3)
        return pfx + w if _is_company_table(w) else w
    return _TOKEN.sub(sub, sql)


# ------------------------------------------------------------------ registry ----------------------------------
def _rows(cur):
    return [dict(zip(r.keys(), list(r))) for r in cur.fetchall()]


def ensure_registry(S):
    if _ready['registry']:
        return
    with _lock:
        if _ready['registry']:
            return
        with use(None):
            c = S.db()
            had = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cloud_companies'").fetchone()
            for ddl in REGISTRY_DDL:
                c.execute(ddl)
            if not c.execute('SELECT 1 FROM cloud_companies WHERE id=?', (MAIN,)).fetchone():
                name = S.get_setting('company_name', '') or 'Main company'
                c.execute('INSERT OR IGNORE INTO cloud_companies(id, name, prefix, created, created_by) VALUES(?,?,?,?,?)',
                          (MAIN, name, '', S.now(), 'system'))
            if not had:
                # everybody who could sign in before keeps opening the company they always worked in
                c.execute('INSERT OR IGNORE INTO cloud_company_access(user_id, company_id) SELECT id, ? FROM users', (MAIN,))
        _ready['registry'] = True


def companies(S):
    return _rows(S.db().execute('SELECT id, name, prefix, created, created_by FROM cloud_companies ORDER BY id<>?, name COLLATE NOCASE', (MAIN,)))


def company(S, cid):
    r = S.db().execute('SELECT id, name, prefix, created, created_by FROM cloud_companies WHERE id=?', (cid,)).fetchone()
    return dict(zip(r.keys(), list(r))) if r else None


DEFAULT_OWNERS = 'ddruer@tkotrss.com'


def owner_ids(S):
    """The QualityCore owner(s): users whose email (or user name) is listed in QC_OWNERS (comma separated; default
    ddruer@tkotrss.com). When nobody matches, the first administrator, so there is always an owner."""
    want = {x.strip().lower() for x in (os.environ.get('QC_OWNERS') or DEFAULT_OWNERS).split(',') if x.strip()}
    with use(None):
        c = S.db()
        rows = c.execute('SELECT id, email, username FROM users').fetchall()
        ids = {r[0] for r in rows if (r[1] or '').strip().lower() in want or (r[2] or '').strip().lower() in want}
        if not ids:
            r = c.execute('SELECT u.id FROM users u JOIN roles r ON r.id=u.role_id WHERE r.is_admin=1 '
                          'ORDER BY u.id LIMIT 1').fetchone()
            ids = {r[0]} if r else set()
    return ids


def is_owner(S, uid):
    return uid is not None and int(uid) in owner_ids(S)


def company_ids_of(S, uid):
    """The companies this person was given (the owner opens every company besides these)."""
    with use(None):
        return {r[0] for r in S.db().execute('SELECT company_id FROM cloud_company_access WHERE user_id=?', (int(uid),)).fetchall()}


def members(S, cid):
    """The user ids that were given this company."""
    with use(None):
        return {r[0] for r in S.db().execute('SELECT user_id FROM cloud_company_access WHERE company_id=?', (cid,)).fetchall()}


class Access:
    """Who may manage whom, worked out once for a request: the owner manages everybody; another administrator
    manages a person only when every company that person was given is one the administrator was given too, and
    never the owner."""

    def __init__(self, S):
        self.S = S
        self.owners = owner_ids(S)
        self.comps = {}
        self.admins = set()
        with use(None):
            c = S.db()
            for uid, cid in c.execute('SELECT user_id, company_id FROM cloud_company_access').fetchall():
                self.comps.setdefault(uid, set()).add(cid)
            self.admins = {r[0] for r in c.execute('SELECT u.id FROM users u JOIN roles r ON r.id=u.role_id '
                                                   'WHERE r.is_admin=1').fetchall()}

    def companies_of(self, uid):
        return self.comps.get(uid, set())

    def manages(self, uid, target):
        if uid in self.owners:
            return True
        if uid not in self.admins or target in self.owners:
            return False
        theirs = self.companies_of(target)
        return bool(theirs) and theirs <= self.companies_of(uid)


def manages(S, uid, target):
    return Access(S).manages(uid, target)


def _is_admin(S, uid):
    r = S.db().execute('SELECT r.is_admin FROM users u LEFT JOIN roles r ON r.id=u.role_id WHERE u.id=?', (uid,)).fetchone()
    return bool(r and r[0])


def allowed(S, uid, admin=None):
    """The companies this person may open (the owner: all of them; everybody else, administrators too: the ones
    they were given)."""
    allc = companies(S)
    if is_owner(S, uid):
        return allc
    ids = {r[0] for r in S.db().execute('SELECT company_id FROM cloud_company_access WHERE user_id=?', (uid,)).fetchall()}
    return [c for c in allc if c['id'] in ids]


def resolve(S, uid, admin=None):
    """The company this person is working in now; remembers a fallback when the saved one is no longer allowed."""
    ensure_registry(S)
    with use(None):
        ok = allowed(S, uid, admin)
        r = S.db().execute('SELECT company_id FROM cloud_user_company WHERE user_id=?', (uid,)).fetchone()
        cur = r[0] if r else None
        hit = next((c for c in ok if c['id'] == cur), None)
        if hit:
            return hit
        hit = next((c for c in ok if c['id'] == MAIN), None) or (ok[0] if ok else None)
        if hit:
            S.db().execute('INSERT OR REPLACE INTO cloud_user_company(user_id, company_id) VALUES(?,?)', (uid, hit['id']))
        return hit


def ensure_schema(S, comp):
    """Bring an added company's tables up to the deployed engine version (new registers, new fields)."""
    if not comp or not comp.get('prefix') or comp['id'] in _schema_ok:
        return
    sig = getattr(S, 'QC_ENGINE_SIG', None)
    with use(comp):
        have = None
        try:
            have = S.get_setting('cloud_engine', None)
        except Exception:
            pass
        if not sig or have != sig:
            S.init_db()
            if sig:
                S.set_setting('cloud_engine', sig)
    _schema_ok.add(comp['id'])


def enter_user(S, uid, admin=None):
    """Make the person's current company the one this request works in. Returns it, or None (no company assigned)."""
    _ctx.uid = uid
    comp = resolve(S, uid, admin)
    if comp:
        ensure_schema(S, comp)
    set_company(comp)
    return comp


def session_user_id(S, h):
    tok = h.cookie_token()
    if not tok:
        return None
    with use(None):
        r = S.db().execute('SELECT user_id FROM sessions WHERE token=?', (tok,)).fetchone()
    return r[0] if r else None


# requests that still work for a sign-in that has no company yet (they show who is signed in)
NO_COMPANY_OK = ('/api/me', '/api/logout', '/api/meta', '/api/status', '/api/login', '/api/companies')


def enter_request(S, h):
    """Called by api/index.py for every request. Returns an error message when the request must be refused."""
    leave()
    uid = session_user_id(S, h)
    if not uid:
        return None
    comp = enter_user(S, uid)
    if comp is None:
        set_company(None)
        p = urllib.parse.urlsplit(h.path).path.rstrip('/')
        if not any(p == x or p.startswith(x + '/') for x in NO_COMPANY_OK):
            return 'Your sign-in is not assigned to any company yet. Ask your QualityCore administrator to give you access.'
    return None


# ------------------------------------------------------------------ add / rename / access ----------------------
def _new_prefix(S):
    for _ in range(20):
        cid = 'c' + ''.join(secrets.choice('abcdefghijkmnpqrstuvwxyz23456789') for _ in range(6))
        if not company(S, cid):
            return cid
    raise S.ApiError(500, 'Could not make a company id - try again.')


def _clean_name(S, name, skip_id=None):
    name = re.sub(r'\s+', ' ', str(name or '')).strip()
    if not name:
        raise S.ApiError(400, 'Type the company name.')
    if len(name) > 80:
        raise S.ApiError(400, 'Company name: at most 80 characters.')
    for c in companies(S):
        if c['id'] != skip_id and c['name'].lower() == name.lower():
            raise S.ApiError(400, 'A company called "%s" already exists.' % c['name'])
    return name


def create(S, name, username, uid):
    with use(None):
        name = _clean_name(S, name)
        cid = _new_prefix(S)
        base = {r[0]: r[1] for r in S.db().execute('SELECT key, value FROM settings').fetchall()}
        comp = {'id': cid, 'name': name, 'prefix': cid + '_', 'created': S.now(), 'created_by': username}
    with use(comp):
        S.init_db()   # the new company's own registers, settings, audit trail and catalogues
        c = S.db()
        for k, v in base.items():
            if k not in OWN_SETTINGS and not k.startswith('cleanup_'):
                c.execute('INSERT OR REPLACE INTO settings(key, value) VALUES(?,?)', (k, v))
        S.set_setting('company_name', name)
        if getattr(S, 'QC_ENGINE_SIG', None):
            S.set_setting('cloud_engine', S.QC_ENGINE_SIG)
        S.write_audit(username, 'create company', 'system', None, None, {'company': name}, '')
    with use(None):
        c = S.db()
        # the registry row last: a company appears in the list only once its tables exist
        c.execute('INSERT INTO cloud_companies(id, name, prefix, created, created_by) VALUES(?,?,?,?,?)',
                  (cid, name, comp['prefix'], comp['created'], username))
        c.execute('INSERT OR IGNORE INTO cloud_company_access(user_id, company_id) VALUES(?,?)', (uid, cid))
    _schema_ok.add(cid)
    return comp


def rename(S, cid, name):
    with use(None):
        comp = company(S, cid)
        if not comp:
            raise S.ApiError(404, 'Company not found.')
        name = _clean_name(S, name, skip_id=cid)
        S.db().execute('UPDATE cloud_companies SET name=? WHERE id=?', (name, cid))
    with use(comp):
        S.set_setting('company_name', name)
    return name


def set_users(S, cid, user_ids):
    with use(None):
        if not company(S, cid):
            raise S.ApiError(404, 'Company not found.')
        c = S.db()
        known = {r[0] for r in c.execute('SELECT id FROM users').fetchall()}
        want = {int(x) for x in user_ids if int(x) in known}
        c.execute('DELETE FROM cloud_company_access WHERE company_id=?', (cid,))
        if want:
            c.executemany('INSERT OR IGNORE INTO cloud_company_access(user_id, company_id) VALUES(?,?)', [(u, cid) for u in sorted(want)])
    return sorted(want)


def grant(S, uid, cid):
    with use(None):
        S.db().execute('INSERT OR IGNORE INTO cloud_company_access(user_id, company_id) VALUES(?,?)', (int(uid), cid))


def sync_name(S):
    """After the company settings were saved: keep the list's name the same as the company name in Settings."""
    comp = current()
    if not comp:
        return
    name = (S.get_setting('company_name', '') or '').strip()
    if name and name != comp.get('name'):
        with use(None):
            if not any(c['id'] != comp['id'] and c['name'].lower() == name.lower() for c in companies(S)):
                S.db().execute('UPDATE cloud_companies SET name=? WHERE id=?', (name[:80], comp['id']))


# ------------------------------------------------------------------ /api/companies ------------------------------
def _pub(c):
    return {'id': c['id'], 'name': c['name'], 'created': c.get('created'), 'main': c['id'] == MAIN}


def handle(S, h, method):
    """Called from api/index.py. Returns True when the request was for /api/companies..."""
    p = urllib.parse.urlsplit(h.path).path.rstrip('/')
    if p != '/api/companies' and not p.startswith('/api/companies/'):
        return False
    ensure_registry(S)
    b = h.body() if method in ('POST', 'PUT') else {}
    if not isinstance(b, dict):
        raise S.ApiError(400, 'Bad request body.')
    if method != 'GET':
        h.origin_ok()
    sess = h.session()
    if method != 'GET':
        h.csrf_ok(sess)
    user = sess['user']
    if user['must_change']:
        raise S.ApiError(403, 'You must change your password first.')
    admin = bool(sess['admin'])
    with use(None):
        owner = is_owner(S, user['id'])
    rest = [x for x in p[len('/api/companies'):].split('/') if x]
    cur = current()

    if not rest and method == 'GET':
        with use(None):
            ok = allowed(S, user['id'], admin)
        return h.send(200, {'current': _pub(cur) if cur else None, 'companies': [_pub(c) for c in ok], 'admin': admin,
                            'owner': owner}) or True

    if rest == ['switch'] and method == 'POST':
        cid = str(b.get('id') or '')
        with use(None):
            ok = allowed(S, user['id'], admin)
            hit = next((c for c in ok if c['id'] == cid), None)
            if not hit:
                raise S.ApiError(403, 'You do not have access to that company.')
            S.db().execute('INSERT OR REPLACE INTO cloud_user_company(user_id, company_id) VALUES(?,?)', (user['id'], cid))
        ensure_schema(S, hit)
        with use(hit):
            S.write_audit(user['username'], 'open company', 'system', None, None, {'company': hit['name']}, h.ip())
        return h.send(200, {'ok': True, 'current': _pub(hit)}) or True

    if not admin:
        raise S.ApiError(403, 'Only an administrator can add companies or change who may open them.')

    with use(None):
        mine = {c['id'] for c in allowed(S, user['id'], admin)}

    if not rest and method == 'POST':
        if not owner:
            raise S.ApiError(403, 'Only the QualityCore owner can add a company.')
        t0 = time.time()
        comp = create(S, b.get('name'), user['username'], user['id'])
        if b.get('open', True):
            with use(None):
                S.db().execute('INSERT OR REPLACE INTO cloud_user_company(user_id, company_id) VALUES(?,?)', (user['id'], comp['id']))
        return h.send(200, {'ok': True, 'company': _pub(comp), 'seconds': round(time.time() - t0, 1)}) or True

    if rest == ['manage'] and method == 'GET':
        with use(None):
            c = S.db()
            comps = [x for x in companies(S) if x['id'] in mine]
            acc, theirs = {}, {}
            for r in c.execute('SELECT user_id, company_id FROM cloud_company_access').fetchall():
                acc.setdefault(r[1], []).append(r[0])
                theirs.setdefault(r[0], set()).add(r[1])
            users = [{'id': r[0], 'username': r[1], 'full_name': r[2], 'active': r[3], 'role': r[4], 'admin': bool(r[5])}
                     for r in c.execute('SELECT u.id, u.username, u.full_name, u.active, r.name, r.is_admin FROM users u '
                                        'LEFT JOIN roles r ON r.id=u.role_id ORDER BY u.username COLLATE NOCASE').fetchall()
                     if owner or theirs.get(r[0], set()) & mine]
        return h.send(200, {'current': _pub(cur) if cur else None,
                            'companies': [dict(_pub(x), created_by=x.get('created_by'), users=sorted(acc.get(x['id'], []))) for x in comps],
                            'users': users}) or True

    if len(rest) == 1 and method == 'PUT':
        cid = rest[0]
        if not owner and cid not in mine:
            raise S.ApiError(403, 'You do not have access to that company.')
        if 'users' in b and not owner:
            if not isinstance(b['users'], list):
                raise S.ApiError(400, 'users: a list of user ids.')
            try:
                want = {int(x) for x in b['users']}
            except (TypeError, ValueError):
                raise S.ApiError(400, 'users: a list of user ids.')
            ax = Access(S)
            with use(None):
                known = {r[0] for r in S.db().execute('SELECT id FROM users').fetchall()}
                have = members(S, cid)
            changed = ((want & known) - have) | (have - want)
            if any(not ax.manages(user['id'], u) for u in changed):
                raise S.ApiError(403, 'One of these people also works in a company you do not manage, or is the '
                                      'QualityCore owner. Ask the QualityCore owner.')
        out = {'ok': True}
        if 'name' in b:
            out['name'] = rename(S, cid, b['name'])
        if 'users' in b:
            if not isinstance(b['users'], list):
                raise S.ApiError(400, 'users: a list of user ids.')
            out['users'] = set_users(S, cid, b['users'])
        with use(None):
            S.write_audit(user['username'], 'update company', 'system', None, None,
                          {'company': cid, **{k: v for k, v in out.items() if k != 'ok'}}, h.ip())
        return h.send(200, out) or True

    raise S.ApiError(404, 'Unknown companies request.')
