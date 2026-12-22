"""QualityCore cloud edition - Vercel Function. Every /api/ request of the website comes here and is answered by
the same QualityCore server code that runs in the browser edition, against one shared database."""
import hmac
import mimetypes
import re
import json
import os
import sys
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qc_cloud  # noqa: E402
import qc_mcp  # noqa: E402
import qc_handoff  # noqa: E402
import qc_cleanup  # noqa: E402
import qc_mail  # noqa: E402
import qc_company  # noqa: E402
import qc_contact  # noqa: E402
import qc_tenant  # noqa: E402
import qc_training  # noqa: E402

_ERR = None
MOVE_ORIGIN = 'https://ddruer.github.io'
try:
    S = qc_cloud.setup()
    Base = S.Handler
except Exception as e:  # the site still answers, with the reason, instead of a blank failure
    _ERR = '%s: %s' % (type(e).__name__, e)
    traceback.print_exc()
    S, Base = None, BaseHTTPRequestHandler


def _fix_path(raw):
    """Vercel may hand us the rewritten path (/api/index?__p=...) - turn it back into /api/<path>?<query>."""
    u = urllib.parse.urlsplit(raw)
    q = urllib.parse.parse_qsl(u.query, keep_blank_values=True)
    p = [v for k, v in q if k == '__p']
    if u.path.rstrip('/') in ('/api/index', '/api/index.py', '/api') and p:
        rest = urllib.parse.urlencode([(k, v) for k, v in q if k != '__p'])
        return '/api/' + p[0].lstrip('/') + ('?' + rest if rest else '')
    return raw


class handler(Base):
    def _go(self, method):
        qc_company.leave()  # every request starts in no company; the person's own is chosen below
        try:
            self._go2(method)
        finally:
            qc_company.leave()

    def _go2(self, method):
        self.path = _fix_path(self.path)
        if _ERR:
            return self._json(503, {'error': 'QualityCore cannot reach its database yet: ' + _ERR})
        if self.path.split('?')[0].rstrip('/') == '/api/cloud/import':
            return self._import()
        if self.path.split('?')[0].rstrip('/') == '/api/setup':
            # the shared copy is never set up from an open form: its data is moved in, or created by the owner
            return self._json(403, {'error': 'This shared QualityCore is already set up. Ask your administrator for a sign-in.'})
        try:
            S.db()  # make sure the per-thread connection exists
        except Exception as e:
            return self._json(503, {'error': 'Database unavailable: %s' % e})
        if self.path.split('?')[0].rstrip('/') in ('/api/site-admin', '/site/admin.html', '/site/admin') and method == 'GET':
            return self._site_admin()   # the website admin panel: sent only to the owner account
        if self.path.split('?')[0].rstrip('/') == '/api/site-version' and method == 'GET':
            # what is running right now, from the hosting's own build details (the admin panel's change log checks
            # its list against this); the same facts are public in the GitHub repository
            if not self._is_owner():
                return self._json(403, {'error': 'Only the site owner can see this.'})
            env = os.environ.get
            return self._json(200, {
                'commit': env('VERCEL_GIT_COMMIT_SHA') or None,
                'message': (env('VERCEL_GIT_COMMIT_MESSAGE') or '').split('\n')[0] or None,
                'author': env('VERCEL_GIT_COMMIT_AUTHOR_NAME') or None,
                'login': env('VERCEL_GIT_COMMIT_AUTHOR_LOGIN') or None,
                'branch': env('VERCEL_GIT_COMMIT_REF') or None,
                'repo': ('%s/%s' % (env('VERCEL_GIT_REPO_OWNER'), env('VERCEL_GIT_REPO_SLUG'))) if env('VERCEL_GIT_REPO_SLUG') else None,
                'host': 'Vercel', 'project': 'qualitycore', 'environment': env('VERCEL_ENV') or None,
                'region': env('VERCEL_REGION') or None, 'deployment': env('VERCEL_DEPLOYMENT_ID') or None})
        try:
            if qc_training.handle(S, self, method):  # TKOT Training accounts (separate from QualityCore sign-ins)
                return
            if qc_contact.handle(S, self, method):  # the tkotrss.com contact form and its inbox (no company needed)
                return
        except Exception as e:  # never a bare "Internal Server Error"
            traceback.print_exc()
            return self._json(500, {'error': 'Server error: %s: %s' % (type(e).__name__, e)})
        try:
            qc_cleanup.maybe_run(S)  # one-time duplicate part clean-up; production only, logs its result
        except Exception:  # never stops the request
            traceback.print_exc()
        try:
            refused = qc_company.enter_request(S, self)  # the company this person is working in
        except Exception as e:
            traceback.print_exc()
            return self._json(503, {'error': 'Could not open your company: %s: %s' % (type(e).__name__, e)})
        if refused:
            return self._json(403, {'error': refused})
        try:
            if qc_company.handle(S, self, method):  # the company list at the top left: switch, add, who may open
                return
            if qc_tenant.handle(S, self, method):  # people, roles, sign-ins and backups: kept to the open company
                return
            if qc_mcp.handle(S, self, method):  # the Claude connector: /mcp, /oauth/..., /.well-known/oauth-...
                return
            if qc_handoff.handle(S, self, method):  # Claude jobs: work handed to Claude in the person's own account
                return
            if qc_mail.handle(S, self, method):  # the "set your password" page linked from account emails
                return
            if self._blob_files(method):
                return
        except S.ApiError as e:
            return self.send(e.status, {'error': e.msg})
        except Exception as e:  # never a bare "Internal Server Error"
            traceback.print_exc()
            return self._json(500, {'error': 'Server error: %s: %s' % (type(e).__name__, e)})
        snap = qc_mail.before(S, self, method)  # admin user changes -> account email in the outbox
        p = self.path.split('?')[0].rstrip('/')
        new_user = method == 'POST' and p == '/api/admin/users'
        max_uid = S.db().execute('SELECT COALESCE(MAX(id), 0) FROM users').fetchone()[0] if new_user else 0
        self.route(method)
        qc_mail.after(S, self, snap)
        try:
            comp = qc_company.current()
            if new_user and comp:  # a person added while working in a company may open that company
                for (uid,) in S.db().execute('SELECT id FROM users WHERE id>?', (max_uid,)).fetchall():
                    qc_company.grant(S, uid, comp['id'])
            if method == 'PUT' and p == '/api/admin/settings':
                qc_company.sync_name(S)
        except Exception:
            traceback.print_exc()

    def _blob_files(self, method):
        """Attachments live in Vercel Blob (api/blob.mjs hands out signed links). Here: record an uploaded file,
        and send 'open file' clicks to the signed link."""
        p = urllib.parse.urlsplit(self.path).path.rstrip('/')
        m = re.match(r'^/api/files/(\d+)$', p)
        if method == 'GET' and m:
            f = S.db().execute('SELECT path FROM files WHERE id=?', (int(m.group(1)),)).fetchone()
            if f and str(f['path'] or '').startswith('blob:'):
                self.send_response(302)
                self.send_header('Location', '/api/blob?op=get&id=%s' % m.group(1))
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Content-Length', '0')
                self.end_headers()
                return True
            return False
        if method == 'POST' and p == '/api/files':
            self.origin_ok()
            sess = self.session()
            self.csrf_ok(sess)
            if sess['user']['must_change']:
                raise S.ApiError(403, 'You must change your password first.')
            b = self.body()
            if not b.get('blob_path'):
                raise S.ApiError(400, 'Attachments are uploaded to cloud storage - reload the page and try again.')
            mod = b.get('module')
            self.need(sess, mod, 2)
            bp = str(b['blob_path'])
            if not re.match(r'^files/[0-9a-f]{24}/[A-Za-z0-9._ -]{1,120}$', bp):
                raise S.ApiError(400, 'Bad file reference.')
            fn = bp.split('/', 2)[2]
            uname = sess['user']['username']
            c = S.db()
            cur = c.execute('INSERT INTO files(module, record_id, filename, mime, size, path, uploaded_by, uploaded_at) VALUES(?,?,?,?,?,?,?,?)',
                            (mod, int(b.get('record_id')), fn, mimetypes.guess_type(fn)[0] or 'application/octet-stream',
                             int(b.get('size') or 0), 'blob:' + bp, uname, S.now()))
            S.write_audit(uname, 'attach', mod, int(b.get('record_id')), None, {'file': fn}, self.ip())
            self.send(200, {'id': cur.lastrowid})
            return True
        return False

    def _is_owner(self):
        try:
            uid = qc_company.session_user_id(S, self)
            return bool(uid) and qc_company.is_owner(S, uid)
        except Exception:
            traceback.print_exc()
            return False

    def _site_admin(self):
        """The admin panel is not a public file: it is put together here and sent only to the signed-in owner."""
        if self._is_owner():
            root = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'site')
            if not os.path.isdir(root):
                root = '/var/task/site'
            rd = lambda n: open(os.path.join(root, n), encoding='utf-8').read()
            page = rd('_admin_page.html').replace('<!--#header-->', rd('_header.html')).replace('<!--#footer-->', rd('_footer.html'))
            status = 200
        else:
            status = 403
            page = ('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                    '<meta name="robots" content="noindex,nofollow"><title>Private page</title><link rel="stylesheet" href="/site/styles.css"></head>'
                    '<body><main class="band"><div class="wrap" style="max-width:560px"><h1 style="font-size:28px">This page is private</h1>'
                    '<p>Only the site owner can open it. If that is you, sign in with your TKOT admin account, then open this page again.</p>'
                    '<p><a class="btn primary" href="/index.html">Sign in</a> <a class="btn ghost" href="/site/">Back to the website</a></p></div></main></body></html>')
        body = page.encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Cache-Control', 'no-store, private')
        self.send_header('X-Robots-Tag', 'noindex, nofollow')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status, obj):
        body = json.dumps(obj).encode('utf-8')
        self.send_response(status)
        self._cors()
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _import(self):
        tok = os.environ.get('QC_IMPORT_TOKEN') or ''
        given = self.headers.get('X-Import-Token') or ''
        if self.command != 'POST' or not tok or not hmac.compare_digest(tok, given):
            return self._json(403, {'error': 'Not allowed.'})
        if S.get_setting('cloud_imported', ''):
            return self._json(409, {'error': 'Data was already moved into this shared copy.'})
        try:
            n = int(self.headers.get('Content-Length') or 0)
            payload = json.loads(self.rfile.read(n).decode('utf-8'))
            out = qc_cloud.import_step(S, payload)
            if payload.get('step') == 'finish':
                S.set_setting('cloud_imported', S.now())
            return self._json(200, out)
        except Exception as e:
            traceback.print_exc()
            return self._json(400, {'error': '%s: %s' % (type(e).__name__, e)})

    def do_GET(self):
        self._go('GET')

    def do_HEAD(self):
        self._go('GET')

    def do_POST(self):
        self._go('POST')

    def do_PUT(self):
        self._go('PUT')

    def do_DELETE(self):
        self._go('DELETE')

    def do_OPTIONS(self):
        # preflight for the one-time data move from the browser edition (GitHub Pages)
        self.path = _fix_path(self.path)
        if qc_mcp._route(self.path.split('?')[0].rstrip('/')).startswith('/api/oauth/') and not _ERR:
            qc_mcp.handle(S, self, 'OPTIONS')
            return
        if self.path.split('?')[0].rstrip('/') == '/api/cloud/import' and self.headers.get('Origin') == MOVE_ORIGIN:
            self.send_response(204)
            self._cors()
            self.send_header('Access-Control-Allow-Methods', 'POST')
            self.send_header('Access-Control-Allow-Headers', 'Content-Type, X-Import-Token')
            self.send_header('Access-Control-Max-Age', '600')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        self._json(405, {'error': 'Method not allowed'})

    def _cors(self):
        if self.headers.get('Origin') == MOVE_ORIGIN and self.path.split('?')[0].rstrip('/') == '/api/cloud/import':
            self.send_header('Access-Control-Allow-Origin', MOVE_ORIGIN)
            self.send_header('Vary', 'Origin')

    def log_message(self, *a):
        pass
