"""QualityCore cloud edition - Vercel Function. Every /api/ request of the website comes here and is answered by
the same QualityCore server code that runs in the browser edition, against one shared database."""
import hmac
import json
import os
import sys
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qc_cloud  # noqa: E402

_ERR = None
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
        return self.route(method)

    def _json(self, status, obj):
        body = json.dumps(obj).encode('utf-8')
        self.send_response(status)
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
        self._json(405, {'error': 'Method not allowed'})

    def log_message(self, *a):
        pass
