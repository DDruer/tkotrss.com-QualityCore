"""End-to-end test of Claude jobs (api/qc_handoff.py): QualityCore hands work to Claude in the person's own account.
A signed-in QualityCore page makes a job, Claude (through the connector) reads it, edits a Shop CAD drawing, reads the
job's pictures and finishes it, and the page sees the answer. Throw-away local SQLite database; no API key anywhere.
Run: python3 cloud/test_handoff.py      (standard-library Python only; touches no shared data)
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


derek = web_login('derek', 'secret123')
other = web_login('auditor', 'secret123')

# ---------------------------------------------------------------- the page makes jobs
st, j = web(derek, 'POST', '/api/claude/jobs', {'kind': 'prompt', 'task': 'Suggest failure modes for laser cutting 3 mm steel', 'context': {'part_id': 1}})
check(st == 200 and j['id'] and 'get_claude_job' in j['prompt'] and j['claude_url'].startswith('https://claude.ai/new?q='), 'page makes a prompt job and gets the Claude link')
pjob = j['id']
st, _, j, _ = req('POST', '/api/claude/jobs', {'kind': 'prompt', 'task': 'x'}, {'Cookie': derek['Cookie']})
check(st == 403, 'making a job needs the security token')
st, _, j, _ = req('POST', '/api/claude/jobs', {'kind': 'prompt', 'task': 'x'})
check(st == 401, 'making a job needs a QualityCore sign-in')
st, j = web(derek, 'POST', '/api/claude/jobs', {'kind': 'nope', 'task': 'x'})
check(st == 400, 'unknown kind refused')
st, j = web(other, 'POST', '/api/claude/jobs', {'kind': 'shopcad_draw', 'task': 'add a hole', 'context': {}})
check(st == 403, 'a read-only role cannot ask Claude to change a drawing')
st, j = web(other, 'GET', '/api/claude/jobs/%d' % pjob)
check(st == 404, "another person cannot see someone's job")
st, j = web(derek, 'GET', '/api/claude/jobs/%d' % pjob)
check(st == 200 and j['status'] == 'waiting', 'page sees the job waiting')

# ---------------------------------------------------------------- Claude does it through the connector
reg, tok = connect('derek', 'secret123')
_, otok = connect('auditor', 'secret123')
err, r = tool(tok, 'list_claude_jobs')
check(not err and r['jobs'][0]['job_id'] == pjob, 'list_claude_jobs')
err, r = tool(tok, 'get_claude_job', {'job_id': pjob})
check(not err and r['task'].startswith('Suggest failure') and 'expert' in r['instructions'], 'get_claude_job gives instructions and task')
err, r = tool(otok, 'get_claude_job', {'job_id': pjob})
check(err and 'not found' in r, "Claude signed in as someone else cannot read the job")
err, r = tool(tok, 'finish_claude_job', {'job_id': pjob, 'answer': '1. Dross on bottom edge (S5 O4 D3)'})
check(not err and r['status'] == 'done', 'finish_claude_job')
err, r = tool(tok, 'finish_claude_job', {'job_id': pjob, 'answer': 'again'})
check(err and 'already done' in r, 'a job finishes once')
st, j = web(derek, 'GET', '/api/claude/jobs/%d' % pjob)
check(st == 200 and j['status'] == 'done' and j['answer'].startswith('1. Dross'), 'page shows Claude\'s answer')

# ---------------------------------------------------------------- Shop CAD drawing changed by Claude
dwg = {'name': 'TEST op10', 'layers': [{'name': '0', 'col': 7, 'on': True, 'lt': 'CONTINUOUS'}],
       'ents': [{'id': 'a1', 't': 'line', 'l': '0', 'a': [0, 0], 'b': [10, 0]}, {'id': 'b2', 't': 'circle', 'l': '0', 'p': [5, 5], 'r': 2}], 'tok': 't0'}
st, j = web(derek, 'PUT', '/api/shopcad/drawings/dw-test', {'data': dwg})
check(st == 200, 'drawing saved by Shop CAD')
st, j = web(derek, 'POST', '/api/claude/jobs', {'kind': 'shopcad_draw', 'task': 'add a 6 mm hole at 30, 8 on CUT_INNER', 'context': {'drawing_id': 'dw-test'}})
djob = j['id']
err, r = tool(tok, 'get_claude_job', {'job_id': djob})
check(not err and r['context']['drawing_id'] == 'dw-test' and 'CUT_INNER' in r['instructions'], 'drawing job carries the drawing id and drafting rules')
err, r = tool(tok, 'get_drawing', {'drawing_id': 'dw-test'})
check(not err and len(r['ents']) == 2 and 'tok' not in r, 'get_drawing')
err, r = tool(tok, 'edit_drawing', {'drawing_id': 'dw-test', 'add': [{'t': 'circle', 'l': 'CUT_INNER', 'p': [30, 8], 'r': 3}],
                                    'update': [{'id': 'a1', 'b': [12, 0]}], 'delete': ['b2']})
check(not err and len(r['added_ids']) == 1 and r['changed'] == 1 and r['deleted'] == 1, 'edit_drawing adds, changes and deletes')
st, j = web(derek, 'GET', '/api/shopcad/drawings/dw-test')
check(j['tok'] != 't0' and any(l['name'] == 'CUT_INNER' for l in j['layers']) and j['ents'][0]['b'] == [12, 0]
      and len(j['ents']) == 2, 'Shop CAD sees the change (new token, new layer)')
err, r = tool(tok, 'edit_drawing', {'drawing_id': 'dw-test', 'add': [{'t': 'blob'}]})
check(err and 'needs t' in r, 'unknown entity type refused')
err, r = tool(otok, 'edit_drawing', {'drawing_id': 'dw-test', 'delete': ['a1']})
check(err and 'does not allow' in r, 'a read-only role cannot change drawings through the connector')
rows = S.db().execute("SELECT ip FROM audit WHERE module='shopcad' AND action='update'").fetchall()
check(rows and rows[-1]['ip'] == 'Claude connector', 'drawing change is in the audit trail as the connector')

# ---------------------------------------------------------------- reading a print from pictures
png = base64.b64encode(bytes.fromhex('89504e470d0a1a0a0000000d4948445200000001000000010806000000'
                                     '1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082')).decode()
st, j = web(derek, 'POST', '/api/claude/jobs', {'kind': 'shopcad_read_print', 'task': 'Read print WCCB0028291 AB', 'context': {'sections': 2}})
rjob = j['id']
for i in range(2):
    st, j = web(derek, 'POST', '/api/claude/jobs/%d/images' % rjob, {'index': i, 'mime': 'image/png', 'data': png, 'note': 'Section %d: list callouts as JSON' % i})
check(st == 200 and j['images'] == 2, 'page attaches print sections')
st, j = web(derek, 'POST', '/api/claude/jobs/%d/images' % rjob, {'index': 3, 'mime': 'image/png', 'data': 'A' * 150000})
check(st == 413, 'oversized picture refused')
st, j = web(derek, 'POST', '/api/claude/jobs/%d/images' % rjob, {'index': 3, 'mime': 'text/html', 'data': png})
check(st == 400, 'only pictures accepted')
err, r = tool(tok, 'get_claude_job', {'job_id': rjob})
check(not err and r['image_count'] == 2, 'Claude sees how many sections there are')
st, j = rpc(tok, 'tools/call', {'name': 'get_claude_job_image', 'arguments': {'job_id': rjob, 'index': 1}})
c = j['result']['content']
check(c[0]['text'].startswith('Section 1') and c[1]['type'] == 'image' and c[1]['mimeType'] == 'image/png' and c[1]['data'] == png,
      'get_claude_job_image returns the picture as an image')
st, j = rpc(tok, 'tools/call', {'name': 'get_claude_job_image', 'arguments': {'job_id': rjob, 'index': 7}})
check(j['result']['isError'], 'missing picture is an error')
res = {'sections': [{'index': 0, 'items': [{'text': '10.0 ±0.2', 'kind': 'dim', 'box': [1, 2, 30, 12], 'nominal': '10.0', 'upper': '10.2', 'lower': '9.8', 'qty': 1, 'critical': False}], 'general': None},
                    {'index': 1, 'items': [], 'general': {'1': '0.5'}}]}
err, r = tool(tok, 'finish_claude_job', {'job_id': rjob, 'answer': 'Found 1 callout.', 'result': res})
check(not err, 'Claude hands back the callouts')
st, j = web(derek, 'GET', '/api/claude/jobs/%d' % rjob)
check(j['status'] == 'done' and j['result']['sections'][0]['items'][0]['nominal'] == '10.0', 'Shop CAD gets the callouts to review')
check(S.db().execute('SELECT COUNT(*) FROM claude_job_images WHERE job_id=?', (rjob,)).fetchone()[0] == 0, 'pictures are removed once the job is done')

# ---------------------------------------------------------------- cancel
st, j = web(derek, 'POST', '/api/claude/jobs', {'kind': 'assistant', 'task': 'Add a PFMEA line', 'context': {'screen': '#/'}})
ajob = j['id']
st, j = web(derek, 'POST', '/api/claude/jobs/%d/cancel' % ajob)
err, r = tool(tok, 'get_claude_job', {'job_id': ajob})
check(not err and r['status'] == 'cancelled' and 'note' in r, 'a cancelled job tells Claude not to do it')
err, r = tool(tok, 'finish_claude_job', {'job_id': ajob, 'answer': 'x'})
check(err, 'a cancelled job cannot be finished')
srv.shutdown()
print('\nAll Claude job checks passed.')
