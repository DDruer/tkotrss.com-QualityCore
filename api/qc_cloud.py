"""QualityCore cloud edition: runs the real QualityCore server code (embedded in qualitycore-web/index.html)
as a Vercel Function, with one shared database for everybody.

- Database: Turso (hosted, SQLite-compatible) over its HTTP API, so every SQL statement of the engine works unchanged.
- Attachments and backups: stored in the same database (table cloud_files), so nothing is kept on the function's disk.
Standard-library Python only.
"""
import base64
import builtins
import hashlib
import io
import json
import os
import re
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request

from qc_company import rewrite as _company_sql, use as _use_company  # several companies, one database

# Toronto time for every date the engine writes; a POSIX rule, so it works without a time-zone database
os.environ['TZ'] = os.environ.get('QC_TZ') or 'EST5EDT,M3.2.0,M11.1.0'
try:
    time.tzset()
except AttributeError:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE_DIR = '/tmp/qc_engine'


# ------------------------------------------------------------------ Turso (Hrana over HTTP) ----------
def _env(*names):
    for n in names:
        v = os.environ.get(n)
        if v:
            return v
    return ''


def turso_url():
    u = _env('QC_DB_URL', 'TURSO_DATABASE_URL', 'TURSO_URL', 'LIBSQL_URL', 'DATABASE_URL')
    if u.startswith('libsql://'):
        u = 'https://' + u[len('libsql://'):]
    return u.rstrip('/')


def turso_token():
    return _env('QC_DB_TOKEN', 'TURSO_AUTH_TOKEN', 'TURSO_TOKEN', 'LIBSQL_AUTH_TOKEN')


def _arg(v):
    if v is None:
        return {'type': 'null'}
    if isinstance(v, bool):
        return {'type': 'integer', 'value': str(int(v))}
    if isinstance(v, int):
        return {'type': 'integer', 'value': str(v)}
    if isinstance(v, float):
        return {'type': 'float', 'value': v}
    if isinstance(v, (bytes, bytearray, memoryview)):
        return {'type': 'blob', 'base64': base64.b64encode(bytes(v)).decode('ascii').rstrip('=')}
    return {'type': 'text', 'value': str(v)}


def _val(c):
    t = c.get('type')
    if t == 'null':
        return None
    if t == 'integer':
        return int(c['value'])
    if t == 'float':
        return float(c['value'])
    if t == 'blob':
        s = c.get('base64') or ''
        return base64.b64decode(s + '=' * (-len(s) % 4))
    return c.get('value')


class Row:
    """Behaves like sqlite3.Row: row['name'] (case-insensitive), row[0], dict(row), row.keys()."""
    __slots__ = ('_cols', '_vals', '_idx')

    def __init__(self, cols, vals, idx):
        self._cols, self._vals, self._idx = cols, vals, idx

    def keys(self):
        return list(self._cols)

    def __getitem__(self, k):
        if isinstance(k, (int, slice)):
            return self._vals[k]
        try:
            return self._vals[self._idx[k.lower()]]
        except KeyError:
            raise IndexError('No item with that key')

    def __iter__(self):
        return iter(self._vals)

    def __len__(self):
        return len(self._vals)

    def __eq__(self, o):
        return isinstance(o, Row) and self._cols == o._cols and self._vals == o._vals

    def __repr__(self):
        return '<Row %r>' % (dict(zip(self._cols, self._vals)),)


class Cursor:
    def __init__(self, result=None):
        self.rows, self.description, self.lastrowid, self.rowcount = [], None, None, -1
        if result:
            cols = [c.get('name') or '' for c in result.get('cols', [])]
            idx = {}
            for i, c in enumerate(cols):
                idx.setdefault(c.lower(), i)
            self.rows = [Row(cols, [_val(x) for x in r], idx) for r in result.get('rows', [])]
            self.description = tuple((c, None, None, None, None, None, None) for c in cols) if cols else None
            lr = result.get('last_insert_rowid')
            self.lastrowid = int(lr) if lr not in (None, '') else None
            self.rowcount = result.get('affected_row_count', -1)
        self._i = 0

    def fetchone(self):
        if self._i < len(self.rows):
            self._i += 1
            return self.rows[self._i - 1]
        return None

    def fetchall(self):
        out = self.rows[self._i:]
        self._i = len(self.rows)
        return out

    def fetchmany(self, n=1):
        out = self.rows[self._i:self._i + n]
        self._i += len(out)
        return out

    def __iter__(self):
        while True:
            r = self.fetchone()
            if r is None:
                return
            yield r

    def close(self):
        pass


def _raise_for(err):
    msg = (err or {}).get('message') or str(err)
    code = (err or {}).get('code') or ''
    if 'CONSTRAINT' in code.upper() or 'constraint' in msg.lower() or 'UNIQUE' in msg:
        raise sqlite3.IntegrityError(msg)
    raise sqlite3.OperationalError(msg)


class Connection:
    """Small sqlite3-compatible connection to Turso. Every statement commits on its own (autocommit)."""
    row_factory = None

    def __init__(self, url=None, token=None):
        self.url = url or turso_url()
        self.token = token if token is not None else turso_token()
        if not self.url:
            raise sqlite3.OperationalError('The QualityCore database is not connected yet (TURSO_DATABASE_URL is not set).')

    def _pipeline(self, requests):
        body = json.dumps({'baton': None, 'requests': requests + [{'type': 'close'}]}).encode('utf-8')
        req = urllib.request.Request(self.url + '/v2/pipeline', data=body, method='POST',
                                     headers={'Content-Type': 'application/json',
                                              **({'Authorization': 'Bearer ' + self.token} if self.token else {})})
        last = None
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    data = json.loads(r.read().decode('utf-8'))
                break
            except urllib.error.HTTPError as e:
                detail = e.read().decode('utf-8', 'replace')[:300]
                if e.code in (502, 503, 504) and attempt < 2:
                    last = e
                    time.sleep(0.3 * (attempt + 1))
                    continue
                raise sqlite3.OperationalError('Database error %s: %s' % (e.code, detail))
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                last = e
                if attempt < 2:
                    time.sleep(0.3 * (attempt + 1))
                    continue
                raise sqlite3.OperationalError('Cannot reach the database: %s' % e)
        else:  # pragma: no cover
            raise sqlite3.OperationalError('Cannot reach the database: %s' % last)
        out = []
        for res in data.get('results', [])[:len(requests)]:
            if res.get('type') == 'error':
                _raise_for(res.get('error'))
            out.append(((res.get('response') or {}).get('result')))
        return out

    def execute(self, sql, params=()):
        sql = _company_sql(sql)
        s = sql.strip()
        if re.match(r'(?is)^pragma\s+(journal_mode|busy_timeout|synchronous|foreign_keys)\b', s):
            return Cursor()
        if re.match(r'(?is)^(begin|commit|rollback|end)\b', s):
            return Cursor()
        if isinstance(params, dict):
            stmt = {'sql': sql, 'named_args': [{'name': (k if k[:1] in ':@$' else ':' + k), 'value': _arg(v)} for k, v in params.items()]}
        else:
            stmt = {'sql': sql, 'args': [_arg(v) for v in (params or ())]}
        return Cursor(self._pipeline([{'type': 'execute', 'stmt': stmt}])[0])

    def executemany(self, sql, seq):
        sql = _company_sql(sql)
        reqs = [{'type': 'execute', 'stmt': {'sql': sql, 'args': [_arg(v) for v in p]}} for p in seq]
        n = 0
        for i in range(0, len(reqs), 200):
            for r in self._pipeline(reqs[i:i + 200]):
                n += (r or {}).get('affected_row_count', 0)
        c = Cursor()
        c.rowcount = n
        return c

    def executescript(self, script):
        script = _company_sql(script)
        self._pipeline([{'type': 'sequence', 'sql': script}])
        return Cursor()

    def batch(self, statements):
        """Run several (sql, params) in one round trip."""
        reqs = [{'type': 'execute', 'stmt': {'sql': _company_sql(s), 'args': [_arg(v) for v in (p or ())]}} for s, p in statements]
        return [Cursor(r) for r in self._pipeline(reqs)] if reqs else []

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass

    def cursor(self):
        return _CursorProxy(self)


class _CursorProxy:
    def __init__(self, conn):
        self.conn, self.c = conn, Cursor()

    def execute(self, sql, params=()):
        self.c = self.conn.execute(sql, params)
        return self

    def __getattr__(self, k):
        return getattr(self.c, k)


# ------------------------------------------------------------------ attachments and backups in the DB -----
FILES_DDL = 'CREATE TABLE IF NOT EXISTS cloud_files(name TEXT PRIMARY KEY, data BLOB, size INTEGER, updated TEXT)'


class _DbFile(io.BytesIO):
    def __init__(self, conn_fn, name, mode):
        self._conn_fn, self._name, self._mode = conn_fn, name, mode
        data = b''
        if 'r' in mode:
            r = conn_fn().execute('SELECT data FROM cloud_files WHERE name=?', (name,)).fetchone()
            if r is None:
                raise FileNotFoundError(name)
            data = r[0] or b''
        super().__init__(data)

    def close(self):
        if not self.closed and ('w' in self._mode or 'a' in self._mode):
            v = self.getvalue()
            self._conn_fn().execute('INSERT OR REPLACE INTO cloud_files(name, data, size, updated) VALUES(?,?,?,datetime(\'now\'))',
                                    (self._name, v, len(v)))
        super().close()


class CloudStorage:
    """Routes the engine's file access under DATA/files and DATA/backups into the database."""

    def __init__(self, data_dir, conn_fn):
        self.data = os.path.abspath(data_dir)
        self.conn_fn = conn_fn

    def key(self, path):
        try:
            p = os.path.abspath(os.fspath(path))
        except TypeError:
            return None
        for sub in ('files', 'backups'):
            root = os.path.join(self.data, sub)
            if p == root:
                return sub + '/'
            if p.startswith(root + os.sep):
                return sub + '/' + os.path.relpath(p, root).replace(os.sep, '/')
        return None

    def open(self, path, mode='r', *a, **kw):
        k = self.key(path)
        if k is None or k.endswith('/'):
            return builtins.open(path, mode, *a, **kw)
        f = _DbFile(self.conn_fn, k, mode)
        if 'b' not in mode:
            return io.TextIOWrapper(f, encoding=kw.get('encoding') or 'utf-8')
        return f

    def exists(self, path):
        k = self.key(path)
        if k is None:
            return os.path.exists(path)
        if k.endswith('/'):
            return True
        return self.conn_fn().execute('SELECT 1 FROM cloud_files WHERE name=?', (k,)).fetchone() is not None

    def isdir(self, path):
        k = self.key(path)
        return k.endswith('/') if k is not None else os.path.isdir(path)

    def getsize(self, path):
        k = self.key(path)
        if k is None:
            return os.path.getsize(path)
        r = self.conn_fn().execute('SELECT size FROM cloud_files WHERE name=?', (k,)).fetchone()
        if r is None:
            raise FileNotFoundError(path)
        return r[0] or 0

    def listdir(self, path):
        k = self.key(path)
        if k is None:
            return os.listdir(path)
        prefix = k if k.endswith('/') else k + '/'
        rows = self.conn_fn().execute('SELECT name FROM cloud_files WHERE name LIKE ?', (prefix + '%',)).fetchall()
        return sorted({r[0][len(prefix):].split('/')[0] for r in rows})

    def remove(self, path):
        k = self.key(path)
        if k is None:
            return os.remove(path)
        self.conn_fn().execute('DELETE FROM cloud_files WHERE name=?', (k,))

    def makedirs(self, path, *a, **kw):
        if self.key(path) is None:
            return os.makedirs(path, *a, **kw)


def os_proxy(store):
    """An object that looks like the os module to the engine, with file calls under DATA routed to `store`."""
    import types
    p = types.ModuleType('os.path')
    p.__dict__.update({k: getattr(os.path, k) for k in dir(os.path) if not k.startswith('__')})
    p.exists, p.isfile, p.isdir, p.getsize = store.exists, (lambda x: store.exists(x) and not store.isdir(x)), store.isdir, store.getsize
    o = types.ModuleType('os')
    o.__dict__.update({k: getattr(os, k) for k in dir(os) if not k.startswith('__')})
    o.path, o.remove, o.unlink, o.listdir, o.makedirs = p, store.remove, store.remove, store.listdir, store.makedirs
    return o


# ------------------------------------------------------------------ engine set-up ---------------------
def engine_source_path():
    for c in (os.path.join(HERE, '..', 'qualitycore-web', 'index.html'),
              os.path.join(os.getcwd(), 'qualitycore-web', 'index.html'),
              '/var/task/qualitycore-web/index.html'):
        if os.path.isfile(c):
            return os.path.abspath(c)
    raise RuntimeError('qualitycore-web/index.html was not deployed with the function.')


def load_engine(html_path=None):
    html = builtins.open(html_path or engine_source_path(), encoding='utf-8').read()
    m = re.search(r'<script type="application/json" id="qc-python">(.*?)</script>', html, re.S)
    if not m:
        raise RuntimeError('The QualityCore engine was not found in index.html.')
    src = json.loads(m.group(1))
    os.makedirs(ENGINE_DIR, exist_ok=True)
    for name, code in src.items():
        with builtins.open(os.path.join(ENGINE_DIR, name), 'w', encoding='utf-8') as fh:
            fh.write(code)
    if ENGINE_DIR not in sys.path:
        sys.path.insert(0, ENGINE_DIR)
    import qc_server as S
    return S, hashlib.sha256(m.group(1).encode('utf-8')).hexdigest()[:16]


_state = {}
_init_lock = threading.Lock()


def setup(html_path=None, conn_factory=None):
    """Load the engine once per instance and point it at the shared database."""
    with _init_lock:
        if 'S' in _state:
            return _state['S']
        S, sig = load_engine(html_path)
        local = threading.local()
        factory = conn_factory or Connection

        def db():
            c = getattr(local, 'conn', None)
            if c is None:
                c = factory()
                local.conn = c
            return c

        S.db = db
        S.DATA = '/tmp/qc_data'
        S.DB_PATH = 'turso'
        S.PBKDF2_ITER = 120000  # same as the browser edition, so existing passwords keep working
        store = CloudStorage(S.DATA, db)
        S.open = store.open          # module globals win over builtins for the engine's open()
        S.os = os_proxy(store)
        S.backup_now = lambda tag='auto': cloud_backup(S, store, tag)
        S.QC_ENGINE_SIG = sig
        c = db()
        c.execute(FILES_DDL)
        have = c.execute("SELECT value FROM settings WHERE key='cloud_engine'").fetchone() if _has_table(c, 'settings') else None
        if not have or json.loads(have[0]) != sig:
            S.init_db()
            c.execute('INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)', ('cloud_engine', json.dumps(sig)))
        _state['S'] = S
        return S


def _has_table(c, name):
    return c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def tables(c):
    return [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
                                    "AND name<>'cloud_files' ORDER BY name").fetchall()]


def snapshot_db(conn):
    """Copy every table of the shared database into a normal SQLite file (bytes) - a backup you can open anywhere."""
    tmp = '/tmp/qc_snapshot.db'
    if os.path.exists(tmp):
        os.remove(tmp)
    dst = sqlite3.connect(tmp)
    for (name, sql) in [(r[0], r[1]) for r in conn.execute("SELECT name, sql FROM sqlite_master WHERE type='table' "
                                                              "AND name NOT LIKE 'sqlite_%' AND name<>'cloud_files'").fetchall()]:
        dst.execute(sql)
        cur = conn.execute('SELECT * FROM "%s"' % name)
        if cur.rows:
            cols = cur.rows[0].keys()
            dst.executemany('INSERT INTO "%s"(%s) VALUES(%s)' % (name, ','.join('"%s"' % c for c in cols), ','.join('?' * len(cols))),
                            [list(r) for r in cur.rows])
    for (sql,) in [(r[0],) for r in conn.execute("SELECT sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL").fetchall()]:
        try:
            dst.execute(sql)
        except sqlite3.Error:
            pass
    dst.commit()
    dst.close()
    with builtins.open(tmp, 'rb') as fh:
        return fh.read()


def cloud_backup(S, store, tag='auto'):
    with _use_company(None):   # a backup holds the whole database: every company
        return _cloud_backup(S, store, tag)


def _cloud_backup(S, store, tag='auto'):
    import datetime as dt
    name = 'qualitycore_%s_%s.db' % (dt.datetime.now().strftime('%Y%m%d_%H%M%S'), tag)
    data = snapshot_db(S.db())
    with store.open(os.path.join(S.DATA, 'backups', name), 'wb') as fh:
        fh.write(data)
    keep = int(S.get_setting('backup_keep', 30) or 30)
    names = sorted(f for f in store.listdir(os.path.join(S.DATA, 'backups')) if f.endswith('.db'))
    for f in names[:-keep]:
        store.remove(os.path.join(S.DATA, 'backups', f))
    return name


# ------------------------------------------------------------------ one-time data move from a browser copy ---
def import_step(S, payload):
    """Move a browser copy's data file (.zip saved by QualityCore) into the shared database.
    The page uploads the file in pieces ('chunk'), then 'finish' unpacks it. Guarded by QC_IMPORT_TOKEN in index.py."""
    import zipfile
    c = S.db()
    step = payload.get('step')
    if step == 'chunk':
        i = int(payload['i'])
        if i == 0:
            c.execute("DELETE FROM cloud_files WHERE name LIKE 'import/%'")
        data = base64.b64decode(payload['b64'])
        c.execute('INSERT OR REPLACE INTO cloud_files(name, data, size, updated) VALUES(?,?,?,datetime(\'now\'))',
                  ('import/%06d' % i, data, len(data)))
        return {'ok': True, 'i': i}
    if step != 'finish':
        raise ValueError('unknown step')
    parts = c.execute("SELECT data FROM cloud_files WHERE name LIKE 'import/%' ORDER BY name").fetchall()
    blob = b''.join(r[0] for r in parts)
    if int(payload.get('size', len(blob))) != len(blob):
        raise ValueError('The data file arrived incomplete (%d of %s bytes). Try again.' % (len(blob), payload.get('size')))
    z = None
    if blob[:4] == b'PK\x03\x04':
        z = zipfile.ZipFile(io.BytesIO(blob))
        dbname = next((n for n in z.namelist() if n.endswith('.db')), None)
        if not dbname:
            raise ValueError('The data file holds no QualityCore database.')
        blob = z.read(dbname)
    if not blob.startswith(b'SQLite format 3'):
        raise ValueError('This is not a QualityCore database.')
    tmp = '/tmp/qc_import.db'
    with builtins.open(tmp, 'wb') as fh:
        fh.write(blob)
    src = sqlite3.connect(tmp)
    counts = {}
    for name, sql in src.execute("SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
        stmts = []
        if _has_table(c, name):
            have = {r['name'] for r in c.execute('PRAGMA table_info("%s")' % name).fetchall()}
        else:
            c.execute(sql)
            have = None
        cur = src.execute('SELECT * FROM "%s"' % name)
        cols = [d[0] for d in cur.description]
        if have is not None:
            for col in cols:
                if col not in have:
                    stmts.append(('ALTER TABLE "%s" ADD COLUMN "%s"' % (name, col), ()))
        stmts.append(('DELETE FROM "%s"' % name, ()))
        ins = 'INSERT INTO "%s"(%s) VALUES(%s)' % (name, ','.join('"%s"' % x for x in cols), ','.join('?' * len(cols)))
        rows = cur.fetchall()
        stmts += [(ins, list(r)) for r in rows]
        for k in range(0, len(stmts), 150):
            c.batch(stmts[k:k + 150])
        counts[name] = len(rows)
    src.close()
    nfiles = 0
    paths = payload.get('paths') or {}
    stmts = [('UPDATE files SET path=? WHERE id=?', ('blob:' + str(v), int(k))) for k, v in paths.items()
             if re.match(r'^files/[0-9a-f]{24}/[A-Za-z0-9._ -]{1,120}$', str(v))]
    for k in range(0, len(stmts), 150):
        c.batch(stmts[k:k + 150])
    nfiles += len(stmts)
    for n in (z.namelist() if z else []):
        if n.startswith('files/') and not n.endswith('/') and '..' not in n and len(paths) == 0:
            d = z.read(n)
            c.execute('INSERT OR REPLACE INTO cloud_files(name, data, size, updated) VALUES(?,?,?,datetime(\'now\'))', (n, d, len(d)))
            nfiles += 1
    c.execute("DELETE FROM cloud_files WHERE name LIKE 'import/%'")
    c.execute('DELETE FROM sessions')
    S.init_db()
    missing = c.execute("SELECT COUNT(*) FROM files WHERE path NOT LIKE 'blob:%'").fetchone()[0]
    return {'ok': True, 'users': counts.get('users', 0), 'tables': len(counts), 'files': nfiles, 'files_not_moved': missing}
