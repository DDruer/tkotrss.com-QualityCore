"""QualityCore connector for Claude (remote MCP server with OAuth sign-in).

Lets a person add QualityCore to their Claude account as a custom connector:
    Claude > Settings > Connectors > Add custom connector > https://<this site>/mcp
Claude then sends them to this site's own sign-in page, where they sign in with their normal QualityCore
user name (or email) and password. Claude never sees the password; it gets a token that acts as that user,
with exactly the permissions of that user's QualityCore role. Deactivating the user, or changing their
password, cuts the connector off.

Pieces (all answered by api/index.py, routed by vercel.json):
    /mcp                                        the MCP endpoint (Streamable HTTP, JSON responses)
    /.well-known/oauth-protected-resource[/mcp] where Claude learns which sign-in server to use (RFC 9728)
    /.well-known/oauth-authorization-server     the sign-in server's settings (RFC 8414)
    /oauth/register                             Claude registers itself (RFC 7591)
    /oauth/authorize                            the QualityCore sign-in page (authorization code + PKCE)
    /oauth/token                                codes and refresh tokens are swapped for access tokens
    /oauth/revoke                               signs a token out (RFC 7009)

What the tools can do: read dashboards, parts, PPAP status and every register the person's role can see,
and create or edit records their role can edit. Deleting records and approving (signing off) are left to
people in QualityCore itself. Every change is written to the audit trail under the person's user name,
with "Claude connector" as the source.

Standard-library Python only.
"""
import base64
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import mimetypes
import time
import urllib.parse
import urllib.request

import qc_handoff
import qc_mail
import qc_company

PROTOCOL_VERSIONS = ('2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05')
SCOPE = 'qualitycore'
SOURCE = 'Claude connector'          # shown in the audit trail's "from" column
ACCESS_TTL = 3600                    # access tokens: 1 hour
CODE_TTL = 300                       # authorization codes: 5 minutes
PENDING_TTL = 900                    # the sign-in page stays valid for 15 minutes
LEVELS = ['none', 'view', 'edit', 'delete/approve']

DDL = '''
CREATE TABLE IF NOT EXISTS mcp_clients(client_id TEXT PRIMARY KEY, secret_hash TEXT, name TEXT, redirect_uris TEXT,
    auth_method TEXT, created REAL);
CREATE TABLE IF NOT EXISTS mcp_pending(id TEXT PRIMARY KEY, data TEXT, created REAL);
CREATE TABLE IF NOT EXISTS mcp_codes(code_hash TEXT PRIMARY KEY, client_id TEXT, user_id INTEGER, redirect_uri TEXT,
    challenge TEXT, scope TEXT, resource TEXT, expires REAL);
CREATE TABLE IF NOT EXISTS mcp_tokens(token_hash TEXT PRIMARY KEY, kind TEXT, client_id TEXT, user_id INTEGER, scope TEXT,
    resource TEXT, pw_fp TEXT, expires REAL, created REAL);
'''

_ready = {}


def refresh_ttl():
    try:
        return max(1, int(os.environ.get('QC_MCP_REFRESH_DAYS') or 30)) * 86400
    except ValueError:
        return 30 * 86400


def _h(s):
    return hashlib.sha256(s.encode('utf-8')).hexdigest()


def _pw_fp(user):
    """Fingerprint of the user's password hash: a password change invalidates their connector tokens."""
    return _h('pw:' + str(user['pw_hash'] or ''))[:24]


def _esc(s):
    return html.escape(str(s if s is not None else ''), quote=True)


def ensure_tables(S):
    if not _ready.get('tables'):
        S.db().executescript(DDL)
        _ready['tables'] = True


# ------------------------------------------------------------------ where Claude may be sent back to ------
def redirect_allowed(uri):
    """Only Claude's own sign-in return addresses (and local ones, for Claude Code / Claude Desktop) are accepted,
    so a look-alike app cannot use the QualityCore sign-in page to collect tokens.
    Extra hosts: QC_MCP_REDIRECT_HOSTS=host1,host2 (https only)."""
    try:
        u = urllib.parse.urlsplit(uri)
    except ValueError:
        return False
    if u.fragment or not u.hostname:
        return False
    host = u.hostname.lower()
    if u.scheme == 'http' and host in ('localhost', '127.0.0.1', '::1'):
        return True
    if u.scheme != 'https':
        return False
    extra = [h.strip().lower() for h in (os.environ.get('QC_MCP_REDIRECT_HOSTS') or '').split(',') if h.strip()]
    return host in ('claude.ai', 'claude.com') or host in extra


# ------------------------------------------------------------------ small helpers for the handler ---------
def base_url(h):
    env = (os.environ.get('QC_PUBLIC_URL') or '').strip().rstrip('/')
    if env:
        return env
    host = (h.headers.get('X-Forwarded-Host') or h.headers.get('Host') or 'localhost').split(',')[0].strip()
    proto = (h.headers.get('X-Forwarded-Proto') or '').split(',')[0].strip()
    if not proto:
        proto = 'http' if host.split(':')[0] in ('localhost', '127.0.0.1') else 'https'
    return '%s://%s' % (proto, host)


def _out(h, status, body=b'', ctype='application/json; charset=utf-8', headers=None):
    if isinstance(body, (dict, list)):
        body = json.dumps(body, default=str).encode('utf-8')
    elif isinstance(body, str):
        body = body.encode('utf-8')
    h.send_response(status)
    if body or status not in (202, 204, 302):
        h.send_header('Content-Type', ctype)
    h.send_header('Content-Length', str(len(body)))
    h.send_header('Cache-Control', 'no-store')
    h.send_header('X-Content-Type-Options', 'nosniff')
    for k, v in (headers or {}).items():
        h.send_header(k, v)
    h.end_headers()
    if h.command != 'HEAD' and body:
        h.wfile.write(body)


def _raw_body(h, limit=1024 * 1024):
    n = int(h.headers.get('Content-Length') or 0)
    if n > limit:
        raise ValueError('too large')
    return h.rfile.read(n) if n else b''


def _form(h):
    raw = _raw_body(h)
    ctype = (h.headers.get('Content-Type') or '').lower()
    if 'application/json' in ctype:
        try:
            d = json.loads(raw.decode('utf-8') or '{}')
            return {k: str(v) for k, v in d.items()} if isinstance(d, dict) else {}
        except ValueError:
            return {}
    return {k: v[0] for k, v in urllib.parse.parse_qs(raw.decode('utf-8', 'replace'), keep_blank_values=True).items()}


def _oauth_error(h, status, err, desc=''):
    return _out(h, status, {'error': err, 'error_description': desc} if desc else {'error': err})


def _route(path):
    """Vercel hands the function either the public address (/mcp) or the rewritten one (/api/mcp): accept both."""
    if path == '/mcp':
        return '/api/mcp'
    if path.startswith('/oauth/'):
        return '/api' + path
    if path.startswith('/.well-known/oauth-protected-resource'):
        return '/api/oauth/meta/resource'
    if path.startswith('/.well-known/oauth-authorization-server'):
        return '/api/oauth/meta/as'
    return path


def handle(S, h, method):
    """Entry point from api/index.py. Returns True when the request was one of the connector's addresses."""
    path = _route(urllib.parse.urlsplit(h.path).path.rstrip('/'))
    if path == '/api/mcp':
        ensure_tables(S)
        _mcp(S, h, method)
        return True
    if path.startswith('/api/oauth/'):
        ensure_tables(S)
        op = path[len('/api/oauth/'):]
        if op == 'meta/resource':
            b = base_url(h)
            _out(h, 200, {'resource': b + '/mcp', 'authorization_servers': [b], 'scopes_supported': [SCOPE],
                          'bearer_methods_supported': ['header'], 'resource_name': 'QualityCore'},
                 headers={'Access-Control-Allow-Origin': '*'})
        elif op == 'meta/as':
            b = base_url(h)
            _out(h, 200, {'issuer': b, 'authorization_endpoint': b + '/oauth/authorize', 'token_endpoint': b + '/oauth/token',
                          'registration_endpoint': b + '/oauth/register', 'revocation_endpoint': b + '/oauth/revoke',
                          'response_types_supported': ['code'], 'grant_types_supported': ['authorization_code', 'refresh_token'],
                          'code_challenge_methods_supported': ['S256'], 'scopes_supported': [SCOPE],
                          'token_endpoint_auth_methods_supported': ['none', 'client_secret_post', 'client_secret_basic'],
                          'revocation_endpoint_auth_methods_supported': ['none', 'client_secret_post', 'client_secret_basic']},
                 headers={'Access-Control-Allow-Origin': '*'})
        elif op == 'register' and method == 'POST':
            _register(S, h)
        elif op == 'authorize' and method == 'GET':
            _authorize_page(S, h)
        elif op == 'authorize' and method == 'POST':
            _authorize_submit(S, h)
        elif op == 'token' and method == 'POST':
            _token(S, h)
        elif op == 'revoke' and method == 'POST':
            _revoke(S, h)
        elif method == 'OPTIONS':
            _out(h, 204, headers={'Access-Control-Allow-Origin': '*', 'Access-Control-Allow-Methods': 'GET, POST',
                                  'Access-Control-Allow-Headers': 'Content-Type, Authorization'})
        else:
            _out(h, 404, {'error': 'not_found'})
        return True
    return False


# ------------------------------------------------------------------ client registration -------------------
def _register(S, h):
    try:
        b = json.loads(_raw_body(h).decode('utf-8') or '{}')
    except (ValueError, UnicodeDecodeError):
        return _oauth_error(h, 400, 'invalid_client_metadata', 'Body must be JSON.')
    if not isinstance(b, dict):
        return _oauth_error(h, 400, 'invalid_client_metadata', 'Body must be a JSON object.')
    uris = b.get('redirect_uris')
    if not isinstance(uris, list) or not uris or len(uris) > 10 or not all(isinstance(u, str) and len(u) < 1000 for u in uris):
        return _oauth_error(h, 400, 'invalid_redirect_uri', 'redirect_uris must list the return addresses.')
    bad = [u for u in uris if not redirect_allowed(u)]
    if bad:
        return _oauth_error(h, 400, 'invalid_redirect_uri', 'This QualityCore only signs in to Claude. Not allowed: %s' % bad[0])
    method = b.get('token_endpoint_auth_method') or 'client_secret_basic'
    if method not in ('none', 'client_secret_post', 'client_secret_basic'):
        return _oauth_error(h, 400, 'invalid_client_metadata', 'Unsupported token_endpoint_auth_method.')
    grants = b.get('grant_types') or ['authorization_code', 'refresh_token']
    if not isinstance(grants, list) or any(g not in ('authorization_code', 'refresh_token') for g in grants):
        return _oauth_error(h, 400, 'invalid_client_metadata', 'Only authorization_code and refresh_token are supported.')
    name = re.sub(r'[\x00-\x1f]+', ' ', str(b.get('client_name') or 'Claude'))[:80]
    cid = 'qc-' + secrets.token_urlsafe(18)
    secret = secrets.token_urlsafe(32) if method != 'none' else None
    now = time.time()
    S.db().execute('INSERT INTO mcp_clients(client_id, secret_hash, name, redirect_uris, auth_method, created) VALUES(?,?,?,?,?,?)',
                   (cid, _h(secret) if secret else None, name, json.dumps(uris), method, now))
    out = {'client_id': cid, 'client_id_issued_at': int(now), 'client_name': name, 'redirect_uris': uris,
           'token_endpoint_auth_method': method, 'grant_types': ['authorization_code', 'refresh_token'],
           'response_types': ['code'], 'scope': SCOPE}
    if secret:
        out['client_secret'] = secret
        out['client_secret_expires_at'] = 0
    return _out(h, 201, out)


def _client(S, cid):
    r = S.db().execute('SELECT * FROM mcp_clients WHERE client_id=?', (cid or '',)).fetchone()
    if not r:
        return None
    d = dict(r)
    d['redirect_uris'] = json.loads(d['redirect_uris'] or '[]')
    return d


def _client_auth(S, h, f):
    """Returns the client for a token/revoke request, or None if its credentials are wrong."""
    cid, secret = f.get('client_id'), f.get('client_secret')
    ah = h.headers.get('Authorization') or ''
    if ah.lower().startswith('basic '):
        try:
            a, _, s = base64.b64decode(ah[6:].strip()).decode('utf-8').partition(':')
            cid, secret = urllib.parse.unquote(a), urllib.parse.unquote(s)
        except (ValueError, UnicodeDecodeError):
            return None
    c = _client(S, cid)
    if not c:
        return None
    if c['auth_method'] != 'none':
        if not secret or not c['secret_hash'] or not hmac.compare_digest(_h(secret), c['secret_hash']):
            return None
    return c


# ------------------------------------------------------------------ the sign-in page ----------------------
PAGE = '''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Connect Claude to QualityCore</title>
<style>
body{font:15px/1.45 system-ui,-apple-system,Segoe UI,sans-serif;background:#f3f5f8;color:#1d2733;margin:0}
.box{max-width:420px;margin:48px auto;background:#fff;border:1px solid #d9e0e8;border-radius:10px;padding:28px 30px}
h1{font-size:20px;margin:0 0 6px}p{margin:8px 0}.muted{color:#5b6877;font-size:13px}
label{display:block;margin:14px 0 4px;font-weight:600;font-size:13px}
input[type=text],input[type=password]{width:100%%;box-sizing:border-box;padding:9px 10px;border:1px solid #b9c4d0;border-radius:6px;font-size:15px}
.row{display:flex;gap:10px;margin-top:20px}button{flex:1;padding:10px;border-radius:6px;font-size:15px;cursor:pointer;border:1px solid #b9c4d0;background:#fff}
button.go{background:#1f5fa8;border-color:#1f5fa8;color:#fff;font-weight:600}
.err{background:#fdecec;border:1px solid #f2b8b8;color:#8a1f1f;padding:8px 10px;border-radius:6px;margin:12px 0}
ul{margin:6px 0 0 18px;padding:0}li{margin:2px 0}
</style></head><body><div class="box">
<h1>Connect Claude to QualityCore</h1>
<p><b>%(client)s</b> is asking to work in <b>%(company)s</b> QualityCore as you.</p>
<p class="muted">It will be able to:</p>
<ul class="muted"><li>read the parts, PPAP, APQP and register records your role can see</li>
<li>create and edit records your role can edit (each change is logged under your name)</li></ul>
<p class="muted">It cannot delete records, approve anything or change users and settings. After you sign in you will return to %(dest)s.</p>
%(error)s
<form method="post" action="/oauth/authorize" autocomplete="on">
<input type="hidden" name="request" value="%(rid)s">
<label for="u">User name or email</label><input id="u" type="text" name="username" value="%(username)s" autocomplete="username" required autofocus>
<label for="p">Password</label><input id="p" type="password" name="password" autocomplete="current-password" required>
<div class="row"><button type="submit" name="action" value="deny" formnovalidate>Cancel</button>
<button class="go" type="submit" name="action" value="allow">Sign in and allow</button></div>
</form>
<p class="muted" style="margin-top:18px">You can disconnect at any time in Claude's settings. Changing your QualityCore password also disconnects it.</p>
</div></body></html>'''


def _page(h, status, body, form_target=None):
    targets = "'self'" + (' ' + form_target if form_target else '')
    _out(h, status, body, 'text/html; charset=utf-8', {
        'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; form-action %s; frame-ancestors 'none'; base-uri 'none'" % targets,
        'Referrer-Policy': 'no-referrer'})


def _message_page(h, status, title, msg):
    _page(h, status, '<!doctype html><meta charset="utf-8"><title>QualityCore</title><body style="font:15px system-ui,sans-serif;'
                     'margin:40px;color:#333"><h3>%s</h3><p>%s</p></body>' % (_esc(title), _esc(msg)))


def _origin_of(uri):
    u = urllib.parse.urlsplit(uri)
    return '%s://%s' % (u.scheme, u.netloc)


def _authorize_page(S, h):
    q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(h.path).query).items()}
    c = _client(S, q.get('client_id'))
    ru = q.get('redirect_uri') or (c['redirect_uris'][0] if c and len(c['redirect_uris']) == 1 else '')
    if not c or ru not in c['redirect_uris']:
        # never redirect to an address we cannot vouch for
        return _message_page(h, 400, 'This connection link is not valid',
                             'Start again from Claude: Settings > Connectors > QualityCore > Connect.')

    def back(err, desc):
        p = {'error': err, 'error_description': desc}
        if q.get('state'):
            p['state'] = q['state']
        return _out(h, 302, headers={'Location': ru + ('&' if '?' in ru else '?') + urllib.parse.urlencode(p)})
    if q.get('response_type') != 'code':
        return back('unsupported_response_type', 'Only response_type=code is supported.')
    if not q.get('code_challenge') or (q.get('code_challenge_method') or 'plain') != 'S256':
        return back('invalid_request', 'PKCE with S256 is required.')
    base = base_url(h)
    res = (q.get('resource') or '').rstrip('/')
    if res and res not in (base + '/mcp', base):
        return back('invalid_target', 'Unknown resource.')
    scope = q.get('scope') or SCOPE
    rid = secrets.token_urlsafe(24)
    data = {'client_id': c['client_id'], 'redirect_uri': ru, 'state': q.get('state'), 'challenge': q['code_challenge'],
            'scope': scope, 'resource': res or base + '/mcp'}
    db = S.db()
    db.execute('DELETE FROM mcp_pending WHERE created < ?', (time.time() - PENDING_TTL,))
    db.execute('INSERT INTO mcp_pending(id, data, created) VALUES(?,?,?)', (rid, json.dumps(data), time.time()))
    return _render(S, h, c, data, rid)


def _render(S, h, c, data, rid, error='', username='', status=200):
    dest = urllib.parse.urlsplit(data['redirect_uri']).hostname or ''
    body = PAGE % {'client': _esc(c['name'] or 'Claude'), 'company': _esc(S.get_setting('company_name', '') or 'your'),
                   'dest': _esc(dest), 'rid': _esc(rid), 'username': _esc(username),
                   'error': ('<div class="err">%s</div>' % _esc(error)) if error else ''}
    return _page(h, status, body, _origin_of(data['redirect_uri']))


def _authorize_submit(S, h):
    o = h.headers.get('Origin')
    if o and o != 'null' and urllib.parse.urlsplit(o).netloc != (h.headers.get('X-Forwarded-Host') or h.headers.get('Host') or ''):
        return _message_page(h, 403, 'Blocked', 'Cross-site request blocked.')
    try:
        f = _form(h)
    except ValueError:
        return _message_page(h, 413, 'Too large', 'The form was too large.')
    db = S.db()
    rid = f.get('request') or ''
    r = db.execute('SELECT data, created FROM mcp_pending WHERE id=?', (rid,)).fetchone()
    if not r or time.time() - float(r['created']) > PENDING_TTL:
        return _message_page(h, 400, 'This sign-in page has expired', 'Go back to Claude and press Connect again.')
    data = json.loads(r['data'])
    c = _client(S, data['client_id'])
    if not c or data['redirect_uri'] not in c['redirect_uris']:
        return _message_page(h, 400, 'This connection link is not valid', 'Go back to Claude and press Connect again.')

    def back(params):
        if data.get('state'):
            params['state'] = data['state']
        params['iss'] = base_url(h)
        ru = data['redirect_uri']
        return _out(h, 302, headers={'Location': ru + ('&' if '?' in ru else '?') + urllib.parse.urlencode(params)})
    if f.get('action') != 'allow':
        db.execute('DELETE FROM mcp_pending WHERE id=?', (rid,))
        return back({'error': 'access_denied', 'error_description': 'The QualityCore user cancelled.'})
    user, err = _check_login(S, h, f.get('username', ''), f.get('password', ''))
    if err:
        return _render(S, h, c, data, rid, err, f.get('username', ''), 401)
    code = secrets.token_urlsafe(32)
    db.execute('DELETE FROM mcp_codes WHERE expires < ?', (time.time(),))
    db.execute('INSERT INTO mcp_codes(code_hash, client_id, user_id, redirect_uri, challenge, scope, resource, expires) VALUES(?,?,?,?,?,?,?,?)',
               (_h(code), c['client_id'], user['id'], data['redirect_uri'], data['challenge'], data['scope'], data['resource'],
                time.time() + CODE_TTL))
    db.execute('DELETE FROM mcp_pending WHERE id=?', (rid,))
    S.write_audit(user['username'], 'connector sign-in', 'users', user['id'], None, {'app': c['name']}, SOURCE)
    return back({'code': code})


def _check_login(S, h, username, password):
    """The same checks as QualityCore's own sign-in: lock-out after repeated failures, active users only."""
    import datetime as dt
    un = (username or '').strip()
    c = S.db()
    u = c.execute('SELECT * FROM users WHERE username=?', (un,)).fetchone()
    if not u and '@' in un:
        found = c.execute('SELECT * FROM users WHERE lower(email)=lower(?)', (un,)).fetchall()
        u = found[0] if len(found) == 1 else None
    time.sleep(0.3)
    if u and u['locked_until'] and u['locked_until'] > S.now():
        return None, 'Account locked after too many failed attempts. Try again after %s or ask an administrator.' % u['locked_until'][11:16]
    if not u or not u['active'] or not S.check_pw(password or '', u['pw_hash'], u['pw_salt']):
        if u:
            f = (u['failed'] or 0) + 1
            lk = (dt.datetime.now() + dt.timedelta(minutes=S.LOCK_MINUTES)).replace(microsecond=0).isoformat(sep=' ') if f >= S.LOCK_AFTER else None
            c.execute('UPDATE users SET failed=?, locked_until=? WHERE id=?', (0 if lk else f, lk, u['id']))
            S.write_audit(u['username'], 'login failed', 'users', u['id'], None, {'locked': bool(lk), 'via': SOURCE}, SOURCE)
        return None, 'Email or password is wrong.'
    if u['must_change']:
        return None, 'Please sign in to QualityCore in your browser and set a new password first, then connect again.'
    c.execute('UPDATE users SET failed=0, locked_until=NULL WHERE id=?', (u['id'],))
    return dict(u), None


# ------------------------------------------------------------------ tokens --------------------------------
def _issue(S, client_id, user, scope, resource):
    db = S.db()
    now = time.time()
    db.execute('DELETE FROM mcp_tokens WHERE expires < ?', (now,))
    access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(40)
    fp = _pw_fp(user)
    ins = 'INSERT INTO mcp_tokens(token_hash, kind, client_id, user_id, scope, resource, pw_fp, expires, created) VALUES(?,?,?,?,?,?,?,?,?)'
    db.execute(ins, (_h(access), 'access', client_id, user['id'], scope, resource, fp, now + ACCESS_TTL, now))
    db.execute(ins, (_h(refresh), 'refresh', client_id, user['id'], scope, resource, fp, now + refresh_ttl(), now))
    return {'access_token': access, 'token_type': 'Bearer', 'expires_in': ACCESS_TTL, 'refresh_token': refresh, 'scope': scope}


def _live_user(S, user_id, fp):
    u = S.db().execute('SELECT * FROM users WHERE id=? AND active=1', (user_id,)).fetchone()
    if not u or not hmac.compare_digest(_pw_fp(u), fp or '') or u['must_change']:
        return None
    return dict(u)


def _token(S, h):
    try:
        f = _form(h)
    except ValueError:
        return _oauth_error(h, 400, 'invalid_request')
    c = _client_auth(S, h, f)
    if not c:
        return _oauth_error(h, 401, 'invalid_client', 'Unknown client or wrong client secret.')
    db = S.db()
    gt = f.get('grant_type')
    if gt == 'authorization_code':
        code = f.get('code') or ''
        r = db.execute('SELECT * FROM mcp_codes WHERE code_hash=?', (_h(code),)).fetchone()
        if r:
            db.execute('DELETE FROM mcp_codes WHERE code_hash=?', (_h(code),))   # single use
        if not r or r['client_id'] != c['client_id'] or float(r['expires']) < time.time():
            return _oauth_error(h, 400, 'invalid_grant', 'The sign-in code is not valid or has expired.')
        if f.get('redirect_uri') and f['redirect_uri'] != r['redirect_uri']:
            return _oauth_error(h, 400, 'invalid_grant', 'redirect_uri does not match.')
        ver = f.get('code_verifier') or ''
        calc = base64.urlsafe_b64encode(hashlib.sha256(ver.encode('ascii', 'replace')).digest()).decode('ascii').rstrip('=')
        if not ver or not hmac.compare_digest(calc, r['challenge']):
            return _oauth_error(h, 400, 'invalid_grant', 'PKCE check failed.')
        u = db.execute('SELECT * FROM users WHERE id=? AND active=1', (r['user_id'],)).fetchone()
        if not u:
            return _oauth_error(h, 400, 'invalid_grant', 'The QualityCore user is no longer active.')
        return _out(h, 200, _issue(S, c['client_id'], dict(u), r['scope'], r['resource']))
    if gt == 'refresh_token':
        tok = f.get('refresh_token') or ''
        r = db.execute("SELECT * FROM mcp_tokens WHERE token_hash=? AND kind='refresh'", (_h(tok),)).fetchone()
        if not r or r['client_id'] != c['client_id'] or float(r['expires']) < time.time():
            return _oauth_error(h, 400, 'invalid_grant', 'Please connect QualityCore again.')
        u = _live_user(S, r['user_id'], r['pw_fp'])
        db.execute('DELETE FROM mcp_tokens WHERE token_hash=?', (_h(tok),))       # refresh tokens rotate
        if not u:
            return _oauth_error(h, 400, 'invalid_grant', 'The QualityCore user changed their password or was deactivated. Connect again.')
        return _out(h, 200, _issue(S, c['client_id'], u, r['scope'], r['resource']))
    return _oauth_error(h, 400, 'unsupported_grant_type')


def _revoke(S, h):
    try:
        f = _form(h)
    except ValueError:
        return _oauth_error(h, 400, 'invalid_request')
    c = _client_auth(S, h, f)
    if not c:
        return _oauth_error(h, 401, 'invalid_client')
    S.db().execute('DELETE FROM mcp_tokens WHERE token_hash=? AND client_id=?', (_h(f.get('token') or ''), c['client_id']))
    return _out(h, 200, {})


def _bearer_session(S, h):
    ah = h.headers.get('Authorization') or ''
    if not ah.lower().startswith('bearer '):
        return None
    r = S.db().execute("SELECT * FROM mcp_tokens WHERE token_hash=? AND kind='access'", (_h(ah[7:].strip()),)).fetchone()
    if not r or float(r['expires']) < time.time():
        return None
    base = base_url(h)
    if (r['resource'] or '').rstrip('/') not in ('', base + '/mcp', base):
        return None
    u = _live_user(S, r['user_id'], r['pw_fp'])
    if not u:
        return None
    perms, admin = S.user_perms(u)
    # Claude works in the company the person last opened in QualityCore
    if qc_company.enter_user(S, u['id'], admin) is None:
        raise S.ApiError(403, 'Your sign-in is not assigned to any company yet. Ask your QualityCore administrator to give you access.')
    return {'user': u, 'perms': perms, 'admin': admin}


# ------------------------------------------------------------------ MCP endpoint --------------------------
def _mcp(S, h, method):
    try:
        raw = _raw_body(h, 4 * 1024 * 1024)   # read first, so a refused request leaves the connection clean
    except ValueError:
        return _out(h, 413, {'error': 'Request too large.'}, headers={'Connection': 'close'})
    if method != 'POST':
        return _out(h, 405, {'error': 'Use POST.'}, headers={'Allow': 'POST'})
    sess = _bearer_session(S, h)
    if not sess:
        meta = base_url(h) + '/.well-known/oauth-protected-resource/mcp'
        return _out(h, 401, {'error': 'invalid_token', 'error_description': 'Sign in to QualityCore to use this connector.'},
                    headers={'WWW-Authenticate': 'Bearer realm="QualityCore", resource_metadata="%s"' % meta})
    try:
        msg = json.loads(raw.decode('utf-8'))
    except (ValueError, UnicodeDecodeError):
        return _out(h, 400, {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': 'Parse error'}})
    if isinstance(msg, list):
        out = [r for r in (_rpc(S, sess, h, m) for m in msg) if r is not None]
        return _out(h, 200, out) if out else _out(h, 202)
    r = _rpc(S, sess, h, msg)
    return _out(h, 200, r) if r is not None else _out(h, 202)


def _rpc(S, sess, h, m):
    if not isinstance(m, dict) or m.get('jsonrpc') != '2.0':
        return {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32600, 'message': 'Invalid request'}}
    mid, meth, params = m.get('id'), m.get('method'), m.get('params') or {}
    if 'id' not in m or meth is None:
        return None   # a notification or a response: nothing to answer
    try:
        if meth == 'initialize':
            want = params.get('protocolVersion')
            res = {'protocolVersion': want if want in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[1],
                   'capabilities': {'tools': {'listChanged': False}},
                   'serverInfo': {'name': 'qualitycore', 'title': 'QualityCore', 'version': S.VERSION},
                   'instructions': INSTRUCTIONS}
        elif meth == 'ping':
            res = {}
        elif meth == 'tools/list':
            res = {'tools': TOOL_DEFS}
        elif meth == 'tools/call':
            res = call_tool(S, sess, h, params.get('name'), params.get('arguments') or {})
        elif meth in ('resources/list', 'prompts/list'):
            res = {meth.split('/')[0]: []}
        else:
            return {'jsonrpc': '2.0', 'id': mid, 'error': {'code': -32601, 'message': 'Method not found: %s' % meth}}
    except Exception as e:  # never a bare failure
        import traceback
        traceback.print_exc()
        return {'jsonrpc': '2.0', 'id': mid, 'error': {'code': -32603, 'message': '%s: %s' % (type(e).__name__, e)}}
    return {'jsonrpc': '2.0', 'id': mid, 'result': res}


# ------------------------------------------------------------------ tools ---------------------------------
INSTRUCTIONS = ('QualityCore is the company\'s APQP / PPAP / IATF 16949 / ISO 9001 quality system. Every register is a '
                '"module" (parts, characteristics, pfmea, control_plan, ppap, ncr, eightd, calibration, ...). Part modules '
                'hold records for one part and need part_id. Use list_modules to see what this user may read and edit, '
                'describe_module for a module\'s fields, then list_records / get_record / create_record / update_record. '
                'Changes are logged under the signed-in person\'s name. Deleting and approving records is done by people '
                'in QualityCore itself. When a message names a "QualityCore Claude job", call get_claude_job with its '
                'number and follow its instructions; finish with finish_claude_job so the answer shows in QualityCore.')

_MOD = {'type': 'string', 'description': 'Module key, e.g. parts, pfmea, control_plan, ppap, ncr, eightd (see list_modules).'}
_RO = {'readOnlyHint': True, 'openWorldHint': False}
_RW = {'readOnlyHint': False, 'destructiveHint': False, 'idempotentHint': False, 'openWorldHint': False}


def _tool(name, title, desc, props=None, required=None, ann=None):
    return {'name': name, 'title': title, 'description': desc,
            'inputSchema': {'type': 'object', 'properties': props or {}, 'required': required or [], 'additionalProperties': False},
            'annotations': dict(ann or _RO, title=title)}


TOOL_DEFS = [
    _tool('get_dashboard', 'QualityCore dashboard',
          'Overview for the signed-in person: open counts (high-priority PFMEA actions, NCRs, 8Ds, overdue gauges, '
          'training, documents, incidents), their own open actions with due dates, active parts with APQP/PPAP progress, '
          'and recent activity.'),
    _tool('list_modules', 'List modules',
          'Every QualityCore module (register) this person can see, with its group, whether it is per part, and their '
          'access level (view / edit / delete/approve).'),
    _tool('describe_module', 'Describe a module',
          'The fields of one module: name, label, type, allowed options and whether required. "calc" fields are '
          'calculated by QualityCore and cannot be set.', {'module': _MOD}, ['module']),
    _tool('find_parts', 'Find parts',
          'Search parts & projects by part number, name, customer, program or any other text. Returns id, part number, '
          'revision, name, customer, PPAP level, status, APQP leader and SOP date.',
          {'query': {'type': 'string', 'description': 'Text to search for. Leave out to list all.'},
           'include_inactive': {'type': 'boolean', 'description': 'Also list parts with status Inactive. Default false.'}}),
    _tool('get_part', 'Part summary',
          'One part\'s record plus its launch status: record counts per module, PFMEA action-priority counts, open '
          'high-priority actions, APQP gate and PPAP element completion, characteristics with MSA / capability done.',
          {'part_id': {'type': 'integer'}}, ['part_id']),
    _tool('check_part', 'Check part readiness',
          'QualityCore\'s consistency check for a part (the same as the "Check" button): gaps between characteristics, '
          'process flow, PFMEA and control plan, missing MSA or capability, PPAP elements still open.',
          {'part_id': {'type': 'integer'}}, ['part_id']),
    _tool('list_records', 'List records',
          'Records of a module. Part modules need part_id. Large data fields (study data) are left out unless full=true.',
          {'module': _MOD, 'part_id': {'type': 'integer', 'description': 'Required for part modules.'},
           'query': {'type': 'string', 'description': 'Only records containing this text.'},
           'limit': {'type': 'integer', 'description': 'Max records (default 100, max 500).'},
           'full': {'type': 'boolean', 'description': 'Include large data fields. Default false.'}}, ['module']),
    _tool('get_record', 'Get record',
          'One record with every field, its version number and its attached files (with links that open in a browser '
          'signed in to QualityCore).', {'module': _MOD, 'record_id': {'type': 'integer'}}, ['module', 'record_id']),
    _tool('get_record_history', 'Record history',
          'The audit trail of one record: who created, changed or approved it, when, and what changed.',
          {'module': _MOD, 'record_id': {'type': 'integer'}}, ['module', 'record_id']),
    _tool('open_high_priority_actions', 'Open high-priority PFMEA actions',
          'Every PFMEA line across all parts with action priority H whose action is not completed, with its part.'),
    _tool('compliance_matrix', 'Compliance matrix',
          'IATF 16949 / ISO 9001 / ISO 14001 / ISO 45001 clauses and how many records support each one.'),
    _tool('create_record', 'Create record',
          'Create a record in a module the person may edit. fields is an object of field name -> value (see '
          'describe_module). Part modules need part_id. Creating a part also sets up its APQP gates, PPAP elements and '
          'PSW, as in QualityCore.',
          {'module': _MOD, 'part_id': {'type': 'integer', 'description': 'Required for part modules.'},
           'fields': {'type': 'object', 'description': 'Field name -> value.', 'additionalProperties': True}},
          ['module', 'fields'], _RW),
    _tool('update_record', 'Update record',
          'Change fields of an existing record. Only the fields given are changed. Pass the version from get_record to '
          'refuse the change if someone else edited the record meanwhile. Changing an approved record clears its '
          'approval, as in QualityCore.',
          {'module': _MOD, 'record_id': {'type': 'integer'},
           'fields': {'type': 'object', 'description': 'Field name -> new value.', 'additionalProperties': True},
           'version': {'type': 'integer', 'description': 'The record version you read (optional).'}},
          ['module', 'record_id', 'fields'], _RW),
    # ---- Claude jobs: work a QualityCore page handed to Claude in the person's own Claude account (api/qc_handoff.py)
    _tool('get_claude_job', 'Get a QualityCore Claude job',
          'A task QualityCore handed to Claude (the person pressed a Claude button in QualityCore, which opened this '
          'chat). Returns QualityCore\'s instructions for this kind of job, the person\'s task, the page context (part, '
          'record, drawing ...) and how many pictures are attached. Follow the instructions, then call finish_claude_job.',
          {'job_id': {'type': 'integer', 'description': 'The job number from the message, e.g. 12 for "job #12".'}}, ['job_id']),
    _tool('list_claude_jobs', 'List waiting Claude jobs',
          'The person\'s QualityCore Claude jobs that are still waiting for Claude, newest first. Use it when the person '
          'mentions a QualityCore job without its number.'),
    _tool('get_claude_job_image', 'Get a picture of a Claude job',
          'One picture attached to a QualityCore Claude job (for example one section of a print), with a note saying '
          'what to do with it.',
          {'job_id': {'type': 'integer'}, 'index': {'type': 'integer', 'description': 'Picture number, from 0.'}},
          ['job_id', 'index']),
    _tool('finish_claude_job', 'Finish a Claude job',
          'Hand the finished work back to QualityCore, where the person sees it on the page that asked. answer is plain '
          'text for the person; result is structured data when the job\'s instructions ask for it. A job can be finished '
          'once.',
          {'job_id': {'type': 'integer'}, 'answer': {'type': 'string', 'description': 'Plain text shown to the person.'},
           'result': {'type': 'object', 'description': 'Structured result, only when the instructions ask for one.',
                      'additionalProperties': True}},
          ['job_id', 'answer'], _RW),
    # ---- account emails (api/qc_mail.py): QualityCore queues them, Claude sends them from the admin's own mailbox
    _tool('list_waiting_emails', 'List account emails waiting to be sent',
          'Administrators only. Emails QualityCore queued for people when an administrator added them, reset their '
          'password or changed their role. Send each one exactly as given (to, subject, plain-text body) from the '
          'signed-in administrator\'s own mailbox, e.g. with the Outlook connection, one email per person and nobody '
          'else copied; then call mark_email_sent for it. The body may hold a one-time "set your password" link: send '
          'it, but do not repeat it anywhere else.'),
    _tool('mark_email_sent', 'Mark an account email sent',
          'Administrators only. After sending an email from list_waiting_emails, record it: sent=true when it went out, '
          'sent=false with a short note when it could not be sent. Each email is marked once.',
          {'email_id': {'type': 'integer'}, 'sent': {'type': 'boolean'},
           'note': {'type': 'string', 'description': 'Optional, e.g. why it failed.'}}, ['email_id', 'sent'], _RW),
    _tool('get_drawing', 'Get a Shop CAD drawing',
          'One QualityCore Shop CAD drawing: name, layers, every entity with its id, and the part and department it '
          'belongs to. Units are millimetres.', {'drawing_id': {'type': 'string'}}, ['drawing_id']),
    _tool('edit_drawing', 'Edit a Shop CAD drawing',
          'Change a Shop CAD drawing in one step: add entities (omit id), update fields of entities by id, delete '
          'entities by id, and create or change layers {name, col (ACI), on, lt: CONTINUOUS|DASHED|CENTER}. The person '
          'sees the change in Shop CAD within seconds and can undo it there. Entity schema is in the Shop CAD job\'s '
          'instructions.',
          {'drawing_id': {'type': 'string'},
           'add': {'type': 'array', 'items': {'type': 'object', 'additionalProperties': True}},
           'update': {'type': 'array', 'items': {'type': 'object', 'additionalProperties': True},
                      'description': 'Each item is {id, ...fields to set}.'},
           'delete': {'type': 'array', 'items': {'type': 'string'}, 'description': 'Entity ids to delete.'},
           'layers': {'type': 'array', 'items': {'type': 'object', 'additionalProperties': True}}},
          ['drawing_id'], dict(_RW, destructiveHint=True)),
    _tool('attach_file', 'Attach a file to a record',
          'Attach a file (a print, a DXF, a PDF ...) to a QualityCore record, the same as the paperclip in QualityCore: '
          'it goes to the record\'s attached files and the audit trail shows it under the signed-in person\'s name. '
          'Give the module and record_id (for a part: module "parts" and the part\'s id), the file name and the file '
          'content as base64. Up to 30 MB. Files are never replaced or deleted here.',
          {'module': _MOD, 'record_id': {'type': 'integer'},
           'filename': {'type': 'string', 'description': 'File name with extension, e.g. "WCCB0028291_AB_FLAT_BLANK.dxf".'},
           'content_base64': {'type': 'string', 'description': 'The file content, base64-encoded.'}},
          ['module', 'record_id', 'filename', 'content_base64'], _RW),
]


class ToolError(Exception):
    pass


def _need(S, sess, mod, level):
    if mod not in S.QM.MODULES:
        raise ToolError('Unknown module "%s". Use list_modules to see the module keys.' % mod)
    if sess['perms'].get(mod, 0) < level:
        raise ToolError('Your QualityCore role does not allow this (%s on %s). Ask an administrator.'
                        % (LEVELS[level], S.QM.MODULES[mod]['label']))


def _int(v, name):
    try:
        return int(v)
    except (TypeError, ValueError):
        raise ToolError('%s must be a whole number.' % name)


def _part(S, pid):
    p = S.db().execute('SELECT id FROM m_parts WHERE id=?', (pid,)).fetchone()
    if not p:
        raise ToolError('Part %s not found.' % pid)


def _clean_fields(S, mod, fields):
    if not isinstance(fields, dict) or not fields:
        raise ToolError('fields must be an object of field name -> value.')
    known = {f['name']: f for f in S.QM.MODULES[mod]['fields']}
    unknown = [k for k in fields if k not in known]
    calc = [k for k in fields if k in known and known[k]['type'] == 'calc']
    if unknown:
        raise ToolError('Unknown field(s) for %s: %s. Use describe_module.' % (mod, ', '.join(unknown)))
    if calc:
        raise ToolError('These fields are calculated by QualityCore and cannot be set: %s.' % ', '.join(calc))
    return dict(fields)


def call_tool(S, sess, h, name, a):
    try:
        if name == 'get_claude_job_image':
            a = a if isinstance(a, dict) else {}
            mime, data, note = qc_handoff.image(S, sess['user']['username'], _int(a.get('job_id'), 'job_id'), _int(a.get('index'), 'index'))
            return {'content': [{'type': 'text', 'text': note or 'Picture %s.' % a.get('index')},
                                {'type': 'image', 'data': data, 'mimeType': mime}], 'isError': False}
        data = _run(S, sess, h, name, a if isinstance(a, dict) else {})
        return {'content': [{'type': 'text', 'text': json.dumps(data, default=str, ensure_ascii=False)}],
                'structuredContent': data if isinstance(data, dict) else {'items': data}, 'isError': False}
    except ToolError as e:
        return {'content': [{'type': 'text', 'text': str(e)}], 'isError': True}
    except S.ApiError as e:
        return {'content': [{'type': 'text', 'text': e.msg}], 'isError': True}
    except qc_handoff.JobError as e:
        return {'content': [{'type': 'text', 'text': e.msg}], 'isError': True}


def _run(S, sess, h, name, a):
    QM = S.QM
    perms, user = sess['perms'], sess['user']
    uname = user['username']
    if name == 'get_dashboard':
        return S.dashboard(user, perms)
    if name == 'list_modules':
        groups = dict(QM.GROUPS)
        return {'modules': [{'module': k, 'label': QM.MODULES[k]['label'], 'group': groups.get(QM.MODULES[k]['group'], ''),
                             'per_part': QM.MODULES[k]['scope'] == 'part', 'access': LEVELS[min(3, perms.get(k, 0))],
                             'description': QM.MODULES[k].get('desc', '')}
                            for k in QM.MODULE_ORDER if perms.get(k, 0) >= 1],
                'you': {'username': uname, 'full_name': user.get('full_name'), 'administrator': sess['admin']}}
    if name == 'describe_module':
        mod = str(a.get('module') or '')
        _need(S, sess, mod, 1)
        m = QM.MODULES[mod]
        fields = []
        for f in m['fields']:
            d = {'name': f['name'], 'label': f['label'], 'type': f['type']}
            for k in ('options', 'required'):
                if f.get(k):
                    d[k] = f[k]
            if f['type'] == 'calc':
                d['read_only'] = True
            fields.append(d)
        return {'module': mod, 'label': m['label'], 'per_part': m['scope'] == 'part', 'one_per_part': bool(m.get('single')),
                'description': m.get('desc', ''), 'clauses': m.get('clauses', []), 'fields': fields,
                'access': LEVELS[min(3, perms.get(mod, 0))]}
    if name == 'find_parts':
        _need(S, sess, 'parts', 1)
        rows = S.list_rows('parts', q=(a.get('query') or None))
        if not a.get('include_inactive'):
            rows = [r for r in rows if r.get('status') != 'Inactive']
        keep = ('id', 'part_no', 'rev', 'name', 'customer', 'program', 'ppap_level', 'status', 'apqp_leader', 'sop_date')
        return {'parts': [{k: r.get(k) for k in keep} for r in rows[:300]], 'count': len(rows)}
    if name in ('get_part', 'check_part'):
        _need(S, sess, 'parts', 1)
        pid = _int(a.get('part_id'), 'part_id')
        _part(S, pid)
        return S.part_summary(pid) if name == 'get_part' else {'part_id': pid, 'issues': S.part_check(pid)}
    if name == 'list_records':
        mod = str(a.get('module') or '')
        _need(S, sess, mod, 1)
        pid = a.get('part_id')
        if QM.MODULES[mod]['scope'] == 'part' and not pid:
            raise ToolError('%s is kept per part: give part_id (find_parts lists them).' % QM.MODULES[mod]['label'])
        pid = _int(pid, 'part_id') if pid else None
        limit = max(1, min(500, _int(a.get('limit') or 100, 'limit')))
        rows = S.list_rows(mod, pid, a.get('query') or None, with_json=bool(a.get('full')))
        return {'module': mod, 'count': len(rows), 'records': rows[:limit], 'truncated': len(rows) > limit}
    if name in ('get_record', 'get_record_history'):
        mod = str(a.get('module') or '')
        _need(S, sess, mod, 1)
        rid = _int(a.get('record_id'), 'record_id')
        db = S.db()
        r = db.execute('SELECT * FROM %s WHERE id=?' % S.tname(mod), (rid,)).fetchone()
        if not r:
            raise ToolError('Record %s not found in %s.' % (rid, mod))
        if name == 'get_record_history':
            rows = db.execute('SELECT ts, username, action, details, ip FROM audit WHERE module=? AND record_id=? ORDER BY id DESC LIMIT 200',
                              (mod, rid)).fetchall()
            out = []
            for x in rows:
                d = dict(x)
                try:
                    d['details'] = json.loads(d['details'] or '{}')
                except ValueError:
                    pass
                d['source'] = d.pop('ip', '')
                out.append(d)
            return {'module': mod, 'record_id': rid, 'history': out}
        d = S.row_to_dict(mod, r)
        base = base_url(h)
        d['_files'] = [dict(x, link='%s/api/files/%s' % (base, x['id'])) for x in db.execute(
            'SELECT id, filename, size, uploaded_by, uploaded_at FROM files WHERE module=? AND record_id=?', (mod, rid)).fetchall()]
        return d
    if name == 'open_high_priority_actions':
        _need(S, sess, 'pfmea', 1)
        rows = [dict(r) for r in S.db().execute(
            "SELECT f.*, p.part_no, p.rev FROM m_pfmea f JOIN m_parts p ON p.id=f.part_id "
            "WHERE f.ap='H' AND COALESCE(f.action_status,'')<>'Completed'").fetchall()]
        return {'count': len(rows), 'actions': rows}
    if name == 'compliance_matrix':
        return {'clauses': S.compliance()}
    if name == 'create_record':
        mod = str(a.get('module') or '')
        _need(S, sess, mod, 2)
        m = QM.MODULES[mod]
        fields = _clean_fields(S, mod, a.get('fields'))
        pid = a.get('part_id')
        if m['scope'] == 'part':
            if not pid:
                raise ToolError('%s is kept per part: give part_id.' % m['label'])
            pid = _int(pid, 'part_id')
            _part(S, pid)
            if m.get('single') and S.db().execute('SELECT COUNT(*) FROM %s WHERE part_id=?' % S.tname(mod), (pid,)).fetchone()[0]:
                raise ToolError('This part already has a %s - update it instead.' % m['label'])
        else:
            pid = _int(pid, 'part_id') if pid else None
            if pid:
                _part(S, pid)
        new_id = S.insert_row(mod, fields, uname, pid, ip=SOURCE)
        if mod == 'parts':
            S.seed_part(new_id, uname)
        if mod == 'studies':
            st = dict(S.db().execute('SELECT * FROM m_studies WHERE id=?', (new_id,)).fetchone())
            S.update_char_from_study(st)
        r = S.db().execute('SELECT * FROM %s WHERE id=?' % S.tname(mod), (new_id,)).fetchone()
        return {'created': True, 'module': mod, 'record': S.row_to_dict(mod, r, with_json=False)}
    if name == 'update_record':
        mod = str(a.get('module') or '')
        _need(S, sess, mod, 2)
        rid = _int(a.get('record_id'), 'record_id')
        fields = _clean_fields(S, mod, a.get('fields'))
        if a.get('version') is not None:
            fields['version'] = _int(a['version'], 'version')
        ver = S.update_row(mod, rid, fields, uname, SOURCE)
        if mod == 'parts' and 'ppap_level' in fields:
            S.refresh_part_calcs(rid)
        if mod == 'studies':
            st = dict(S.db().execute('SELECT * FROM m_studies WHERE id=?', (rid,)).fetchone())
            S.update_char_from_study(st)
        r = S.db().execute('SELECT * FROM %s WHERE id=?' % S.tname(mod), (rid,)).fetchone()
        return {'updated': True, 'module': mod, 'version': ver, 'record': S.row_to_dict(mod, r, with_json=False)}
    if name in ('get_claude_job', 'list_claude_jobs', 'finish_claude_job'):
        qc_handoff.ensure_tables(S)
        if name == 'list_claude_jobs':
            return qc_handoff.list_waiting(S, uname)
        jid = _int(a.get('job_id'), 'job_id')
        if name == 'get_claude_job':
            return qc_handoff.for_claude(S, uname, jid)
        res = a.get('result')
        if res is not None and not isinstance(res, dict):
            raise ToolError('result must be an object.')
        out = qc_handoff.finish(S, uname, jid, a.get('answer'), res)
        S.write_audit(uname, 'claude job done', 'claude', jid, None, {}, SOURCE)
        return out
    if name in ('list_waiting_emails', 'mark_email_sent'):
        if not sess['admin']:
            raise ToolError('Only a QualityCore administrator can send account emails.')
        if name == 'list_waiting_emails':
            return qc_mail.waiting(S)
        try:
            return qc_mail.mark(S, uname, _int(a.get('email_id'), 'email_id'), bool(a.get('sent')), str(a.get('note') or ''))
        except ValueError as e:
            raise ToolError(str(e))
    if name == 'attach_file':
        return _attach_file(S, sess, h, uname, a)
    if name in ('get_drawing', 'edit_drawing'):
        return _drawing(S, sess, uname, name, a)
    raise ToolError('Unknown tool: %s' % name)


MAX_FILE = 30 * 1024 * 1024
_BLOB_PATH = re.compile(r'^files/[0-9a-f]{24}/[A-Za-z0-9._ -]{1,120}$')


def _internal_key():
    # the secret both QualityCore functions already share (the database token); api/blob.mjs checks the same value
    for k in ('QC_DB_TOKEN', 'TURSO_AUTH_TOKEN', 'TURSO_TOKEN', 'LIBSQL_AUTH_TOKEN'):
        v = (os.environ.get(k) or '').strip()
        if v:
            return v
    return ''


def _attach_file(S, sess, h, uname, a):
    """The paperclip, for Claude: ask api/blob.mjs for a one-file upload link (signed with the shared key instead of a
    browser session), put the bytes in private cloud storage, then record the file exactly like POST /api/files."""
    mod = str(a.get('module') or '')
    _need(S, sess, mod, 2)
    rid = _int(a.get('record_id'), 'record_id')
    if not S.db().execute('SELECT id FROM %s WHERE id=?' % S.tname(mod), (rid,)).fetchone():
        raise ToolError('Record %s not found in %s.' % (rid, mod))
    fn = re.sub(r'[^A-Za-z0-9._ -]+', '_', str(a.get('filename') or '')).strip()[:120]
    if not fn or fn.startswith('.'):
        raise ToolError('Give a file name, e.g. "print.pdf".')
    try:
        data = base64.b64decode(re.sub(r'\s+', '', str(a.get('content_base64') or '')), validate=True)
    except (ValueError, TypeError):
        raise ToolError('content_base64 is not valid base64.')
    if not data:
        raise ToolError('The file is empty.')
    if len(data) > MAX_FILE:
        raise ToolError('File too large (max 30 MB).')
    key = _internal_key()
    if not key:
        raise ToolError('Attaching files needs QualityCore\'s cloud storage, which is not set up on this server.')
    ts = str(int(time.time()))
    sig = hmac.new(key.encode('utf-8'), '|'.join(('put', mod, str(rid), fn, str(len(data)), ts)).encode('utf-8'),
                   hashlib.sha256).hexdigest()
    body = json.dumps({'module': mod, 'record_id': rid, 'filename': fn, 'size': len(data)}).encode('utf-8')
    blob_base = (os.environ.get('QC_BLOB_BASE') or '').strip().rstrip('/') or base_url(h)  # tests point it elsewhere
    rq = urllib.request.Request(blob_base + '/api/blob?op=put', data=body, method='POST',
                                headers={'Content-Type': 'application/json', 'X-QC-Internal': sig, 'X-QC-Ts': ts})
    try:
        with urllib.request.urlopen(rq, timeout=30) as r:
            up = json.loads(r.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode('utf-8')).get('error')
        except Exception:
            msg = None
        raise ToolError('Cloud storage refused the upload: %s' % (msg or e.code))
    except (urllib.error.URLError, ValueError) as e:
        raise ToolError('Could not reach cloud storage: %s' % e)
    bp = str(up.get('pathname') or '')
    if not up.get('url') or not _BLOB_PATH.match(bp):
        raise ToolError('Cloud storage gave no upload link.')
    mime = mimetypes.guess_type(fn)[0] or 'application/octet-stream'
    try:
        with urllib.request.urlopen(urllib.request.Request(up['url'], data=data, method='PUT',
                                                           headers={'Content-Type': mime}), timeout=120) as r:
            r.read()
    except urllib.error.HTTPError as e:
        raise ToolError('Upload to cloud storage failed (%s).' % e.code)
    except urllib.error.URLError as e:
        raise ToolError('Upload to cloud storage failed: %s' % e)
    stored = bp.split('/', 2)[2]
    cur = S.db().execute('INSERT INTO files(module, record_id, filename, mime, size, path, uploaded_by, uploaded_at) '
                         'VALUES(?,?,?,?,?,?,?,?)', (mod, rid, stored, mime, len(data), 'blob:' + bp, uname, S.now()))
    S.write_audit(uname, 'attach', mod, rid, None, {'file': stored, 'via': SOURCE}, SOURCE)
    fid = cur.lastrowid
    return {'attached': True, 'module': mod, 'record_id': rid, 'file_id': fid, 'filename': stored, 'size': len(data),
            'link': '%s/api/files/%s' % (base_url(h), fid)}


_ENT_TYPES = ('line', 'circle', 'arc', 'poly', 'text', 'dim', 'bal', 'fill')


def _drawing(S, sess, uname, name, a):
    did = str(a.get('drawing_id') or '')
    if not re.match(r'^[A-Za-z0-9._-]{1,160}$', did):
        raise ToolError('Give drawing_id as shown in the job context.')
    db = S.db()
    if name == 'get_drawing':
        _need(S, sess, 'parts', 1)
        r = db.execute("SELECT data FROM shopcad WHERE coll='drawings' AND id=?", (did,)).fetchone()
        if not r:
            raise ToolError('Drawing %s not found.' % did)
        d = json.loads(r['data'] or '{}')
        d.pop('tok', None)
        und = d.pop('under', None)
        if und:
            d['underlay'] = 'The customer master print is shown under this drawing (not editable here).'
        d['drawing_id'] = did
        return d
    _need(S, sess, 'parts', 2)
    with S.WRITE_LOCK:
        r = db.execute("SELECT data FROM shopcad WHERE coll='drawings' AND id=?", (did,)).fetchone()
        if not r:
            raise ToolError('Drawing %s not found.' % did)
        d = json.loads(r['data'] or '{}')
        ents, layers = d.get('ents') or [], d.get('layers') or []
        have = {e.get('id') for e in ents}
        added, changed, deleted = [], 0, 0
        for l in a.get('layers') or []:
            if not isinstance(l, dict) or not str(l.get('name') or '').strip():
                raise ToolError('Every layer needs a name.')
            x = next((y for y in layers if y.get('name') == l['name']), None)
            if x:
                x.update(l)
            else:
                layers.append(dict({'col': 7, 'on': True, 'lt': 'CONTINUOUS'}, **l))
        for e in a.get('add') or []:
            if not isinstance(e, dict) or e.get('t') not in _ENT_TYPES:
                raise ToolError('Each entity to add needs t, one of %s.' % ', '.join(_ENT_TYPES))
            e = dict(e)
            e['id'] = secrets.token_hex(4)
            while e['id'] in have:
                e['id'] = secrets.token_hex(4)
            have.add(e['id'])
            e['l'] = str(e.get('l') or (layers[0]['name'] if layers else '0'))
            if not any(y.get('name') == e['l'] for y in layers):
                layers.append({'name': e['l'], 'col': 7, 'on': True, 'lt': 'CONTINUOUS'})
            ents.append(e)
            added.append(e['id'])
        for u in a.get('update') or []:
            if not isinstance(u, dict):
                continue
            x = next((y for y in ents if y.get('id') == u.get('id')), None)
            if x:
                x.update({k: v for k, v in u.items() if k != 'id'})
                changed += 1
        gone = {str(i) for i in (a.get('delete') or [])}
        if gone:
            before = len(ents)
            ents = [e for e in ents if e.get('id') not in gone]
            deleted = before - len(ents)
        d['ents'], d['layers'] = ents, layers
        d['tok'] = 'claude-' + secrets.token_hex(4)   # Shop CAD reloads the drawing when tok changes
        d['at'] = int(time.time() * 1000)
        txt = json.dumps(d)
        if len(txt) > 3 * 1024 * 1024:
            raise ToolError('The drawing would be over 3 MB.')
        db.execute("INSERT OR REPLACE INTO shopcad(coll, id, data, updated, updated_by) VALUES('drawings',?,?,?,?)",
                   (did, txt, time.time(), uname))
        S.write_audit(uname, 'update', 'shopcad', None, None, {'what': 'drawings', 'id': did, 'name': d.get('name') or '',
                                                             'added': len(added), 'changed': changed, 'deleted': deleted}, SOURCE)
        db.commit()
    return {'drawing_id': did, 'added_ids': added, 'changed': changed, 'deleted': deleted,
            'entities': len(ents), 'shown_in_shop_cad': True}
