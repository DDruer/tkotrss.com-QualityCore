"""End-to-end test of the Claude connector (api/qc_mcp.py) against a throw-away local SQLite database.
Runs the real api/index.py handler, signs in through the OAuth pages like Claude does, and calls every tool.
Run: python3 cloud/test_mcp.py      (standard-library Python only; touches no shared data)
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


add_user('derek', 'secret123', 'Quality Engineer')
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


# ---------------------------------------------------------------- discovery and refusals
for REWRITTEN in (True, False):
    st, _, j, _ = req('GET', '/.well-known/oauth-protected-resource/mcp')
    check(st == 200 and j['resource'] == BASE + '/mcp', 'protected-resource metadata (%s path)' % ('rewritten' if REWRITTEN else 'public'))
    st, hd, j, _ = req('POST', '/mcp', {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}})
    check(st == 401, 'MCP answers 401 (%s path)' % ('rewritten' if REWRITTEN else 'public'))
REWRITTEN = False
st, _, j, _ = req('GET', '/.well-known/oauth-protected-resource')
check(st == 200 and j['resource'] == BASE + '/mcp' and j['authorization_servers'] == [BASE], 'protected-resource metadata')
st, _, j, _ = req('GET', '/.well-known/oauth-authorization-server')
check(st == 200 and j['token_endpoint'] == BASE + '/oauth/token' and j['code_challenge_methods_supported'] == ['S256'], 'authorization-server metadata')
st, hd, j, _ = req('POST', '/mcp', {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}})
check(st == 401 and 'resource_metadata=' in hd.get('WWW-Authenticate', ''), 'MCP without a token: 401 with resource_metadata')
st, _, j, _ = req('POST', '/oauth/register', {'redirect_uris': ['https://evil.example/cb']})
check(st == 400 and j['error'] == 'invalid_redirect_uri', 'registration refuses return addresses other than Claude')
st, _, j, _ = req('POST', '/oauth/register', {'redirect_uris': ['http://localhost:33418/callback'], 'token_endpoint_auth_method': 'none'})
check(st == 201, 'registration accepts a local return address (Claude Code / Desktop)')

# ---------------------------------------------------------------- sign-in page
st, _, reg, _ = req('POST', '/oauth/register', {'client_name': 'Claude', 'redirect_uris': [CB]})
q = {'response_type': 'code', 'client_id': reg['client_id'], 'redirect_uri': CB, 'state': 'abc', 'code_challenge': 'x' * 43,
     'code_challenge_method': 'S256'}
st, hd, _, page = req('GET', '/oauth/authorize?' + urllib.parse.urlencode(q))
check(st == 200 and 'Sign in and allow' in page and "frame-ancestors 'none'" in hd.get('Content-Security-Policy', ''), 'sign-in page shows')
rid = re.search(r'name="request" value="([^"]+)"', page).group(1)
st, _, _, page = req('POST', '/oauth/authorize', {'request': rid, 'username': 'derek', 'password': 'wrong', 'action': 'allow'}, form=True)
check(st == 401 and 'Email or password is wrong' in page, 'wrong password stays on the page')
st, hd, _, _ = req('POST', '/oauth/authorize', {'request': rid, 'action': 'deny'}, form=True)
check(st == 302 and 'error=access_denied' in hd['Location'] and 'state=abc' in hd['Location'], 'Cancel returns access_denied')
st, _, _, page = req('GET', '/oauth/authorize?' + urllib.parse.urlencode(dict(q, redirect_uri='https://evil.example/cb')))
check(st == 400 and 'not valid' in page, 'unregistered return address is refused without a redirect')
q2 = dict(q, code_challenge_method='plain')
st, hd, _, _ = req('GET', '/oauth/authorize?' + urllib.parse.urlencode(q2))
check(st == 302 and 'error=invalid_request' in hd['Location'], 'PKCE S256 required')

# ---------------------------------------------------------------- tokens
reg, tok = connect('derek@example.com', 'secret123', 'client_secret_post')
check(tok['token_type'] == 'Bearer' and tok['refresh_token'], 'confidential client: code swapped for tokens (sign-in by email)')
reg, tok = connect('derek', 'secret123')
check(tok['access_token'], 'public client with PKCE: tokens issued')
st, _, j, _ = req('POST', '/oauth/token', {'grant_type': 'refresh_token', 'refresh_token': tok['refresh_token'], 'client_id': reg['client_id']}, form=True)
check(st == 200 and j['access_token'] != tok['access_token'], 'refresh token gives a new access token')
st, _, j2, _ = req('POST', '/oauth/token', {'grant_type': 'refresh_token', 'refresh_token': tok['refresh_token'], 'client_id': reg['client_id']}, form=True)
check(st == 400, 'used refresh token cannot be reused')
tok = j

# ---------------------------------------------------------------- MCP
st, j = rpc(tok, 'initialize', {'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 't', 'version': '1'}})
check(st == 200 and j['result']['protocolVersion'] == '2025-06-18' and 'tools' in j['result']['capabilities'], 'initialize')
st, hd, _, _ = req('POST', '/mcp', {'jsonrpc': '2.0', 'method': 'notifications/initialized'}, {'Authorization': 'Bearer ' + tok['access_token']})
check(st == 202, 'notification answered with 202')
st, j = rpc(tok, 'tools/list')
names = [t['name'] for t in j['result']['tools']]
check(len(names) == 22 and 'attach_file' in names and 'create_record' in names and 'edit_drawing' in names, 'tools/list: %s' % ', '.join(names))

err, r = tool(tok, 'list_modules')
check(not err and any(m['module'] == 'pfmea' and m['access'] == 'delete/approve' for m in r['modules']), 'list_modules shows role access')
err, r = tool(tok, 'describe_module', {'module': 'parts'})
check(not err and r['fields'][0]['name'] == 'part_no' and r['fields'][0]['required'], 'describe_module')
err, r = tool(tok, 'create_record', {'module': 'parts', 'fields': {'part_no': 'TEST-100', 'rev': 'A', 'name': 'Bracket', 'ppap_level': '3'}})
check(not err and r['record']['part_no'] == 'TEST-100', 'create_record parts')
pid = r['record']['id']
err, r = tool(tok, 'find_parts', {'query': 'bracket'})
check(not err and r['count'] == 1 and r['parts'][0]['id'] == pid, 'find_parts')
err, r = tool(tok, 'get_part', {'part_id': pid})
check(not err and r['counts']['ppap'] > 0 and r['counts']['apqp_gates'] > 0, 'get_part (new part seeded with PPAP elements and gates)')
err, r = tool(tok, 'list_records', {'module': 'ppap'})
check(err and 'part_id' in r, 'list_records asks for part_id on part modules')
err, r = tool(tok, 'list_records', {'module': 'ppap', 'part_id': pid, 'limit': 3})
check(not err and len(r['records']) == 3 and r['truncated'], 'list_records with limit')
eid = r['records'][0]['id']
err, r = tool(tok, 'get_record', {'module': 'ppap', 'record_id': eid})
check(not err and r['version'] == 1 and r['_files'] == [], 'get_record')
err, r = tool(tok, 'update_record', {'module': 'ppap', 'record_id': eid, 'fields': {'status': 'Complete'}, 'version': 1})
check(not err and r['version'] == 2 and r['record']['status'] == 'Complete', 'update_record')
err, r = tool(tok, 'update_record', {'module': 'ppap', 'record_id': eid, 'fields': {'status': 'In Progress'}, 'version': 1})
check(err and 'changed by' in r, 'update_record refuses a stale version')
err, r = tool(tok, 'update_record', {'module': 'ppap', 'record_id': eid, 'fields': {'nope': 1}})
check(err and 'Unknown field' in r, 'update_record rejects unknown fields')
err, r = tool(tok, 'get_record_history', {'module': 'ppap', 'record_id': eid})
check(not err and r['history'][0]['username'] == 'derek' and r['history'][0]['source'] == 'Claude connector', 'history logs the user and the connector')
err, r = tool(tok, 'create_record', {'module': 'pfmea', 'part_id': pid, 'fields': {'step_no': '10', 'failure_mode': 'Hole off location',
                                                                                    'severity': 9, 'occurrence': 6, 'detection': 7}})
check(not err and r['record']['ap'] == 'H', 'create_record pfmea computes action priority')
for t in ('check_part', 'get_dashboard', 'open_high_priority_actions', 'compliance_matrix'):
    err, r = tool(tok, t, {'part_id': pid} if t == 'check_part' else {})
    check(not err, t)
err, r = tool(tok, 'create_record', {'module': 'psw', 'part_id': pid, 'fields': {'level': '3'}})
check(err and 'already has' in r, 'one-per-part modules refuse a second record')

# ---------------------------------------------------------------- attach_file (fake cloud storage that checks the signature)
import hmac as _hmac  # noqa: E402
from http.server import BaseHTTPRequestHandler  # noqa: E402
STORE = {}


class FakeBlob(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        b = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        msg = '|'.join(('put', b['module'], str(b['record_id']), b['filename'], str(b['size']), self.headers['X-QC-Ts']))
        good = _hmac.new(b'test-key', msg.encode(), hashlib.sha256).hexdigest()
        if not _hmac.compare_digest(good, self.headers.get('X-QC-Internal') or ''):
            out, st = {'error': 'Please sign in.'}, 401
        else:
            out, st = {'url': 'http://127.0.0.1:%d/up/x' % FB.server_address[1], 'pathname': 'files/%s/%s' % ('a' * 24, b['filename'])}, 200
        d = json.dumps(out).encode()
        self.send_response(st); self.send_header('Content-Length', str(len(d))); self.end_headers(); self.wfile.write(d)

    def do_PUT(self):
        STORE['data'] = self.rfile.read(int(self.headers['Content-Length']))
        self.send_response(200); self.send_header('Content-Length', '0'); self.end_headers()


FB = ThreadingHTTPServer(('127.0.0.1', 0), FakeBlob)
threading.Thread(target=FB.serve_forever, daemon=True).start()
err, r = tool(tok, 'attach_file', {'module': 'parts', 'record_id': pid, 'filename': 'a.dxf', 'content_base64': 'aGk='})
check(err and 'cloud storage' in r, 'attach_file needs cloud storage')
os.environ['QC_DB_TOKEN'] = 'test-key'
os.environ['QC_BLOB_BASE'] = 'http://127.0.0.1:%d' % FB.server_address[1]
err, r = tool(tok, 'attach_file', {'module': 'parts', 'record_id': pid, 'filename': 'a.dxf', 'content_base64': 'not base64!'})
check(err and 'base64' in r, 'attach_file rejects bad base64')
err, r = tool(tok, 'attach_file', {'module': 'parts', 'record_id': 999999, 'filename': 'a.dxf', 'content_base64': 'aGk='})
check(err and 'not found' in r, 'attach_file needs an existing record')
err, r = tool(tok, 'attach_file', {'module': 'parts', 'record_id': pid, 'filename': 'Blank print.pdf',
                                   'content_base64': base64.b64encode(b'%PDF-1.4 test').decode()})
check(not err and r['attached'] and STORE['data'] == b'%PDF-1.4 test', 'attach_file uploads the bytes (signed request)')
os.environ.pop('QC_BLOB_BASE')
err, r2 = tool(tok, 'get_record', {'module': 'parts', 'record_id': pid})
check(not err and r2['_files'][0]['filename'] == 'Blank print.pdf' and r2['_files'][0]['uploaded_by'] == 'derek', 'attached file listed on the record')
err, r2 = tool(tok, 'get_record_history', {'module': 'parts', 'record_id': pid})
check(not err and any(x['action'] == 'attach' for x in r2['history']), 'attach logged in the audit trail')
os.environ.pop('QC_DB_TOKEN')

# ---------------------------------------------------------------- permissions and revocation
_, vtok = connect('auditor', 'secret123')
err, r = tool(vtok, 'create_record', {'module': 'ncr', 'fields': {'description': 'x'}})
check(err and 'does not allow' in r, 'a read-only role cannot create records')
err, r = tool(vtok, 'find_parts')
check(not err and r['count'] == 1, 'a read-only role can read')
h, s = S.hash_pw('newpass456')
S.db().execute('UPDATE users SET pw_hash=?, pw_salt=? WHERE username=?', (h, s, 'derek'))
st, _ = rpc(tok, 'tools/list')
check(st == 401, 'changing the password disconnects the connector')
S.db().execute("UPDATE users SET active=0 WHERE username='auditor'")
st, _ = rpc(vtok, 'tools/list')
check(st == 401, 'deactivating the user disconnects the connector')
srv.shutdown()
print('\nAll connector checks passed.')
