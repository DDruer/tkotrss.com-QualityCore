"""Website contact form (tkotrss.com): visitors send a message; QualityCore administrators read them.

The message is kept in the shared database (table web_contacts, not tied to any company). A short notice that a
message is waiting is put in the account-email outbox (mail_outbox, kind 'contact') for the administrator's mailbox,
at most one notice at a time. The notice holds no text the visitor wrote, so nothing a visitor types reaches the
Claude session that sends outbox emails.

    POST /api/contact                    {name, phone, email, department, message, company?, page?}   anyone
    GET  /api/contact/inbox              -> {messages: [...]}                                          administrators
    PUT  /api/contact/<id>               {status: new|handled, note?}                                 administrators
Standard-library Python only.
"""
import hashlib
import json
import re
import time
import urllib.parse

DDL = '''
CREATE TABLE IF NOT EXISTS web_contacts(id INTEGER PRIMARY KEY AUTOINCREMENT, created TEXT, created_ts REAL,
    name TEXT, company TEXT, phone TEXT, email TEXT, department TEXT, message TEXT, page TEXT, ip_hash TEXT,
    status TEXT DEFAULT 'new', note TEXT, handled_by TEXT, handled_at TEXT);
CREATE INDEX IF NOT EXISTS web_contacts_ts ON web_contacts(created_ts);
'''
NOTIFY_TO = [('ddruer@tkotrss.com', 'Derek Druer'), ('ckan@tkotrss.com', 'Christina Kan')]   # each gets the 'new message' notice
ALLOWED_ORIGINS = {'tkotrss.com', 'www.tkotrss.com'}
DEPARTMENTS = ['Quality & IATF services', 'Training', 'Fractional financial services', 'HR and health & safety',
               'Environmental management', 'Staffing for my company', "I'm looking for work", 'Grants & funding',
               'QualityCore software', 'Free quality documents', 'FlexERP software', 'Tax & bookkeeping appointment', 'Appointment or quote request', 'Training order', 'Software quote', 'General question', 'Something else']
LIMITS = {'name': 120, 'company': 160, 'phone': 40, 'email': 200, 'message': 7000, 'page': 200}   # message: about 1,000 words
PER_IP_HOUR = 5          # messages one address may send in an hour
ALL_TEN_MIN = 40         # messages everybody together may send in ten minutes (stops a flood)
EMAIL_RE = re.compile(r'^[^\s@<>"]+@[^\s@<>"]+\.[^\s@<>"]+$')
_ready = {}


def _path(h):
    return urllib.parse.urlsplit(h.path).path.rstrip('/')


def ensure_tables(S):
    if not _ready.get('tables'):
        S.db().executescript(DDL)
        _ready['tables'] = True


def _clean(v, n):
    s = str(v if v is not None else '').replace('\r\n', '\n').replace('\x00', '').strip()
    s = ''.join(ch for ch in s if ch == '\n' or ch == '\t' or ord(ch) >= 32)
    return s[:n]


def _ip_hash(h):
    fwd = (h.headers.get('X-Forwarded-For') or '').split(',')[0].strip()
    ip = fwd or (h.headers.get('X-Real-Ip') or '') or str((getattr(h, 'client_address', None) or [''])[0])
    return hashlib.sha256(('tkot-contact:' + ip).encode('utf-8')).hexdigest()[:32]


def _origin_ok(h):
    o = h.headers.get('Origin')
    if not o:
        return True
    host = urllib.parse.urlparse(o).netloc.lower()
    return host == (h.headers.get('Host') or '').lower() or host in ALLOWED_ORIGINS


def submit(S, h, data):
    """Validate and store one message. Returns (status, body)."""
    if not isinstance(data, dict):
        return 400, {'error': 'Bad request.'}
    if _clean(data.get('website'), 200):   # the hidden field only robots fill in: pretend it worked
        return 200, {'ok': True}
    f = {k: _clean(data.get(k), n) for k, n in LIMITS.items()}
    dept = _clean(data.get('department'), 80)
    missing = []
    if not f['name']:
        missing.append('your name')
    if len(re.sub(r'\D', '', f['phone'])) < 7:
        missing.append('a phone number')
    if not EMAIL_RE.match(f['email']):
        missing.append('a valid email')
    if dept not in DEPARTMENTS:
        missing.append('what you are looking for')
    if not f['message']:
        missing.append('a short message')
    if missing:
        return 400, {'error': 'Please add ' + ', '.join(missing) + '.'}
    ensure_tables(S)
    c = S.db()
    now = time.time()
    iph = _ip_hash(h)
    mine = c.execute('SELECT COUNT(*) FROM web_contacts WHERE ip_hash=? AND created_ts>?', (iph, now - 3600)).fetchone()[0]
    allc = c.execute('SELECT COUNT(*) FROM web_contacts WHERE created_ts>?', (now - 600,)).fetchone()[0]
    if mine >= PER_IP_HOUR or allc >= ALL_TEN_MIN:
        return 429, {'error': 'Too many messages were sent just now. Please try again later.'}
    with S.WRITE_LOCK:
        cur = c.execute('INSERT INTO web_contacts(created, created_ts, name, company, phone, email, department, message, page, '
                  "ip_hash, status) VALUES(?,?,?,?,?,?,?,?,?,?,'new')",
                  (S.now(), now, f['name'], f['company'], f['phone'], f['email'], dept, f['message'], f['page'], iph))
        _notify(S, h, c)
        c.commit()
    if dept == 'Training order':
        import qc_training
        qc_training.link_order(S, h, cur.lastrowid)   # shows under 'My training' when the buyer is logged in
    return 200, {'ok': True}


def _notify(S, h, c):
    """One waiting notice per person is enough: it says how to open the inbox, and holds nothing the visitor wrote."""
    try:
        import qc_mail
        qc_mail.ensure_tables(S)
        n = c.execute("SELECT COUNT(*) FROM web_contacts WHERE status='new'").fetchone()[0]
        link = qc_mail._base(h) + '/site/inbox.html'
        for to, who in NOTIFY_TO:
            if c.execute("SELECT 1 FROM mail_outbox WHERE kind='contact' AND status='waiting' AND lower(to_email)=?",
                         (to.lower(),)).fetchone():
                continue
            body = ('Hi %s,\n\nThere %s %d new message%s from the contact form on tkotrss.com.\n\n'
                    'Read and answer them here (sign in to QualityCore as an administrator first):\n%s\n\n'
                    '- QualityCore website inbox' % (who.split()[0], 'is' if n == 1 else 'are', n, '' if n == 1 else 's', link))
            c.execute('INSERT INTO mail_outbox(kind, user_id, to_email, to_name, subject, body, link, status, created, created_by) '
                      "VALUES('contact', NULL, ?, ?, 'New message from the tkotrss.com contact form', ?, '', "
                      "'waiting', ?, 'website')", (to, who, body, S.now()))
    except Exception as e:  # a notice that cannot be queued never loses the message itself
        print('contact notice not queued: %s' % e)


def _admin(S, h, method):
    sess = h.session(required=False)
    if not sess:
        return None, (401, {'error': 'Please sign in to QualityCore first.'})
    if not sess['admin']:
        return None, (403, {'error': 'Only a QualityCore administrator can read website messages.'})
    if method != 'GET':
        try:
            h.csrf_ok(sess)
        except S.ApiError as e:
            return None, (e.status, {'error': e.msg})
    return sess, None


def handle(S, h, method):
    p = _path(h)
    if p != '/api/contact' and not p.startswith('/api/contact/'):
        return False
    import qc_company
    with qc_company.use(None):   # one inbox for the whole site, whatever company the reader works in
        status, body = _handle(S, h, method, p)
    h.send(status, body)
    return True


def _handle(S, h, method, p):
    if p == '/api/contact':
        if method != 'POST':
            return 405, {'error': 'Method not allowed.'}
        n = int(h.headers.get('Content-Length') or 0)
        if n > 20000:
            return 413, {'error': 'Message too long.'}
        raw = h.rfile.read(n) if n else b''   # read it first, even when refusing, so the connection stays clean
        if not _origin_ok(h):
            return 403, {'error': 'Cross-site request blocked.'}
        ctype = (h.headers.get('Content-Type') or '').lower()
        try:
            if 'application/x-www-form-urlencoded' in ctype:
                data = {k: v[0] for k, v in urllib.parse.parse_qs(raw.decode('utf-8')).items()}
            else:
                data = json.loads(raw.decode('utf-8') or '{}')
        except Exception:
            return 400, {'error': 'Bad request.'}
        return submit(S, h, data)
    n = int(h.headers.get('Content-Length') or 0)
    if n > 20000:
        return 413, {'error': 'Request too large.'}
    raw = h.rfile.read(n) if n else b''
    sess, err = _admin(S, h, method)
    if err:
        return err
    ensure_tables(S)
    c = S.db()
    if p == '/api/contact/inbox' and method == 'GET':
        rows = c.execute('SELECT id, created, name, company, phone, email, department, message, page, status, note, '
                         'handled_by, handled_at FROM web_contacts ORDER BY id DESC LIMIT 500').fetchall()
        return 200, {'messages': [dict(r) for r in rows]}
    m = re.match(r'^/api/contact/(\d+)$', p)
    if m and method == 'PUT':
        try:
            b = json.loads(raw.decode('utf-8') or '{}')
        except Exception:
            return 400, {'error': 'Bad request.'}
        st = b.get('status')
        if st not in ('new', 'handled'):
            return 400, {'error': 'status must be new or handled.'}
        uname = sess['user']['username']
        with S.WRITE_LOCK:
            cur = c.execute('UPDATE web_contacts SET status=?, note=?, handled_by=?, handled_at=? WHERE id=?',
                            (st, _clean(b.get('note'), 1000), uname if st == 'handled' else None,
                             S.now() if st == 'handled' else None, int(m.group(1))))
            if not getattr(cur, 'rowcount', 1):
                return 404, {'error': 'Message not found.'}
            c.commit()
        return 200, {'ok': True}
    return 404, {'error': 'Not found.'}
