// QualityCore cloud edition - builds the shared website from qualitycore-web/index.html.
// The page is the same QualityCore screens, minus the in-browser engine: /api/ requests go to the
// shared server (api/index.py) instead of a private copy inside each browser.
// Run: node cloud/build.mjs   (Vercel runs it on every deploy)
import { readFileSync, writeFileSync, mkdirSync, copyFileSync, readdirSync, cpSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const src = join(root, 'qualitycore-web');
const out = join(root, 'cloud-dist');
let html = readFileSync(join(src, 'index.html'), 'utf8');

function cut(re, what) {
  const m = html.match(re);
  if (!m) throw new Error('cloud build: could not find ' + what + ' in index.html');
  html = html.replace(re, '');
  return m;
}

// the TKOT logo lives inside the engine loader; keep it for the sign-in screens
const logo = (html.match(/const TKOT_LOGO = '([^']+)'/) || [])[1];
if (!logo) throw new Error('cloud build: TKOT logo not found');

cut(/<script type="application\/json" id="qc-python">[\s\S]*?<\/script>\s*/, 'the embedded engine');
cut(/<script>window\.QCWEB_CFG[\s\S]*?<\/script>\s*/, 'the engine settings');
cut(/<script src="https:\/\/cdn\.jsdelivr\.net\/pyodide[^"]*"><\/script>\s*/, 'the Pyodide script');
cut(/<script>\/\* QualityCore browser edition - engine loader\.[\s\S]*?<\/script>\s*/, 'the engine loader');
cut(/<script>\/\* QualityCore browser edition - saving files, printing and the "Your data" panel\.[\s\S]*?<\/script>\s*/, 'the browser data panel');

const stub = `<script>/* QualityCore cloud edition: one shared copy for everybody, served by the QualityCore server. */
window.QC_TKOT_LOGO = '${logo}';
window.QC_CLOUD = true;
</script>
`;
html = html.replace('<div id="app">', stub + '<div id="app">');

// attachments: straight from the browser to private cloud storage (any size up to 30 MB), then recorded
const upOld = /const b64 = await new Promise\(res => \{ const r = new FileReader\(\); r\.onload = \(\) => res\(String\(r\.result\)\.split\(','\)\[1\]\); r\.readAsDataURL\(file\); \}\);\s*try \{ await QC\.api\('POST', 'files', \{ module: mod, record_id: id, filename: file\.name, data_b64: b64 \}\); \} catch \(e\) \{ QC\.toast\(e\.message, 'err'\); \}/;
if (!upOld.test(html)) throw new Error('cloud build: attachment upload code not found');
html = html.replace(upOld, "try { await QC.cloudUpload(mod, id, file); } catch (e) { QC.toast(file.name + ': ' + e.message, 'err'); }");
const upload = `<script>/* QualityCore cloud edition - attachments */
(function () {
  const QC = window.QC;
  QC.cloudUpload = async function (mod, id, file) {
    QC.toast('Uploading ' + file.name + '…');
    const q = await fetch('/api/blob?op=put', { method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRF': (QC.me && QC.me.csrf) || '' },
      body: JSON.stringify({ module: mod, record_id: id, filename: file.name, size: file.size }) });
    let s = {}; try { s = await q.json(); } catch (e) { }
    if (!q.ok) throw new Error(s.error || ('upload refused (' + q.status + ')'));
    const r = await fetch(s.url, { method: 'PUT', body: file });
    if (!r.ok) throw new Error('upload failed (' + r.status + ')');
    await QC.api('POST', 'files', { module: mod, record_id: id, filename: file.name, size: file.size, blob_path: s.pathname });
  };
})();
</script>
`;
html = html.replace('</body>', upload + '</body>');
// sign-in page: offer the desktop icon
const forgot = 'Forgot your password? Ask your QualityCore administrator to reset it.</p></form>';
if (!html.includes(forgot)) throw new Error('cloud build: sign-in footer not found');
html = html.replace(forgot, 'Forgot your password? Ask your QualityCore administrator to reset it.</p>' +
  '<p class="tiny muted" style="margin-top:6px"><a href="QualityCore-Desktop-Icon.zip" download>Put a QualityCore icon on this computer\'s desktop (Windows)</a></p></form>');
// wording that only applies to the browser edition
html = html.split('everything stays in this browser').join('one shared QualityCore for your team');

mkdirSync(out, { recursive: true });
writeFileSync(join(out, 'index.html'), html);
for (const f of readdirSync(src)) {
  if (/\.(png|ico|webmanifest|zip)$/.test(f)) copyFileSync(join(src, f), join(out, f));
}
// Shop CAD 2D (drawing editor, library drawings, PIS template) is served as its own page inside QualityCore
cpSync(join(src, 'shopcad'), join(out, 'shopcad'), { recursive: true });
// the company website (tkotrss.com): site/ -> cloud-dist/site, with the shared header, contact form and footer put in
const siteSrc = join(root, 'site'), siteOut = join(out, 'site');
mkdirSync(siteOut, { recursive: true });
const part = n => readFileSync(join(siteSrc, '_' + n + '.html'), 'utf8');
const parts = { header: part('header'), contact: part('contact'), footer: part('footer'), quote: part('quote') };
for (const f of readdirSync(siteSrc)) {
  if (f.startsWith('_')) continue;
  if (f.endsWith('.html')) {
    const page = readFileSync(join(siteSrc, f), 'utf8').replace(/<!--#(header|contact|footer|quote)(?::([a-z]+))?-->/g, (m, n, mod) => n === 'quote' ? parts.quote.replace(/__MODULE__/g, mod || 'all') : parts[n]);   // quote:<module> = the shared quote form for that module
    if (/<!--#/.test(page)) throw new Error('website build: unknown part in ' + f);
    writeFileSync(join(siteOut, f), page);
  } else cpSync(join(siteSrc, f), join(siteOut, f), { recursive: true });   // files and folders (logos/, docs/)
}
console.log('QualityCore cloud site built: ' + Math.round(html.length / 1024) + ' KB');
