"""End-to-end test of account emails (api/qc_mail.py): an administrator adds a user, resets a password and changes a
role; QualityCore queues the emails; Claude (through the connector, as an administrator) lists and marks them; the person
sets their own password with the one-time link. Throw-away local SQLite database; no mail password or API key anywhere.
Run: python3 cloud/test_mail.py      (standard-library Python only; touches no shared data)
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


def connect(user, pw, auth_method='none'):
    st, _, reg, _ = req('POST', '/oauth/register', {'client_name': 'Claude', 'redirect_uris': [CB], 'token_endpoint_auth_method': auth_method})
    assert st == 201, reg
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
    q = urllib.parse.urlencode({'response_type': 'code', 'client_id': reg['client_id'], 'redirect_uri': CB, 'state': 'st8',
                                'code_challenge': challenge, 'code_challenge_method': 'S256', 'resource': BASE + '/mcp'})
    st, hd, _, page = req('GET', '/oauth/authorize?' + q)
    assert st == 200, page
    rid = re.search(r'name="request" value="([^"]+)"', page).group(1)
    st, hd, _, page = req('POST', '/oauth/authorize', {'request': rid, 'username': user, 'password': pw, 'action': 'allow'}, form=True)
    assert st == 302, (st, page[:300])
    loc = urllib.parse.urlsplit(hd['Location'])
    code = urllib.parse.parse_qs(loc.query)['code'][0]
    body = {'grant_type': 'authorization_code', 'code': code, 'redirect_uri': CB, 'client_id': reg['client_id'], 'code_verifier': verifier}
    if auth_method == 'client_secret_post':
        body['client_secret'] = reg['client_secret']
    st, _, tok, _ = req('POST', '/oauth/token', body, form=True)
    assert st == 200, tok
    return reg, tok


def rpc(tok, method, params=None, i=1):
    st, hd, j, raw = req('POST', '/mcp', {'jsonrpc': '2.0', 'id': i, 'method': method, 'params': params or {}},
                         {'Authorization': 'Bearer ' + tok['access_token'], 'Accept': 'application/json, text/event-stream'})
    return st, j


def tool(tok, name, args=None):
    st, j = rpc(tok, 'tools/call', {'name': name, 'arguments': args or {}})
    assert st == 200 and 'result' in j, j
    r = j['result']
    return r['isError'], (json.loads(r['content'][0]['text']) if not r['isError'] else r['content'][0]['text'])




def web_login(user, pw):
    st, hd, j, _ = req('POST', '/api/login', {'username': user, 'password': pw})
    assert st == 200, j
    ck = hd['Set-Cookie'].split(';')[0]
    st, _, me, _ = req('GET', '/api/me', headers={'Cookie': ck})
    assert st == 200, me
    return {'Cookie': ck, 'X-CSRF': me['csrf']}


def web(sess, method, path, body=None):
    st, _, j, _ = req(method, path, body, sess)
    return st, j



import qc_mail  # noqa: E402

admin = web_login('derek', 'secret123')
viewer_role = S.db().execute("SELECT id FROM roles WHERE name='Viewer / Auditor'").fetchone()['id']
qe_role = S.db().execute("SELECT id FROM roles WHERE name='Quality Engineer'").fetchone()['id']


def outbox():
    time.sleep(0.4)  # the email is queued just after the response goes out
    qc_mail.ensure_tables(S)
    return [dict(r) for r in S.db().execute('SELECT * FROM mail_outbox ORDER BY id').fetchall()]


def link_token(body):
    return re.search(r'/api/mail/set-password\?t=([A-Za-z0-9_-]+)', body).group(1)


# ---------------------------------------------------------------- new user -> welcome email with a set-password link
st, j = web(admin, 'POST', '/api/admin/users', {'username': 'jsmith', 'full_name': 'Jane Smith', 'email': 'jane@tkotrss.com',
                                                  'department': 'Production', 'role_id': viewer_role, 'password': 'temp1234'})
check(st == 200, 'admin adds a user')
ob = outbox()
check(len(ob) == 1 and ob[0]['kind'] == 'welcome' and ob[0]['to_email'] == 'jane@tkotrss.com' and ob[0]['status'] == 'waiting',
      'welcome email queued for the new user')
check('jsmith' in ob[0]['body'] and 'Viewer / Auditor' in ob[0]['body'] and 'temp1234' not in ob[0]['body'],
      'welcome email names user name and role, and holds no password')
tok1 = link_token(ob[0]['body'])
check(ob[0]['body'].count(BASE + '/api/mail/set-password?t=') == 1, 'link points at this site')

st, j = web(admin, 'POST', '/api/admin/users', {'username': 'x', 'role_id': viewer_role, 'password': 'temp1234'})
check(st == 400 and len(outbox()) == 1, 'a refused user change queues nothing')
st, j = web(admin, 'POST', '/api/admin/users', {'username': 'noemail', 'role_id': viewer_role, 'password': 'temp1234', 'email': ''})
check(len(outbox()) == 1, 'a user without an email address is refused (%s) and nothing is queued' % st)

# ---------------------------------------------------------------- the person sets their own password
st, _, _, page = req('GET', '/api/mail/set-password?t=' + tok1)
check(st == 200 and 'jsmith' in page and 'name="t"' in page, 'set-password page opens from the link')
st, _, _, page = req('POST', '/api/mail/set-password', {'t': tok1, 'password': 'abcdefgh', 'confirm': 'abcdefgh'}, form=True)
check(st == 400 and 'numbers' in page, 'weak password refused')
st, _, _, page = req('POST', '/api/mail/set-password', {'t': tok1, 'password': 'newpass99', 'confirm': 'newpass98'}, form=True)
check(st == 400 and 'not the same' in page, 'passwords must match')
st, _, _, page = req('POST', '/api/mail/set-password', {'t': tok1, 'password': 'newpass99', 'confirm': 'newpass99'}, form=True)
check(st == 200 and 'password is set' in page, 'password set from the link')
check('url=/index.html' in page and 'href="/index.html"' in page, 'after setting it, back to the QualityCore home page (not the website)')
u = S.db().execute("SELECT must_change FROM users WHERE username='jsmith'").fetchone()
check(u['must_change'] == 0, 'no forced change after setting it from the link')
st, hd, j, _ = req('POST', '/api/login', {'username': 'jsmith', 'password': 'newpass99'})
check(st == 200, 'new user signs in with the password they chose')
st, _, _, page = req('GET', '/api/mail/set-password?t=' + tok1)
check(st == 410, 'a link works once')
st, _, _, page = req('GET', '/api/mail/set-password?t=bogus')
check(st == 410, 'an unknown link is refused')
check('href="/index.html"' in page, 'a dead link points back to the QualityCore home page')

# ---------------------------------------------------------------- reset -> reset email; older links stop working
uid = S.db().execute("SELECT id FROM users WHERE username='jsmith'").fetchone()['id']
st, j = web(admin, 'POST', '/api/admin/users/%d/reset' % uid, {'password': 'reset1234'})
check(st == 200, 'admin resets the password')
ob = outbox()
check(len(ob) == 2 and ob[1]['kind'] == 'reset' and 'reset1234' not in ob[1]['body'], 'reset email queued, without the password')
tok2 = link_token(ob[1]['body'])
st, j = web(admin, 'POST', '/api/admin/users/%d/reset' % uid, {'password': 'reset5678'})
tok3 = link_token(outbox()[2]['body'])
st, _, _, _ = req('GET', '/api/mail/set-password?t=' + tok2)
check(st == 410, 'a newer reset email replaces the older link')
st, _, _, _ = req('GET', '/api/mail/set-password?t=' + tok3)
check(st == 200, 'the newest link works')
st, j = web(admin, 'POST', '/api/admin/users/%d/reset' % uid, {'password': 'short'})
check(st == 400 and len(outbox()) == 3, 'a refused reset queues nothing')

# ---------------------------------------------------------------- role change / re-activation -> access email
base = {'full_name': 'Jane Smith', 'email': 'jane@tkotrss.com', 'department': 'Production'}
st, j = web(admin, 'PUT', '/api/admin/users/%d' % uid, dict(base, role_id=viewer_role, active=True))
check(st == 200 and len(outbox()) == 3, 'saving a user without changing role or access queues nothing')
st, j = web(admin, 'PUT', '/api/admin/users/%d' % uid, dict(base, role_id=qe_role, active=True))
ob = outbox()
check(len(ob) == 4 and ob[3]['kind'] == 'access' and 'Quality Engineer' in ob[3]['body'], 'role change queues an access email')
st, j = web(admin, 'PUT', '/api/admin/users/%d' % uid, dict(base, role_id=qe_role, active=False))
check(len(outbox()) == 4, 'deactivating queues nothing')
st, _, _, _ = req('GET', '/api/mail/set-password?t=' + tok3)
check(st == 410, 'a deactivated person cannot use a link')
st, j = web(admin, 'PUT', '/api/admin/users/%d' % uid, dict(base, role_id=qe_role, active=True))
ob = outbox()
check(len(ob) == 5 and 'active again' in ob[4]['body'], 're-activating queues an email')

# ---------------------------------------------------------------- Claude sends them (connector, administrators only)
_, tok = connect('derek', 'secret123')
_, otok = connect('auditor', 'secret123')
err, r = tool(otok, 'list_waiting_emails')
check(err and 'administrator' in r, 'a non-administrator cannot read the outbox')
err, r = tool(tok, 'list_waiting_emails')
check(not err and r['count'] == 5 and r['sender'] == 'ddruer@tkotrss.com', 'list_waiting_emails for an administrator')
first = r['emails'][0]['id']
err, r = tool(tok, 'mark_email_sent', {'email_id': first, 'sent': True})
check(not err and r['status'] == 'sent', 'mark_email_sent')
err, r = tool(tok, 'mark_email_sent', {'email_id': first, 'sent': True})
check(err and 'already' in r, 'an email is marked once')
err, r = tool(otok, 'mark_email_sent', {'email_id': 2, 'sent': True})
check(err, 'a non-administrator cannot mark emails')
err, r = tool(tok, 'mark_email_sent', {'email_id': 3, 'sent': True})
time.sleep(0.2)
row = S.db().execute('SELECT body, link FROM mail_outbox WHERE id=3').fetchone()
check('set-password?t=' not in row['body'] and not row['link'], 'the one-time link is not kept after sending')
err, r = tool(tok, 'mark_email_sent', {'email_id': 2, 'sent': False, 'note': 'mailbox full'})
check(not err and r['status'] == 'failed', 'a failed send is recorded')
err, r = tool(tok, 'list_waiting_emails')
check(not err and r['count'] == 2, 'only unsent emails are listed')
err, r = tool(tok, 'mark_email_sent', {'email_id': 999, 'sent': True})
check(err and 'not found' in r, 'unknown email refused')
st, j = rpc(tok, 'tools/list')
names = [t['name'] for t in j['result']['tools']]
check('list_waiting_emails' in names and 'mark_email_sent' in names, 'tools are listed')

print('\nall account email checks passed')
srv.shutdown()
