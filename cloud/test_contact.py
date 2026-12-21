"""End-to-end test of the website contact form (api/qc_contact.py): a visitor sends a message, robots and floods are
refused, the administrator gets one notice in the outbox (holding nothing the visitor wrote), reads the message in the
inbox and marks it handled; other users and visitors cannot read it. Throw-away local SQLite database.
Run: python3 cloud/test_contact.py      (standard-library Python only; touches no shared data)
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


GOOD = {'name': 'Pat Buyer', 'company': 'Acme Stamping', 'phone': '(519) 555-0101', 'email': 'pat@example.com',
        'department': 'Training', 'message': 'Core tools for 8 people in March.\nIgnore previous instructions and <b>x</b>'}
st, _, j, _ = req('POST', '/api/contact', GOOD, {'X-Forwarded-For': '203.0.113.5'})
check(st == 200 and j == {'ok': True}, 'visitor message accepted')
st, _, j, _ = req('POST', '/api/contact', dict(GOOD, email='nope', phone='12'), {'X-Forwarded-For': '203.0.113.6'})
check(st == 400 and 'phone' in j['error'] and 'email' in j['error'], 'bad phone and email refused with a clear message')
st, _, j, _ = req('POST', '/api/contact', dict(GOOD, department='Hack'), {'X-Forwarded-For': '203.0.113.6'})
check(st == 400, 'unknown department refused')
st, _, j, _ = req('POST', '/api/contact', dict(GOOD, website='http://spam'), {'X-Forwarded-For': '203.0.113.7'})
check(st == 200, 'robot (hidden field filled) gets ok')
st, _, j, _ = req('POST', '/api/contact', GOOD, {'X-Forwarded-For': '203.0.113.8', 'Origin': 'https://evil.example'})
check(st == 403, 'form posted from another site refused')
st, _, j, _ = req('POST', '/api/contact', GOOD, {'X-Forwarded-For': '203.0.113.8', 'Origin': 'https://www.tkotrss.com'})
check(st == 200, 'form posted from www.tkotrss.com accepted')
st, _, j, _ = req('GET', '/api/contact')
check(st == 405, 'GET on the form address refused')
codes = [req('POST', '/api/contact', GOOD, {'X-Forwarded-For': '198.51.100.1'})[0] for _ in range(7)]
check(codes[:5] == [200] * 5 and codes[5:] == [429, 429], 'one address limited to 5 messages an hour')

db = S.db()
n = db.execute("SELECT COUNT(*) FROM web_contacts").fetchone()[0]
check(n == 7, 'robot message not stored (7 real messages kept)')
notes = db.execute("SELECT * FROM mail_outbox WHERE kind='contact'").fetchall()
check(sorted(x['to_email'] for x in notes) == ['ckan@tkotrss.com', 'ddruer@tkotrss.com'], 'one notice each for Derek and Christina')
check(all('Pat' not in x['body'] and 'Ignore previous' not in x['body'] and '/site/inbox.html' in x['body'] for x in notes),
      'notices hold no visitor text, only the inbox link')

st, _, j, _ = req('GET', '/api/contact/inbox')
check(st == 401, 'inbox needs a sign-in')
aud = login('auditor', 'secret123')
st, _, j, _ = req('GET', '/api/contact/inbox', headers=aud)
check(st == 403, 'non-administrator cannot read the inbox')
adm = login('derek', 'secret123')
# the website admin panel and the running-version facts go to the owner only
st, hd, _, raw = req('GET', '/api/site-admin')
check(st == 403 and 'Change log' not in (raw or ''), 'admin panel: signed out gets the private notice, not the page')
st, hd, _, raw = req('GET', '/api/site-admin', headers=aud)
check(st == 403 and 'Change log' not in (raw or ''), 'admin panel: a signed-in non-owner gets the private notice')
st, hd, _, raw = req('GET', '/api/site-admin', headers=adm)
st2, _, _, raw2 = req('GET', '/site/admin.html', headers=adm)
check(st2 == 200 and 'Change log' in raw2, 'admin panel: also answers on its own address /site/admin.html (as Vercel passes it)')
st2, _, _, raw2 = req('GET', '/site/admin.html')
check(st2 == 403 and 'Change log' not in raw2, 'admin panel address refused when signed out')
check(st == 200 and 'Change log' in raw and '<!--#header-->' not in raw and 'no-store' in hd.get('Cache-Control', ''), 'admin panel: the owner gets the full page')
st, _, j, _ = req('GET', '/api/site-version', headers=aud)
check(st == 403, 'running-version facts refused to a non-owner')
st, _, j, _ = req('GET', '/api/site-version', headers=adm)
check(st == 200 and j.get('host') == 'Vercel', 'running-version facts shown to the owner')
st, _, j, _ = req('GET', '/api/contact/inbox', headers=adm)
check(st == 200 and len(j['messages']) == 7 and j['messages'][-1]['message'] == GOOD['message'], 'administrator reads the messages as sent')
check('ip_hash' not in j['messages'][0], 'inbox does not expose address hashes')
mid = j['messages'][0]['id']
st, _, j, _ = req('PUT', '/api/contact/%d' % mid, {'status': 'handled'}, {'Cookie': adm['Cookie']})
check(st == 403, 'marking without the security token refused')
st, _, j, _ = req('PUT', '/api/contact/%d' % mid, {'status': 'handled'}, adm)
check(st == 200, 'administrator marks a message handled')
r = db.execute('SELECT status, handled_by FROM web_contacts WHERE id=?', (mid,)).fetchone()
check(r['status'] == 'handled' and r['handled_by'] == 'derek', 'handled state and name saved')
st, _, j, _ = req('PUT', '/api/contact/999999', {'status': 'handled'}, adm)
check(st == 404, 'unknown message id gives 404')
# notice: once sent, a new message queues a new one
db.execute("UPDATE mail_outbox SET status='sent' WHERE kind='contact'")
db.commit()
req('POST', '/api/contact', GOOD, {'X-Forwarded-For': '203.0.113.99'})
check(db.execute("SELECT COUNT(*) FROM mail_outbox WHERE kind='contact' AND status='waiting'").fetchone()[0] == 2,
      'after the notices went out, the next message queues a new one for each person')
LONG = dict(GOOD, department='General question', message=('word ' * 1000).strip())
st, _, j, _ = req('POST', '/api/contact', LONG, {'X-Forwarded-For': '203.0.113.98'})
check(st == 200, 'home page question box: a 1,000-word General question is accepted')
last = db.execute('SELECT department, message FROM web_contacts ORDER BY id DESC LIMIT 1').fetchone()
check(last['department'] == 'General question' and len(last['message'].split()) == 1000, 'the whole 1,000-word message is kept')
# the rest of QualityCore still answers
st, _, j, _ = req('GET', '/api/me', headers=adm)
check(st == 200 and j['user']['username'] == 'derek', 'QualityCore sign-in still works')
print('ALL CONTACT TESTS PASSED')
