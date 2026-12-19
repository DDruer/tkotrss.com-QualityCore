"""Claude without an API key: QualityCore hands the work to Claude in the person's own Claude account.

A QualityCore page that wants Claude's help (the AI assistant, a prompt dialog, Shop CAD) saves a "Claude job" here and
opens Claude (claude.ai) with a short message naming the job. Claude, signed in to QualityCore through the connector
(api/qc_mcp.py), reads the job with get_claude_job, does the work with the connector's tools, and hands its answer back
with finish_claude_job. The QualityCore page checks the job every few seconds and shows the answer.

No API key is used anywhere: the work runs on the person's Claude plan, as them, and every change is in the audit trail.

Web addresses (the signed-in QualityCore page, cookie + CSRF like the rest of /api):
  POST /api/claude/jobs                       {kind, task, context}        -> {id, prompt, claude_url}
  POST /api/claude/jobs/<id>/images           {index, mime, data, note}    (base64 pictures the job needs, e.g. print tiles)
  GET  /api/claude/jobs/<id>                                               -> {id, status, answer, result, ...}
  POST /api/claude/jobs/<id>/cancel
"""
import base64
import json
import re
import time
import urllib.parse

DDL = '''
CREATE TABLE IF NOT EXISTS claude_jobs(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, title TEXT, status TEXT,
    created_by TEXT, created REAL, updated REAL, request TEXT, answer TEXT, result TEXT, images INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS claude_job_images(job_id INTEGER, idx INTEGER, mime TEXT, data TEXT, note TEXT,
    PRIMARY KEY(job_id, idx));
'''

KEEP_DAYS = 7                 # finished or abandoned jobs are removed after a week
MAX_IMAGES = 16
MAX_IMAGE_B64 = 140000        # Claude takes a connector result up to ~150,000 characters
MAX_TASK = 20000
MAX_CONTEXT = 60000
MAX_ANSWER = 60000
MAX_RESULT = 400000
CLAUDE_NEW = 'https://claude.ai/new?q='

# What each kind of job asks Claude to do. This text is QualityCore's own; the person's request and the page's context
# are given to Claude separately, as data.
KINDS = {
    'assistant': {
        'title': 'QualityCore assistant',
        'instructions': (
            'Do what the person asked (the "task") in QualityCore, using the QualityCore connector tools: look things up '
            'instead of guessing ids or field names (describe_module before writing), then create or update the records '
            'the task asks for. Never delete anything. Never invent measurement results, approvals or signatures: leave '
            'those blank and say they need a person. Ratings you suggest (severity, occurrence, detection) are drafts for '
            'the team to review: say so. When you are done, call finish_claude_job with a short plain summary of what you '
            'did, naming the record numbers, and give the person the same summary here.')},
    'prompt': {
        'title': 'Engineering prompt',
        'instructions': (
            'The task is an engineering prompt built by QualityCore from a record. Answer it as an expert automotive '
            'quality, manufacturing and EHS engineer: practical and concise. Your answer is a draft for the team to review. '
            'You may look up related QualityCore records with the connector, but do not change any record unless the task '
            'asks you to. Call finish_claude_job with your full answer as answer (plain text), so it shows in QualityCore, '
            'and show it here too.')},
    'shopcad_draw': {
        'title': 'Shop CAD drawing',
        'instructions': (
            'You are a CAD drafter changing one Shop CAD drawing (context.drawing_id) for an automotive / transit '
            'sheet-metal and fabrication shop. The drawing is open on the person\'s screen in QualityCore Shop CAD and '
            'shows your changes within a few seconds; the person can undo them there. Call get_drawing first, then make '
            'the smallest change that does what the task asks with edit_drawing, keeping existing ids and deleting only '
            'what you were asked to delete. Units are millimetres, X right, Y up.\n'
            'Entity schema (JSON): common {id, t, l:layer, col?:ACI colour override}. '
            'line {a:[x,y], b:[x,y]} - circle {p:[x,y], r} - arc {p, r, s:startDeg, e:endDeg, counter-clockwise} - '
            'poly {pts:[[x,y]...], closed:bool} - text {p, h:height, s:string, ha:0 left|1 center|2 right, '
            'va:0 baseline|1 bottom|2 middle|3 top, rot:deg} - dim (linear) {a:[x,y], b:[x,y], base:[x,y] point on the '
            'dimension line, dir:"h"|"v"|"al", txt:"" for measured or text with <> for the measured value, h:2.5} - '
            'bal (inspection balloon) {p:[x,y] balloon centre, to:[x,y] arrow tip on the callout, s:"12" label, r:3.2, '
            'col:"#2fbf4f" balloon colour, lc:"#2fbf4f" arrow colour, arrow:true, call:"callout text it points to"} - '
            'fill (shaded area, e.g. check-template bands) {rings:[[[x,y]...],...] filled even-odd, col:"#3cb44b", op:0.55}.\n'
            'Shop conventions: balloon numbers are the customer\'s ballooned-print numbers and must be kept so internal '
            'callouts trace back; laser cut geometry goes on CUT_OUTER (outer profile) and CUT_INNER (holes/slots) at true '
            '1:1 size; operation drawings may show the part at 2:1 in a sheet frame (read the title block / notes for the '
            'view scale before measuring). Departments are exactly: Blank & Hole Cut, Press, CNC / Fabrication / Drill '
            'Press / Assembly / Welding, Coatings.\n'
            'If the request is ambiguous or needs a value that is not on the drawing, ask the person here instead of '
            'guessing. When done, call finish_claude_job with one or two plain sentences saying what you changed.')},
    'shopcad_read_print': {
        'title': 'Read a print for balloons',
        'instructions': (
            'Shop CAD needs the inspectable callouts of a customer engineering drawing for a PPAP / first-article '
            'ballooned layout. The print is split into overlapping sections; each is a picture attached to this job. '
            'For every index from 0 to image_count - 1: call get_claude_job_image, read that section exactly as its note '
            'says, and collect its answer. Do not show the person the long lists. Then call finish_claude_job once with '
            'result = {"sections": [{"index": 0, "items": [...], "general": null}, ...]} (one entry per section, items '
            'and general exactly in the form each note asks for) and answer = one sentence saying how many callouts you '
            'found. Shop CAD then shows them to the person to review before any balloon is placed.')},
}


class JobError(Exception):
    def __init__(self, status, msg):
        Exception.__init__(self, msg)
        self.status, self.msg = status, msg


_ready = {}


def ensure_tables(S):
    if not _ready.get('tables'):
        S.db().executescript(DDL)
        _ready['tables'] = True


def _now():
    return time.time()


def _iso(t):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t or 0))


def _clip(v, n):
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    return s if len(s) <= n else s[:n]


def _prune(S):
    c = S.db()
    old = _now() - KEEP_DAYS * 86400
    ids = [r['id'] for r in c.execute('SELECT id FROM claude_jobs WHERE updated<?', (old,)).fetchall()]
    for i in ids:
        c.execute('DELETE FROM claude_job_images WHERE job_id=?', (i,))
        c.execute('DELETE FROM claude_jobs WHERE id=?', (i,))


def claude_prompt(job_id, kind, task):
    """The short message QualityCore puts in Claude's message box. The full task stays in QualityCore."""
    t = re.sub(r'\s+', ' ', str(task or '')).strip()
    if len(t) > 600:
        t = t[:600].rstrip() + '…'
    lead = 'Please do QualityCore Claude job #%d for me (%s)' % (job_id, KINDS[kind]['title'])
    return (lead + ': use the QualityCore connector, call get_claude_job with job_id %d and follow its instructions.'
            % job_id) + ('\n\nWhat I asked: ' + t if t else '')


# ------------------------------------------------------------------ jobs (shared by the page and the connector)
def create(S, uname, kind, task, context):
    if kind not in KINDS:
        raise JobError(400, 'Unknown kind of Claude job.')
    task = str(task or '').strip()
    if not task:
        raise JobError(400, 'Say what Claude should do.')
    if not isinstance(context, dict):
        context = {}
    req = {'task': _clip(task, MAX_TASK), 'context': context}
    if len(json.dumps(context)) > MAX_CONTEXT:
        raise JobError(413, 'Too much context for one Claude job.')
    c = S.db()
    _prune(S)
    t = _now()
    cur = c.execute('INSERT INTO claude_jobs(kind, title, status, created_by, created, updated, request, answer, result, images) '
                    'VALUES(?,?,?,?,?,?,?,?,?,0)', (kind, KINDS[kind]['title'], 'waiting', uname, t, t, json.dumps(req), '', ''))
    jid = cur.lastrowid
    try:
        c.commit()
    except Exception:
        pass
    p = claude_prompt(jid, kind, task)
    return {'id': jid, 'prompt': p, 'claude_url': CLAUDE_NEW + urllib.parse.quote(p)}


def _job(S, uname, jid):
    r = S.db().execute('SELECT * FROM claude_jobs WHERE id=?', (int(jid),)).fetchone()
    if not r or r['created_by'] != uname:
        # only the person who asked (signed in to the connector as themselves) can see or finish a job
        raise JobError(404, 'Claude job %s not found for you. It may be someone else\'s, or older than %d days.' % (jid, KEEP_DAYS))
    return r


def add_image(S, uname, jid, idx, mime, data, note):
    r = _job(S, uname, jid)
    if r['status'] != 'waiting':
        raise JobError(409, 'This Claude job is already %s.' % r['status'])
    idx = int(idx)
    if not 0 <= idx < MAX_IMAGES:
        raise JobError(400, 'Picture number out of range.')
    if mime not in ('image/png', 'image/jpeg', 'image/webp'):
        raise JobError(400, 'Pictures must be PNG, JPEG or WebP.')
    data = str(data or '')
    if len(data) > MAX_IMAGE_B64:
        raise JobError(413, 'Picture too large for Claude (keep it under about 100 KB).')
    try:
        base64.b64decode(data, validate=True)
    except Exception:
        raise JobError(400, 'Picture data is not base64.')
    c = S.db()
    c.execute('DELETE FROM claude_job_images WHERE job_id=? AND idx=?', (r['id'], idx))
    c.execute('INSERT INTO claude_job_images(job_id, idx, mime, data, note) VALUES(?,?,?,?,?)',
              (r['id'], idx, mime, data, _clip(str(note or ''), 8000)))
    n = c.execute('SELECT COUNT(*) FROM claude_job_images WHERE job_id=?', (r['id'],)).fetchone()[0]
    c.execute('UPDATE claude_jobs SET images=?, updated=? WHERE id=?', (n, _now(), r['id']))
    try:
        c.commit()
    except Exception:
        pass
    return {'ok': True, 'images': n}


def status(S, uname, jid):
    r = _job(S, uname, jid)
    out = {'id': r['id'], 'kind': r['kind'], 'status': r['status'], 'answer': r['answer'] or '', 'updated': _iso(r['updated'])}
    try:
        out['result'] = json.loads(r['result']) if r['result'] else None
    except ValueError:
        out['result'] = None
    return out


def cancel(S, uname, jid):
    r = _job(S, uname, jid)
    if r['status'] == 'waiting':
        S.db().execute("UPDATE claude_jobs SET status='cancelled', updated=? WHERE id=?", (_now(), r['id']))
        try:
            S.db().commit()
        except Exception:
            pass
    return {'ok': True}


# ------------------------------------------------------------------ connector side (Claude) ---------------
def for_claude(S, uname, jid):
    r = _job(S, uname, jid)
    req = json.loads(r['request'] or '{}')
    out = {'job_id': r['id'], 'kind': r['kind'], 'title': r['title'], 'status': r['status'],
           'asked_at': _iso(r['created']), 'instructions': KINDS.get(r['kind'], {}).get('instructions', ''),
           'task': req.get('task', ''), 'context': req.get('context') or {}, 'image_count': r['images'] or 0}
    if r['status'] != 'waiting':
        out['note'] = 'This job is %s. Tell the person, and do not redo it unless they ask.' % r['status']
    return out


def list_waiting(S, uname):
    rows = S.db().execute("SELECT id, kind, title, created, request FROM claude_jobs WHERE created_by=? AND status='waiting' "
                          'ORDER BY id DESC LIMIT 20', (uname,)).fetchall()
    out = []
    for r in rows:
        try:
            task = json.loads(r['request'] or '{}').get('task', '')
        except ValueError:
            task = ''
        out.append({'job_id': r['id'], 'kind': r['kind'], 'title': r['title'], 'asked_at': _iso(r['created']),
                    'task': _clip(task, 300)})
    return {'jobs': out}


def image(S, uname, jid, idx):
    r = _job(S, uname, jid)
    x = S.db().execute('SELECT mime, data, note FROM claude_job_images WHERE job_id=? AND idx=?', (r['id'], int(idx))).fetchone()
    if not x:
        raise JobError(404, 'Picture %s of job %s not found (the job has %d).' % (idx, r['id'], r['images'] or 0))
    return x['mime'], x['data'], x['note'] or ''


def finish(S, uname, jid, answer, result):
    r = _job(S, uname, jid)
    if r['status'] != 'waiting':
        raise JobError(409, 'This Claude job is already %s.' % r['status'])
    res = '' if result is None else json.dumps(result, ensure_ascii=False)
    if len(res) > MAX_RESULT:
        raise JobError(413, 'The result is too large.')
    c = S.db()
    c.execute("UPDATE claude_jobs SET status='done', answer=?, result=?, updated=? WHERE id=?",
              (_clip(str(answer or ''), MAX_ANSWER), res, _now(), r['id']))
    c.execute('DELETE FROM claude_job_images WHERE job_id=?', (r['id'],))
    try:
        c.commit()
    except Exception:
        pass
    return {'job_id': r['id'], 'status': 'done', 'shown_in_qualitycore': True}


# ------------------------------------------------------------------ the page's web addresses --------------
def handle(S, h, method):
    """Called from api/index.py. Returns True when the request was for /api/claude/..."""
    p = urllib.parse.urlsplit(h.path).path.rstrip('/')
    if not p.startswith('/api/claude/jobs'):
        return False
    ensure_tables(S)
    b = h.body() if method == 'POST' else {}   # read first, so a refused request leaves the connection clean
    if not isinstance(b, dict):
        raise S.ApiError(400, 'Bad request body.')
    h.origin_ok()
    sess = h.session()
    if method != 'GET':
        h.csrf_ok(sess)
    if sess['user']['must_change']:
        raise S.ApiError(403, 'You must change your password first.')
    uname = sess['user']['username']
    rest = [x for x in p[len('/api/claude/jobs'):].split('/') if x]
    try:
        if not rest and method == 'POST':
            kind = str(b.get('kind') or '')
            if kind.startswith('shopcad'):
                h.need(sess, 'parts', 2 if kind == 'shopcad_draw' else 1)
            out = create(S, uname, kind, b.get('task'), b.get('context'))
            S.write_audit(uname, 'claude job', 'claude', out['id'], None, {'kind': kind}, h.ip())
            try:
                S.db().commit()
            except Exception:
                pass
            return h.send(200, out) or True
        if rest and re.match(r'^\d{1,9}$', rest[0]):
            jid = int(rest[0])
            if len(rest) == 1 and method == 'GET':
                return h.send(200, status(S, uname, jid)) or True
            if rest[1:] == ['images'] and method == 'POST':
                return h.send(200, add_image(S, uname, jid, b.get('index', 0), b.get('mime'), b.get('data'), b.get('note'))) or True
            if rest[1:] == ['cancel'] and method == 'POST':
                return h.send(200, cancel(S, uname, jid)) or True
        raise JobError(404, 'Not found')
    except JobError as e:
        raise S.ApiError(e.status, e.msg)
