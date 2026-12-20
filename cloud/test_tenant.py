"""End-to-end test that companies are kept apart (api/qc_company.py, api/qc_tenant.py): two companies, an
administrator and a staff member in each, one person who works in both, and the owner. Nobody outside the owner sees or
changes another company's people, data, roles or backups. Throw-away local SQLite database.
Run: python3 cloud/test_tenant.py      (standard-library Python only; touches no shared data)
"""
import http.client
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
sys.path.insert(0, os.path.join(ROOT, 'api'))
os.environ.pop('QC_PUBLIC_URL', None)
os.environ.pop('QC_OWNERS', None)
import qc_cloud  # noqa: E402
import qc_company  # noqa: E402

DB = os.path.join(tempfile.mkdtemp(), 'qc_test.db')


class CompanyConn:
    """A local SQLite connection that gives company tables their prefix, the way the shared database
    connection (qc_cloud.Connection) does on the live site."""

    def __init__(self):
        self.c = sqlite3.connect(DB, timeout=30, check_same_thread=False, isolation_level=None)
        self.c.row_factory = sqlite3.Row

    def execute(self, sql, params=()):
        return self.c.execute(qc_company.rewrite(sql), params)

    def executemany(self, sql, seq):
        return self.c.executemany(qc_company.rewrite(sql), seq)

    def executescript(self, script):
        return self.c.executescript(qc_company.rewrite(script))

    def __getattr__(self, k):
        return getattr(self.c, k)


def factory():
    return CompanyConn()


S = qc_cloud.setup(os.path.join(ROOT, 'qualitycore-web', 'index.html'), factory)
import index  # noqa: E402  (uses the engine set up above)

PW = 'secret123'


def add_user(un, role, email=None):
    h, s = S.hash_pw(PW)
    rid = S.db().execute('SELECT id FROM roles WHERE name=?', (role,)).fetchone()['id']
    cur = S.db().execute('INSERT INTO users(username, full_name, email, role_id, pw_hash, pw_salt, must_change, created_at) VALUES(?,?,?,?,?,?,?,?)',
                         (un, un.title(), email or un + '@example.com', rid, h, s, 0, S.now()))
    return cur.lastrowid


# a non-owner administrator is added first, so the owner is found by email, not by being the first administrator
ids = {
    'admina': add_user('admina', 'Administrator'),
    'derek': add_user('derek', 'Administrator', 'DDruer@tkotrss.com'),
    'usera': add_user('usera', 'Viewer / Auditor'),
    'adminb': add_user('adminb', 'Administrator'),
    'userb': add_user('userb', 'Viewer / Auditor'),
    'both': add_user('both', 'Viewer / Auditor'),
}

srv = ThreadingHTTPServer(('127.0.0.1', 0), index.handler)
PORT = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
HOST = 'localhost:%d' % PORT


def req(method, path, body=None, headers=None):
    h = {'Host': HOST}
    h.update(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h['Content-Type'] = 'application/json'
    c = http.client.HTTPConnection('127.0.0.1', PORT, timeout=60)
    c.request(method, path, data, h)
    r = c.getresponse()
    raw = r.read()
    c.close()
    try:
        j = json.loads(raw) if raw else None
    except ValueError:
        j = None
    return r.status, dict(r.getheaders()), j


def check(cond, what):
    if not cond:
        raise SystemExit('FAIL: ' + what)
    print('ok  ', what)


def login(user):
    st, hd, j = req('POST', '/api/login', {'username': user, 'password': PW})
    assert st == 200, j
    ck = hd['Set-Cookie'].split(';')[0]
    st, _, me = req('GET', '/api/me', headers={'Cookie': ck})
    assert st == 200, me
    return {'Cookie': ck, 'X-CSRF': me['csrf']}


def web(sess, method, path, body=None):
    st, _, j = req(method, path, body, sess)
    return st, j


def names(rows, key='username'):
    return {r[key] for r in rows}


# ---------------------------------------------------------------- the owner
derek = login('derek')
st, d = web(derek, 'GET', '/api/companies')
check(st == 200 and d['owner'] is True, 'the user with the owner email is the QualityCore owner')
admina = login('admina')
st, d = web(admina, 'GET', '/api/companies')
check(st == 200 and d['owner'] is False and d['admin'] is True, 'another administrator is not the owner')
check([c['id'] for c in d['companies']] == ['main'], 'before company B exists the administrator opens only the first company')

st, j = web(admina, 'POST', '/api/companies', {'name': 'Company B', 'open': False})
check(st == 403, 'an administrator who is not the owner cannot add a company')
st, j = web(derek, 'POST', '/api/companies', {'name': 'Company B', 'open': False})
check(st == 200, 'the owner adds company B')
B = j['company']['id']

# who works where: A = main (admina, usera, both); B = (adminb, userb, both); derek is in main
st, j = web(derek, 'PUT', '/api/companies/main', {'users': [ids['derek'], ids['admina'], ids['usera'], ids['both']]})
check(st == 200, 'the owner sets who may open the first company')
st, j = web(derek, 'PUT', '/api/companies/' + B, {'users': [ids['adminb'], ids['userb'], ids['both']]})
check(st == 200, 'the owner sets who may open company B')

# ---------------------------------------------------------------- opening companies
st, d = web(admina, 'GET', '/api/companies')
check([c['id'] for c in d['companies']] == ['main'], 'administrator A sees only company A in the company list')
st, j = web(admina, 'POST', '/api/companies/switch', {'id': B})
check(st == 403, 'administrator A cannot open company B')
adminb = login('adminb')
st, d = web(adminb, 'GET', '/api/companies')
check([c['id'] for c in d['companies']] == [B], 'administrator B sees only company B')
st, d = web(derek, 'GET', '/api/companies')
check({c['id'] for c in d['companies']} == {'main', B}, 'the owner sees every company')

# ---------------------------------------------------------------- data stays in its company
st, j = web(adminb, 'POST', '/api/m/parts', {'part_no': 'B-SECRET-1', 'name': 'Company B part', 'customer': 'B customer', 'rev': 'A'})
check(st == 200, 'administrator B adds a part in company B (%s %s)' % (st, j))
st, rows = web(admina, 'GET', '/api/m/parts')
check(st == 200 and not any(r.get('part_no') == 'B-SECRET-1' for r in rows), 'company A does not see company B\'s part')
st, rows = web(adminb, 'GET', '/api/m/parts')
check(any(r.get('part_no') == 'B-SECRET-1' for r in rows), 'company B sees its own part')

# ---------------------------------------------------------------- people lists
usera = login('usera')
st, rows = web(usera, 'GET', '/api/users')
check(st == 200 and names(rows) == {'derek', 'admina', 'usera', 'both'}, 'the people picker in A lists only A\'s people')
st, rows = web(adminb, 'GET', '/api/users')
check(names(rows) == {'adminb', 'userb', 'both'}, 'the people picker in B lists only B\'s people')
st, rows = web(admina, 'GET', '/api/online')
check(st == 200 and not (names(rows) & {'adminb', 'userb'}), '"who is online" in A shows nobody from B only')

st, rows = web(admina, 'GET', '/api/admin/users')
check(st == 200 and names(rows) == {'derek', 'admina', 'usera', 'both'}, 'Admin > Users in A lists only A\'s people')
by = {r['username']: r for r in rows}
check(by['usera']['manageable'] and not by['both']['manageable'] and not by['derek']['manageable'],
      'A\'s administrator manages usera, but not the person shared with B nor the owner')
st, rows = web(admina, 'GET', '/api/admin/sessions')
check(st == 200 and not (names(rows) & {'adminb', 'userb'}), 'Admin > Sign-ins in A shows no sign-ins from B')

# ---------------------------------------------------------------- changing people
st, j = web(admina, 'POST', '/api/admin/users/%d/reset' % ids['userb'], {'password': 'newpass123'})
check(st == 404, 'administrator A cannot reset the password of someone in B only')
st, j = web(admina, 'POST', '/api/admin/users/%d/reset' % ids['both'], {'password': 'newpass123'})
check(st == 403, 'administrator A cannot reset the password of someone who also works in B')
st, j = web(admina, 'PUT', '/api/admin/users/%d' % ids['derek'], {'full_name': 'X', 'role_id': 1, 'active': False})
check(st == 403, 'administrator A cannot change or deactivate the owner')
st, j = web(admina, 'DELETE', '/api/admin/users/%d' % ids['userb'])
check(st == 404, 'administrator A cannot delete someone in B')
st, j = web(admina, 'DELETE', '/api/admin/sessions/%d' % ids['userb'])
check(st == 403, 'administrator A cannot sign out someone in B')
st, j = web(admina, 'POST', '/api/admin/users/%d/reset' % ids['usera'], {'password': 'newpass123'})
check(st == 200, 'administrator A resets the password of their own staff member')
st, j = web(derek, 'POST', '/api/admin/users/%d/reset' % ids['both'], {'password': 'newpass123'})
check(st == 200, 'the owner resets the password of the person shared by both companies')

viewer = S.db().execute("SELECT id FROM roles WHERE name='Viewer / Auditor'").fetchone()['id']
st, j = web(admina, 'POST', '/api/admin/users', {'username': 'newa', 'full_name': 'New A', 'email': 'newa@example.com',
                                                   'department': '', 'role_id': viewer, 'password': 'temp1234'})
check(st == 200, 'administrator A adds a person')
new_id = S.db().execute("SELECT id FROM users WHERE username='newa'").fetchone()['id']
for _ in range(40):   # the company is given just after the response goes out
    if qc_company.company_ids_of(S, new_id):
        break
    time.sleep(0.05)
check(qc_company.company_ids_of(S, new_id) == {'main'}, 'the new person gets company A only')
st, rows = web(adminb, 'GET', '/api/users')
check('newa' not in names(rows), 'company B does not see A\'s new person')

# ---------------------------------------------------------------- who may open a company
st, m = web(admina, 'GET', '/api/companies/manage')
check(st == 200 and [c['id'] for c in m['companies']] == ['main'], 'All companies, for A\'s administrator: company A only')
check(not (names(m['users']) & {'adminb', 'userb'}), 'All companies, for A\'s administrator: nobody from B only')
st, j = web(admina, 'PUT', '/api/companies/' + B, {'users': [ids['admina']]})
check(st == 403, 'administrator A cannot change who opens company B')
st, j = web(admina, 'PUT', '/api/companies/main', {'users': [ids['derek'], ids['admina'], ids['usera'], ids['both'], new_id, ids['userb']]})
check(st == 403, 'administrator A cannot pull someone from B into A')
st, j = web(admina, 'PUT', '/api/companies/main', {'users': [ids['derek'], ids['admina'], ids['usera'], new_id]})
check(st == 403, 'administrator A cannot take A away from the person shared with B')
st, j = web(admina, 'PUT', '/api/companies/main', {'users': [ids['derek'], ids['admina'], ids['both'], new_id]})
check(st == 200 and ids['usera'] not in j['users'], 'administrator A takes A away from their own staff member')

# ---------------------------------------------------------------- shared things: roles, backups
st, roles = web(admina, 'GET', '/api/admin/roles')
adm = next(r for r in roles if r['is_admin'])
check(st == 200 and adm['users'] == 2, 'role head-counts in A count only A\'s people (2 administrators, not 4)')
st, j = web(admina, 'POST', '/api/admin/roles', {'name': 'Sneaky', 'perms': {}})
check(st == 403, 'administrator A cannot add a role (roles are shared by every company)')
st, j = web(admina, 'PUT', '/api/admin/roles/%d' % viewer, {'name': 'Viewer / Auditor', 'perms': {}})
check(st == 403, 'administrator A cannot change a shared role')
st, j = web(derek, 'POST', '/api/admin/roles', {'name': 'Owner role', 'perms': {}})
check(st == 200, 'the owner can add a role')
st, j = web(admina, 'GET', '/api/admin/backups')
check(st == 403, 'administrator A cannot list the whole-database backups')
st, j = web(admina, 'POST', '/api/admin/backups')
check(st == 403, 'administrator A cannot make a whole-database backup')
st, j = web(derek, 'GET', '/api/admin/backups')
check(st == 200, 'the owner can list backups')

# ---------------------------------------------------------------- the owner works in every company
st, j = web(derek, 'POST', '/api/companies/switch', {'id': B})
check(st == 200, 'the owner opens company B')
st, rows = web(derek, 'GET', '/api/admin/users')
check(names(rows) == {'adminb', 'userb', 'both'}, 'in B, Admin > Users shows B\'s people for the owner too')
st, rows = web(derek, 'GET', '/api/m/parts')
check(any(r.get('part_no') == 'B-SECRET-1' for r in rows), 'the owner sees B\'s part inside company B')

# ---------------------------------------------------------------- account emails: the owner's (connector tools)
import qc_mail  # noqa: E402
qc_mail.ensure_tables(S)
qc_company.enter_user(S, ids['admina'])
try:
    qc_mail.waiting(S)
    refused = False
except S.ApiError as e:
    refused = e.status == 403 and 'owner' in e.msg
check(refused, 'another administrator cannot read the account-email outbox (it holds every company)')
qc_company.enter_user(S, ids['derek'])
check(isinstance(qc_mail.waiting(S).get('emails'), list), 'the owner reads the account-email outbox')
qc_company.leave()

print('\nAll company separation checks passed.')
srv.shutdown()
