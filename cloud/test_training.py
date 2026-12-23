"""End-to-end test of the TKOT Training accounts (api/qc_training.py). Throw-away local SQLite database.
Run: python3 cloud/test_training.py      (standard-library Python only; touches no shared data)
"""
import base64
import hashlib
import http.client
import json
import os
import re
import secrets
import sqlite3
import sys
import tempfile
import time
import threading
import urllib.parse
from http.server import ThreadingHTTPServer

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
sys.path.insert(0, os.path.join(ROOT, 'api'))
os.environ.pop('QC_PUBLIC_URL', None)
import qc_cloud  # noqa: E402

DB = os.path.join(tempfile.mkdtemp(), 'qc_test.db')


def factory():
    c = sqlite3.connect(DB, timeout=30, check_same_thread=False, isolation_level=None)
    c.row_factory = sqlite3.Row
    return c


S = qc_cloud.setup(os.path.join(ROOT, 'qualitycore-web', 'index.html'), factory)
import index  # noqa: E402  (uses the engine set up above)


def add_user(un, pw, role, must_change=0):
    h, s = S.hash_pw(pw)
    rid = S.db().execute('SELECT id FROM roles WHERE name=?', (role,)).fetchone()['id']
    S.db().execute('INSERT INTO users(username, full_name, email, role_id, pw_hash, pw_salt, must_change, created_at) VALUES(?,?,?,?,?,?,?,?)',
                   (un, un.title(), un + '@example.com', rid, h, s, must_change, S.now()))


add_user('derek', 'secret123', 'Administrator')
add_user('auditor', 'secret123', 'Viewer / Auditor')

srv = ThreadingHTTPServer(('127.0.0.1', 0), index.handler)
PORT = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
HOST = 'localhost:%d' % PORT
BASE = 'http://' + HOST


REWRITTEN = False   # Vercel may pass the function the public path or the rewritten one: the test runs both ways


def req(method, path, body=None, headers=None, form=False):
    """`path` is the public address; with REWRITTEN it is sent the way vercel.json rewrites it."""
    route = {'/mcp': 'mcp', '/.well-known/oauth-protected-resource/mcp': 'oauth/meta/resource',
             '/.well-known/oauth-authorization-server': 'oauth/meta/as'}
    p, _, q = path.partition('?')
    if p in route:
        dest = route[p]
    elif p.startswith('/oauth/'):
        dest = p[1:]
    else:
        dest = None
    if not REWRITTEN:
        dest = None
    url = ('/api/index?' + urllib.parse.urlencode({'__p': dest}) + ('&' + q if q else '')) if dest else path
    h = {'Host': HOST}
    h.update(headers or {})
    data = None
    if body is not None:
        if form:
            data = urllib.parse.urlencode(body).encode()
            h['Content-Type'] = 'application/x-www-form-urlencoded'
        else:
            data = json.dumps(body).encode()
            h['Content-Type'] = 'application/json'
    c = http.client.HTTPConnection('127.0.0.1', PORT, timeout=30)
    c.request(method, url, data, h)
    r = c.getresponse()
    raw = r.read()
    c.close()
    try:
        j = json.loads(raw) if raw else None
    except ValueError:
        j = None
    return r.status, dict(r.getheaders()), j, raw.decode('utf-8', 'replace')


def check(cond, what):
    if not cond:
        raise SystemExit('FAIL: ' + what)
    print('ok  ', what)


CB = 'https://claude.ai/api/mcp/auth_callback'



def login(user, pw):
    st, hd, j, _ = req('POST', '/api/login', {'username': user, 'password': pw})
    assert st == 200, (st, j)
    ck = hd.get('Set-Cookie', '').split(';')[0]
    st, _, me, _ = req('GET', '/api/me', headers={'Cookie': ck})
    return {'Cookie': ck, 'X-CSRF': me['csrf']}



def ip(n, **kw): return dict({'X-Forwarded-For': '203.0.113.%d' % n}, **kw)
def ck(hd): return {'Cookie': hd.get('Set-Cookie', '').split(';')[0]}
T = '/api/training/'
A = {'name': 'Pat Buyer', 'company': 'Acme', 'email': 'Pat@Example.com', 'phone': '519-555-0101', 'kind': 'client', 'password': 'goodpass1'}
st, _, j, _ = req('GET', T + 'me')
check(st == 200 and j == {'user': None}, 'signed out: me says nobody')
check(req('GET', T + 'orders')[0] == 401, 'orders need a login')
for bad in ({'password': 'short1'}, {'email': 'x'}, {'kind': 'admin'}, {'phone': '1'}, {'name': ''}, {'password': 5}):
    check(req('POST', T + 'signup', dict(A, **bad), ip(1))[0] == 400, 'sign-up refused: %s' % bad)
check(req('POST', T + 'signup', A, ip(1, Origin='https://evil.example'))[0] == 403, 'sign-up from another site refused')
check(req('POST', T + 'login', A, ip(1), form=True)[0] == 415, 'form-encoded post refused')
st, hd, j, _ = req('POST', T + 'signup', A, ip(1))
check(st == 200 and j['user']['email'] == 'pat@example.com' and 'pw_hash' not in j['user'], 'client signs up and is logged in')
check(j['user']['status'] == 'pending' and j['user']['approved'] is False, 'new client request waits for approval')
check(all(x in hd['Set-Cookie'] for x in ('HttpOnly', 'SameSite=Strict')), 'cookie is protected')
pat = ck(hd)
check(req('POST', T + 'signup', A, ip(1))[0] == 409, 'same email twice refused')
check(req('GET', T + 'me', headers=pat)[2]['user']['name'] == 'Pat Buyer', 'cookie logs in')
check(pat['Cookie'].split('=')[1] not in str([tuple(r) for r in S.db().execute('SELECT * FROM train_sessions').fetchall()]), 'session token stored only as a hash')
check((req('GET', '/api/me', headers=pat)[2] or {}).get('user') is None, 'training account opens nothing in QualityCore')
tok = pat['Cookie'].split('=')[1]
check((req('GET', '/api/me', headers={'Cookie': 'qc_session=' + tok})[2] or {}).get('user') is None, 'training token is no QualityCore session')
O = {'name': 'Pat', 'phone': '5195550101', 'email': 'pat@example.com', 'department': 'Training order', 'message': 'TOTAL: $144'}
check(req('POST', '/api/contact', O, dict(ip(2), **pat))[0] == 200, 'order placed while logged in')
check(req('POST', '/api/contact', O, ip(2))[0] == 200, 'order placed without an account still works')
check(len(req('GET', T + 'orders', headers=pat)[2]['orders']) == 1, 'only the own order is listed')
st, hd, j, _ = req('POST', T + 'signup', dict(A, email='sam@example.com', name='EVILTEXT', kind='staff', staff_ok=1), ip(3))
sam = ck(hd)
check(j['user']['kind'] == 'staff' and j['user']['staff_ok'] is False, 'staff must be confirmed, cannot confirm themselves')
check(req('GET', T + 'orders', headers=sam)[2]['orders'] == [], "another person's orders are not visible")
mail = lambda k: [dict(r) for r in S.db().execute("SELECT * FROM mail_outbox WHERE kind=? AND status='waiting'", (k,)).fetchall()]
check(len(mail('training_staff')) == 1 and 'EVILTEXT' not in str(mail('training_staff')), 'Derek gets one notice with no visitor text')
check(req('POST', T + 'registered', {'ref': 'T'}, ip(3))[0] == 401, 'portal registration note needs a login')
check(req('POST', T + 'registered', {'ref': 'TKT-1', 'course': 'SPC', 'people': 2, 'format': 'Online', 'total': 'C$1'}, dict(sam, Origin='https://rss-portal.vercel.app'))[0] == 200, 'portal registration noted from the portal page')
check('TKT-1' in req('GET', T + 'orders', headers=sam)[3] and 'TKT-1' not in req('GET', T + 'orders', headers=pat)[3], 'listed for that person only')
check(req('POST', '/api/contact', O, dict(ip(9), Origin='https://rss-portal.vercel.app'))[0] == 403, 'contact form still refuses other sites')
# admin
check(req('GET', T + 'admin/users')[0] == 403 and req('GET', T + 'admin/users', headers=pat)[0] == 403, 'admin list refused to visitors and clients')
check(req('GET', T + 'admin/users', headers=login('auditor', 'secret123'))[0] == 403, 'admin list refused to other QualityCore users')
adm = login('derek', 'secret123')
st, _, j, raw = req('GET', T + 'admin/users', headers=adm)
check(st == 200 and len(j['users']) == 2 and 'pw_' not in raw, 'owner sees the accounts, no password data')
sid = j['users'][0]['id']
check(req('PUT', T + 'admin/users/%d' % sid, {'action': 'confirm'}, {'Cookie': adm['Cookie']})[0] == 403, 'change without the security token refused')
check(req('PUT', T + 'admin/users/%d' % sid, {'action': 'confirm'}, adm)[0] == 200 and req('GET', T + 'me', headers=sam)[2]['user']['staff_ok'], 'owner confirms staff')
req('PUT', T + 'admin/users/%d' % sid, {'action': 'off'}, adm)
check(req('GET', T + 'me', headers=sam)[2]['user'] is None and req('POST', T + 'login', {'email': 'sam@example.com', 'password': 'goodpass1'}, ip(4))[0] == 403, 'turned-off account is logged out and stays out')
# reset
check(req('POST', T + 'forgot', {'email': 'nobody@example.com'}, ip(5))[0] == 200 and not mail('training_reset'), 'unknown email: same answer, nothing queued')
req('POST', T + 'forgot', {'email': 'pat@example.com'}, ip(5)); req('POST', T + 'forgot', {'email': 'pat@example.com'}, ip(5))
m = mail('training_reset')
check(len(m) == 1 and m[0]['to_email'] == 'pat@example.com', 'one reset email waiting')
tk = m[0]['link'].split('#reset=')[1]
check(req('POST', T + 'reset', {'token': tk, 'password': 'bad'}, ip(5))[0] == 400, 'weak new password refused, link kept')
check(req('POST', T + 'reset', {'token': tk, 'password': 'newpass22'}, ip(5))[0] == 200, 'link sets a new password')
check(req('POST', T + 'reset', {'token': tk, 'password': 'newpass33'}, ip(5))[0] == 410, 'link works once')
check(req('GET', T + 'me', headers=pat)[2]['user'] is None, 'old logins end after a reset')
check(req('POST', T + 'login', A, ip(6))[0] == 401, 'old password refused')
st, hd, _, _ = req('POST', T + 'login', {'email': 'PAT@example.com', 'password': 'newpass22'}, ip(6))
check(st == 200, 'new password works')
req('POST', T + 'logout', {}, ck(hd))
check(req('GET', T + 'me', headers=ck(hd))[2]['user'] is None, 'log out ends the session')
for i in range(8): req('POST', T + 'login', {'email': 'pat@example.com', 'password': 'wrong%d' % i}, ip(20 + i))
check(req('POST', T + 'login', {'email': 'pat@example.com', 'password': 'newpass22'}, ip(40))[0] == 401, 'locked after 8 wrong passwords')
codes = [req('POST', T + 'forgot', {'email': 'x@example.com'}, ip(50))[0] for _ in range(11)]
check(codes[-1] == 429, 'forgot requests limited per address')
# training administrator on the training account itself
st, hd, j, _ = req('POST', T + 'signup', dict(A, email='admin.train@example.com', name='Train Admin', role='staff', kind='staff'), ip(60))
admin_ck = ck(hd)
S.db().execute("UPDATE train_users SET admin=1, approved=1, status='approved', staff_ok=1, kind='staff', role='staff' WHERE email='admin.train@example.com'")
S.db().commit()
st, _, me, _ = req('GET', T + 'me', headers=admin_ck)
check(st == 200 and me['user']['admin'] is True and me['user'].get('csrf'), 'training admin login returns admin and a security token')
adm_train = dict(admin_ck, **{'X-CSRF': me['user']['csrf']})
st, _, ov, _ = req('GET', T + 'admin/overview', headers=admin_ck)
check(st == 200 and ov['pending'] >= 1, 'training admin sees waiting requests')
pid = next(u['id'] for u in ov['users'] if u['email'] == 'pat@example.com')
check(req('PUT', T + 'admin/users/%d' % pid, {'action': 'approve', 'role': 'employee', 'title': 'Quality engineer'}, adm_train)[0] == 200, 'training admin approves an employee with profile settings')
st, _, j, _ = req('POST', T + 'admin/companies', {'name': 'Lahti Fabrication', 'legal_name': 'Lahti Fabrication Inc.', 'customer_code': 'LAHTI', 'oem': 'Workhorse', 'ppap_level': '3', 'csr': 'AIAG Core Tools'}, adm_train)
check(st == 200 and j['company']['customer_code'] == 'LAHTI', 'training admin saves an AIAG company profile')
check(req('PUT', T + 'admin/settings', {'default_ppap_level': '3', 'default_currency': 'CAD'}, adm_train)[0] == 200, 'training admin saves AIAG settings')
check(req('PUT', T + 'admin/settings', {'require_approval': '0'}, adm_train)[0] == 200, 'training admin can turn off required approval')
st, _, j, _ = req('POST', T + 'signup', dict(A, email='open.client@example.com', name='Open Client'), ip(61))
check(st == 200 and j['user']['status'] == 'approved' and j['user']['approved'] is True, 'new client is approved when approval is turned off')
check(req('PUT', T + 'admin/settings', {'require_approval': '1'}, adm_train)[0] == 200, 'training admin can require approval again')
st, _, j, _ = req('POST', T + 'signup', dict(A, email='DDruER@tkotrss.com', name='Derek Druer', kind='client'), ip(62))
check(st == 200 and j['user']['email'] == 'ddruer@tkotrss.com' and j['user']['admin'] is True and j['user']['approved'] is True and j['user']['status'] == 'approved', 'ddruer is the master training account')
print('ALL TRAINING ACCOUNT TESTS PASSED')
