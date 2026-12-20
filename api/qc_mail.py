"""Account emails without any mail password or API key.

When an administrator adds a user, resets a user's password, or changes a user's role or re-activates them,
QualityCore writes the email the person should get into an outbox (table mail_outbox). Nothing here talks to a mail
server: Claude, signed in to QualityCore through the connector as an administrator, picks the waiting emails up with
list_waiting_emails, sends them from the administrator's own mailbox (ddruer@tkotrss.com, through the Outlook
connection already signed in to Claude), and marks each one with mark_email_sent.

New-user and reset emails carry a one-time link where the person sets their own password, so no password is ever
written into an email. A link works once, for LINK_HOURS, and a newer link for the same person replaces older ones.

Web addresses:
  GET  /api/mail/set-password?t=<token>    the "set your password" page
  POST /api/mail/set-password              {t, password, confirm}
"""
import hashlib
import html
import json
import re
import secrets
import time
import traceback
import urllib.parse

DDL = '''
CREATE TABLE IF NOT EXISTS mail_outbox(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, user_id INTEGER, to_email TEXT,
    to_name TEXT, subject TEXT, body TEXT, link TEXT, status TEXT DEFAULT 'waiting', created TEXT, created_by TEXT,
    sent_at TEXT, sent_by TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS mail_links(token_hash TEXT PRIMARY KEY, user_id INTEGER, purpose TEXT, created REAL,
    expires REAL, used REAL);
'''

LINK_HOURS = 72
SENDER = 'ddruer@tkotrss.com'
_ready = {}


def ensure_tables(S):
    if not _ready.get('tables'):
        S.db().executescript(DDL)
        _ready['tables'] = True


def _hash(tok):
    return hashlib.sha256(tok.encode('utf-8')).hexdigest()


def _base(h):
    import qc_mcp
    return qc_mcp.base_url(h)


def _path(h):
    return urllib.parse.urlsplit(h.path).path.rstrip('/')


# ------------------------------------------------------------------ noticing admin changes to users ----------
def before(S, h, method):
    """Called before QualityCore answers a request: remember what an admin user change will be compared against."""
    p = _path(h)
    try:
        c = S.db()
        if method == 'POST' and p == '/api/admin/users':
            return {'kind': 'create', 'max_id': c.execute('SELECT COALESCE(MAX(id),0) FROM users').fetchone()[0]}
        m = re.match(r'^/api/admin/users/(\d+)/reset$', p)
        if method == 'POST' and m:
            r = c.execute('SELECT pw_hash FROM users WHERE id=?', (int(m.group(1)),)).fetchone()
            return {'kind': 'reset', 'uid': int(m.group(1)), 'pw_hash': r['pw_hash'] if r else None} if r else None
        m = re.match(r'^/api/admin/users/(\d+)$', p)
        if method == 'PUT' and m:
            r = c.execute('SELECT role_id, active FROM users WHERE id=?', (int(m.group(1)),)).fetchone()
            return {'kind': 'update', 'uid': int(m.group(1)), 'role_id': r['role_id'], 'active': r['active']} if r else None
    except Exception:
        traceback.print_exc()
    return None


def after(S, h, snap):
    """Called after QualityCore answered: if the change really happened, put the person's email in the outbox."""
    if not snap:
        return
    try:
        ensure_tables(S)
        c = S.db()
        by = _admin_name(h)
        if snap['kind'] == 'create':
            for u in c.execute('SELECT * FROM users WHERE id>? ORDER BY id', (snap['max_id'],)).fetchall():
                _queue(S, h, 'welcome', dict(u), by)
        elif snap['kind'] == 'reset':
            u = c.execute('SELECT * FROM users WHERE id=?', (snap['uid'],)).fetchone()
            if u and u['pw_hash'] != snap['pw_hash']:
                _queue(S, h, 'reset', dict(u), by)
        elif snap['kind'] == 'update':
            u = c.execute('SELECT * FROM users WHERE id=?', (snap['uid'],)).fetchone()
            if u and u['active'] and (u['role_id'] != snap['role_id'] or not snap['active']):
                _queue(S, h, 'access', dict(u), by, reactivated=not snap['active'])
        c.commit()
    except Exception:  # an email that could not be queued never breaks the user change itself
        traceback.print_exc()


def _admin_name(h):
    try:
        return h.session()['user']['username']
    except Exception:
        return 'administrator'


def _new_link(S, h, uid, purpose):
    tok = secrets.token_urlsafe(32)
    t = time.time()
    c = S.db()
    c.execute('UPDATE mail_links SET used=? WHERE user_id=? AND used IS NULL', (t, uid))  # older links stop working
    c.execute('INSERT INTO mail_links(token_hash, user_id, purpose, created, expires) VALUES(?,?,?,?,?)',
              (_hash(tok), uid, purpose, t, t + LINK_HOURS * 3600))
    return '%s/api/mail/set-password?t=%s' % (_base(h), tok)


def _queue(S, h, kind, u, by, reactivated=False):
    email = (u.get('email') or '').strip()
    if not email:
        print('account email: %s has no email address, nothing queued' % u.get('username'))
        return
    c = S.db()
    company = S.get_setting('company_name', '') or 'QualityCore'
    role = c.execute('SELECT name FROM roles WHERE id=?', (u.get('role_id'),)).fetchone()
    role = role['name'] if role else ''
    name = u.get('full_name') or u.get('username')
    site = _base(h) + '/'
    link = ''
    if kind == 'welcome':
        link = _new_link(S, h, u['id'], 'welcome')
        subject = 'Your %s QualityCore account' % company
        body = ('Hi %s,\n\nYou have been added to %s QualityCore, the company\'s quality system (APQP, PPAP, PFMEA, '
                'control plans, NCRs and the other quality registers).\n\nUser name: %s\nRole: %s\n\n'
                'Set your password with this link (it works once, for %d hours):\n%s\n\n'
                'After that, sign in at %s with your user name or this email address.\n\n'
                'If you were not expecting this, reply to this email.\n\nDerek Druer\n%s'
                % (name, company, u['username'], role, LINK_HOURS, link, site, SENDER))
    elif kind == 'reset':
        link = _new_link(S, h, u['id'], 'reset')
        subject = 'Your QualityCore password was reset'
        body = ('Hi %s,\n\nYour %s QualityCore password was reset by an administrator, and you were signed out.\n\n'
                'Set a new password with this link (it works once, for %d hours):\n%s\n\n'
                'Your user name is %s. If you did not ask for this, reply to this email.\n\nDerek Druer\n%s'
                % (name, company, LINK_HOURS, link, u['username'], SENDER))
    else:
        subject = 'Your QualityCore access changed'
        what = ('Your %s QualityCore account is active again' % company) if reactivated else \
               ('Your role in %s QualityCore changed' % company)
        body = ('Hi %s,\n\n%s. Your role is now: %s.\n\nSign in at %s with user name %s to see what you can open and '
                'edit.\n\nIf you have questions, reply to this email.\n\nDerek Druer\n%s'
                % (name, what, role, site, u['username'], SENDER))
    c.execute('INSERT INTO mail_outbox(kind, user_id, to_email, to_name, subject, body, link, status, created, created_by) '
              "VALUES(?,?,?,?,?,?,?,'waiting',?,?)", (kind, u['id'], email, name, subject, body, link, S.now(), by))
    S.write_audit(by, 'queue email', 'users', u['id'], None, {'kind': kind, 'to': email}, '')
    print('account email queued: %s to %s' % (kind, email))


# ------------------------------------------------------------------ for Claude (connector tools) -------------
def waiting(S):
    ensure_tables(S)
    rows = S.db().execute("SELECT id, kind, to_email, to_name, subject, body, created, created_by FROM mail_outbox "
                          "WHERE status='waiting' ORDER BY id").fetchall()
    return {'sender': SENDER, 'count': len(rows), 'emails': [dict(r) for r in rows]}


def mark(S, uname, eid, sent, note=''):
    ensure_tables(S)
    c = S.db()
    r = c.execute('SELECT status, body, link FROM mail_outbox WHERE id=?', (eid,)).fetchone()
    if not r:
        raise ValueError('Email %s not found.' % eid)
    if r['status'] != 'waiting':
        raise ValueError('Email %s was already marked %s.' % (eid, r['status']))
    status = 'sent' if sent else 'failed'
    body = r['body']
    if sent and r['link']:  # the one-time link is no longer kept once it has gone out
        body = body.replace(r['link'], '[one-time link, removed after sending]')
    c.execute('UPDATE mail_outbox SET status=?, sent_at=?, sent_by=?, note=?, body=?, link=? WHERE id=?',
              (status, S.now(), uname, (note or '')[:500], body, '' if sent else r['link'], eid))
    S.write_audit(uname, 'email ' + status, 'users', None, None, {'email': eid, 'note': (note or '')[:200]}, '')
    c.commit()
    return {'id': eid, 'status': status}


# ------------------------------------------------------------------ the "set your password" page ------------
PAGE = '''<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Set your QualityCore password</title>
<style>
body{font:15px/1.45 system-ui,-apple-system,Segoe UI,sans-serif;background:#f3f5f8;color:#1d2733;margin:0}
.box{max-width:420px;margin:48px auto;background:#fff;border:1px solid #d9e0e8;border-radius:10px;padding:28px 30px}
h1{font-size:20px;margin:0 0 6px}p{margin:8px 0}.muted{color:#5b6877;font-size:13px}
label{display:block;margin:14px 0 4px;font-weight:600;font-size:13px}
input[type=password]{width:100%%;box-sizing:border-box;padding:9px 10px;border:1px solid #b9c4d0;border-radius:6px;font-size:15px}
button{width:100%%;margin-top:20px;padding:10px;border-radius:6px;font-size:15px;cursor:pointer;background:#1f5fa8;border:1px solid #1f5fa8;color:#fff;font-weight:600}
.err{background:#fdecec;border:1px solid #f2b8b8;color:#8a1f1f;padding:8px 10px;border-radius:6px;margin:12px 0}
</style></head><body><div class="box">
<h1>Set your QualityCore password</h1>
<p>User name: <b>%(username)s</b></p>
%(error)s
<form method="post" action="/api/mail/set-password" autocomplete="off">
<input type="hidden" name="t" value="%(token)s">
<input type="text" name="username" value="%(username)s" autocomplete="username" hidden>
<label for="p">New password</label><input id="p" type="password" name="password" autocomplete="new-password" required autofocus minlength="8">
<label for="c">Type it again</label><input id="c" type="password" name="confirm" autocomplete="new-password" required minlength="8">
<p class="muted">At least 8 characters, with letters and numbers.</p>
<button type="submit">Set password</button>
</form></div></body></html>'''


def handle(S, h, method):
    if _path(h) != '/api/mail/set-password':
        return False
    import qc_mcp
    ensure_tables(S)
    if method == 'GET':
        tok = (urllib.parse.parse_qs(urllib.parse.urlsplit(h.path).query).get('t') or [''])[0]
        u, why = _link_user(S, tok)
        if not u:
            _done_page(h, 410, 'This link does not work', html.escape(why))
        else:
            _form_page(h, 200, u, tok)
        return True
    if method == 'POST':
        f = qc_mcp._form(h)
        tok = f.get('t', '')
        u, why = _link_user(S, tok)
        if not u:
            _done_page(h, 410, 'This link does not work', html.escape(why))
            return True
        pw = f.get('password', '')
        err = 'The two passwords are not the same.' if pw != f.get('confirm', '') else S.pw_problem(pw)
        if err:
            _form_page(h, 400, u, tok, err)
            return True
        hp, salt = S.hash_pw(pw)
        c = S.db()
        with S.WRITE_LOCK:
            c.execute('UPDATE users SET pw_hash=?, pw_salt=?, must_change=0, failed=0, locked_until=NULL WHERE id=?',
                      (hp, salt, u['id']))
            c.execute('DELETE FROM sessions WHERE user_id=?', (u['id'],))
            c.execute('UPDATE mail_links SET used=? WHERE user_id=? AND used IS NULL', (time.time(), u['id']))
            S.write_audit(u['username'], 'set password from email link', 'users', u['id'], None, {}, '')
            c.commit()
        _done_page(h, 200, 'Your password is set',
                   'Taking you back to QualityCore to sign in as <b>%s</b>…' % html.escape(u['username']), redirect=True)
        return True
    return False


# QualityCore's home page. On www.tkotrss.com '/' is the website, so this always names the app's own page.
APP_HOME = '/index.html'


def _done_page(h, status, title, msg, redirect=False):
    """End of a password link: back to QualityCore's own home page (never the website or another app)."""
    import qc_mcp
    qc_mcp._page(h, status, '<!doctype html><meta charset="utf-8"><title>QualityCore</title>%s'
                 '<body style="font:15px system-ui,sans-serif;margin:40px;color:#333"><h3>%s</h3><p>%s</p>'
                 '<p><a href="%s" style="display:inline-block;padding:9px 16px;background:#2f6fb7;color:#fff;border-radius:6px;'
                 'text-decoration:none">Open QualityCore</a></p></body>'
                 % ('<meta http-equiv="refresh" content="3;url=%s">' % APP_HOME if redirect else '', html.escape(title), msg, APP_HOME))


def _form_page(h, status, u, tok, error=''):
    import qc_mcp
    qc_mcp._page(h, status, PAGE % {'username': html.escape(u['username']), 'token': html.escape(tok),
                                    'error': '<div class="err">%s</div>' % html.escape(error) if error else ''})


def _link_user(S, tok):
    bad = 'It may have been used already, replaced by a newer email, or be more than %d hours old. ' \
          'Ask your QualityCore administrator to send a new one.' % LINK_HOURS
    if not tok or len(tok) > 100:
        return None, bad
    c = S.db()
    r = c.execute('SELECT * FROM mail_links WHERE token_hash=?', (_hash(tok),)).fetchone()
    if not r or r['used'] or r['expires'] < time.time():
        return None, bad
    u = c.execute('SELECT * FROM users WHERE id=?', (r['user_id'],)).fetchone()
    if not u or not u['active']:
        return None, 'This account is not active. Ask your QualityCore administrator.'
    return dict(u), ''
