// QualityCore cloud edition - attachments in Vercel Blob (private store).
// The browser never gets a storage key: this function checks the QualityCore sign-in and the user's
// permission for the record's module, then hands out a short-lived signed link to upload or open ONE file.
//   POST /api/blob?op=put   {module, record_id, filename, size}  -> {url, pathname}
//   GET  /api/blob?op=get&id=<file id>                          -> redirect to the file (5 minutes)
//   GET  /api/blob?op=raw&id=<file id>                          -> the file itself, same origin (Shop CAD)
import { issueSignedToken, presignUrl, get as blobGet } from '@vercel/blob';
import { timingSafeEqual, randomBytes, createHmac } from 'node:crypto';

const MAX_BYTES = 30 * 1024 * 1024;

function dbUrl() {
  let u = process.env.QC_DB_URL || process.env.TURSO_DATABASE_URL || process.env.TURSO_URL || process.env.LIBSQL_URL || '';
  if (u.startsWith('libsql://')) u = 'https://' + u.slice(9);
  return u.replace(/\/+$/, '');
}
const dbToken = () => process.env.QC_DB_TOKEN || process.env.TURSO_AUTH_TOKEN || process.env.TURSO_TOKEN || process.env.LIBSQL_AUTH_TOKEN || '';

const arg = v => v === null || v === undefined ? { type: 'null' }
  : Number.isInteger(v) ? { type: 'integer', value: String(v) }
  : typeof v === 'number' ? { type: 'float', value: v } : { type: 'text', value: String(v) };
const val = c => c.type === 'null' ? null : c.type === 'integer' ? Number(c.value) : c.type === 'float' ? Number(c.value) : c.value;

async function query(sql, args = []) {
  const r = await fetch(dbUrl() + '/v2/pipeline', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...(dbToken() ? { Authorization: 'Bearer ' + dbToken() } : {}) },
    body: JSON.stringify({ requests: [{ type: 'execute', stmt: { sql, args: args.map(arg) } }, { type: 'close' }] })
  });
  if (!r.ok) throw new Error('Database error ' + r.status);
  const j = await r.json();
  const res = j.results[0];
  if (res.type === 'error') throw new Error(res.error && res.error.message);
  const out = res.response.result, cols = out.cols.map(c => c.name);
  return out.rows.map(row => Object.fromEntries(row.map((c, i) => [cols[i], val(c)])));
}

const MOVE_ORIGIN = 'https://ddruer.github.io'; // the browser edition, for the one-time data move only
const json = (status, obj, cors) => new Response(JSON.stringify(obj), { status, headers: { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store',
  ...(cors ? { 'Access-Control-Allow-Origin': MOVE_ORIGIN, Vary: 'Origin' } : {}) } });

export async function OPTIONS(req) {
  if (req.headers.get('origin') !== MOVE_ORIGIN) return new Response(null, { status: 405 });
  return new Response(null, { status: 204, headers: { 'Access-Control-Allow-Origin': MOVE_ORIGIN, 'Access-Control-Allow-Methods': 'POST',
    'Access-Control-Allow-Headers': 'Content-Type, X-Import-Token', 'Access-Control-Max-Age': '600', Vary: 'Origin' } });
}
const same = (a, b) => { const x = Buffer.from(String(a || '')), y = Buffer.from(String(b || '')); return x.length === y.length && x.length > 0 && timingSafeEqual(x, y); };

function cookie(req, name) {
  const m = (req.headers.get('cookie') || '').match(new RegExp('(?:^|;\\s*)' + name + '=([^;]*)'));
  return m ? decodeURIComponent(m[1]) : null;
}

// the same checks as the QualityCore server: live session, active user, role permission on the module
async function signedInUser(req) {
  const tok = cookie(req, 'qc_session');
  if (!tok) return null;
  const rows = await query('SELECT s.csrf, s.last_seen, u.id, u.username, u.must_change, r.perms, r.is_admin FROM sessions s ' +
    'JOIN users u ON u.id=s.user_id AND u.active=1 LEFT JOIN roles r ON r.id=u.role_id WHERE s.token=?', [tok]);
  const s = rows[0];
  if (!s) return null;
  const hrs = await query("SELECT value FROM settings WHERE key='session_hours'");
  const hours = Number(hrs[0] ? JSON.parse(hrs[0].value) : 12) || 12;
  if (Date.now() / 1000 - Number(s.last_seen) > hours * 3600) return null;
  let perms = {};
  try { perms = JSON.parse(s.perms || '{}'); } catch (e) { }
  return { ...s, perms, admin: !!s.is_admin };
}
const level = (u, mod) => u.admin ? 3 : Number(u.perms[mod] || 0);

// the table prefix of the company this person is working in ('' = the first company; see api/qc_company.py)
async function companyPrefix(u) {
  let rows;
  try {
    rows = await query('SELECT c.prefix FROM cloud_user_company uc JOIN cloud_companies c ON c.id=uc.company_id WHERE uc.user_id=? ' +
      'AND (?=1 OR c.id IN (SELECT company_id FROM cloud_company_access WHERE user_id=?))', [u.id, u.admin ? 1 : 0, u.id]);
  } catch (e) {
    if (/no such table/i.test(String(e && e.message))) return '';   // before the first company list existed
    throw e;
  }
  if (!rows[0]) return null;
  const p = String(rows[0].prefix || '');
  return /^(c[a-z0-9]{6}_)?$/.test(p) ? p : null;
}

let cached = null; // signed tokens are reused until close to expiry
async function token(ops) {
  const key = ops.join(',');
  if (cached && cached.key === key && cached.validUntil - Date.now() > 5 * 60 * 1000) return cached.t;
  // the upload size limit is only allowed on upload tokens; Vercel Blob refuses it on read-only ones
  const opts = { pathname: '*', operations: ops, validUntil: Date.now() + 60 * 60 * 1000 };
  if (ops.includes('put')) opts.maximumSizeInBytes = MAX_BYTES;
  const t = await issueSignedToken(opts);
  cached = { key, t, validUntil: t.validUntil };
  return t;
}

function internalOk(req, b) {
  const key = dbToken(), sig = req.headers.get('x-qc-internal'), ts = Number(req.headers.get('x-qc-ts') || 0);
  if (!key || !sig || !(Math.abs(Date.now() / 1000 - ts) < 300)) return false;
  const msg = ['put', String(b.module || ''), String(b.record_id), String(b.filename || ''), String(b.size), String(req.headers.get('x-qc-ts'))].join('|');
  return same(sig, createHmac('sha256', key).update(msg).digest('hex'));
}

export async function POST(req) {
  const url = new URL(req.url);
  if (url.searchParams.get('op') !== 'put') return json(404, { error: 'Not found' });
  let b;
  try { b = await req.json(); } catch (e) { return json(400, { error: 'Bad request' }); }
  const importing = process.env.QC_IMPORT_TOKEN && same(req.headers.get('x-import-token'), process.env.QC_IMPORT_TOKEN);
  // the Claude connector (api/qc_mcp.py, attach_file) has already checked the person and their role; it signs the
  // request with the key both functions share, for this one file, valid for 5 minutes
  const internal = !importing && internalOk(req, b);
  if (!importing && !internal) {
    const u = await signedInUser(req);
    if (!u) return json(401, { error: 'Please sign in.' });
    if (u.must_change) return json(403, { error: 'You must change your password first.' });
    if (!same(req.headers.get('x-csrf'), u.csrf)) return json(403, { error: 'Security token missing or expired - please reload the page.' });
    if (level(u, b.module) < 2) return json(403, { error: 'Your role does not allow attaching files here. Ask an administrator.' });
  }
  const size = Number(b.size || 0);
  if (!(size >= 0) || size > MAX_BYTES) return json(413, { error: 'File too large (max 30 MB).' });
  const fn = String(b.filename || 'file').replace(/[^A-Za-z0-9._ -]+/g, '_').slice(0, 120) || 'file';
  const pathname = 'files/' + randomBytes(12).toString('hex') + '/' + fn;
  const t = await token(['put']);
  const { presignedUrl } = await presignUrl(t, {
    operation: 'put', pathname, access: 'private', maximumSizeInBytes: MAX_BYTES,
    addRandomSuffix: false, allowOverwrite: false, validUntil: Date.now() + 30 * 60 * 1000
  });
  return json(200, { url: presignedUrl, pathname }, importing && req.headers.get('origin') === MOVE_ORIGIN);
}

// a readable page instead of a bare "Internal Server Error" (file links open in a new tab)
const errPage = (status, msg) => new Response('<!doctype html><meta charset="utf-8"><title>QualityCore - file</title>' +
  '<body style="font:15px system-ui,sans-serif;margin:40px;color:#333"><h3>The file could not be opened</h3><p>' +
  String(msg).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c])) +
  '</p><p><a href="/">Back to QualityCore</a></p></body>', { status, headers: { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store' } });

const VIEWABLE = /\.(pdf|png|jpe?g|gif|webp|svg|txt)$/i;

// stream the file through this function, with its real name (used when a signed link cannot be made)
async function streamFile(f) {
  const r = await blobGet(f.path.slice(5), { access: 'private' });
  if (!r || r.statusCode !== 200 || !r.stream) return errPage(404, 'The file "' + f.filename + '" is listed, but it is not in cloud storage. Remove it and attach it again.');
  const name = String(f.filename || 'file').replace(/[^A-Za-z0-9._ -]+/g, '_');
  return new Response(r.stream, { status: 200, headers: {
    'Content-Type': r.blob.contentType || 'application/octet-stream',
    'Content-Disposition': (VIEWABLE.test(name) ? 'inline' : 'attachment') + '; filename="' + name + '"',
    'Cache-Control': 'private, no-store' } });
}

export async function GET(req) {
  try {
    return await getFile(req);
  } catch (e) {
    console.error('blob GET failed', e);
    return errPage(500, 'Cloud storage error: ' + ((e && e.message) || e) + '. Try again in a minute; if it keeps happening, tell your QualityCore administrator.');
  }
}

async function getFile(req) {
  const url = new URL(req.url);
  const op = url.searchParams.get('op');
  if (op !== 'get' && op !== 'raw') return json(404, { error: 'Not found' });
  const u = await signedInUser(req);
  if (!u) return errPage(401, 'Please sign in to QualityCore, then open the file again.');
  const id = parseInt(url.searchParams.get('id') || '', 10);
  const pfx = await companyPrefix(u);
  if (pfx === null) return errPage(403, 'Your sign-in is not assigned to this company. Open the company in QualityCore, then open the file again.');
  const f = (await query('SELECT module, path, filename FROM ' + pfx + 'files WHERE id=?', [id]))[0];
  if (!f || !String(f.path || '').startsWith('blob:')) return errPage(404, 'File not found.');
  if (level(u, f.module) < 1) return errPage(403, 'Your role does not allow opening this file.');
  let presignedUrl;
  try {
    const t = await token(['get']);
    ({ presignedUrl } = await presignUrl(t, { operation: 'get', pathname: f.path.slice(5), access: 'private', validUntil: Date.now() + 5 * 60 * 1000 }));
  } catch (e) {
    console.error('presign failed, streaming instead', e);
    cached = null;
    return streamFile(f);
  }
  if (op === 'raw') {
    // same-origin copy of the file, for pages that read it in the browser (Shop CAD reads master PDFs)
    const r = await fetch(presignedUrl);
    if (!r.ok) return json(502, { error: 'Could not read the file from storage (' + r.status + ').' });
    return new Response(r.body, { status: 200, headers: { 'Content-Type': r.headers.get('content-type') || 'application/octet-stream', 'Cache-Control': 'private, max-age=300' } });
  }
  return new Response(null, { status: 302, headers: { Location: presignedUrl, 'Cache-Control': 'no-store' } });
}
