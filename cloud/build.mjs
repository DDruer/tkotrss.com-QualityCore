// QualityCore cloud edition - builds the shared website from qualitycore-web/index.html.
// The page is the same QualityCore screens, minus the in-browser engine: /api/ requests go to the
// shared server (api/index.py) instead of a private copy inside each browser.
// Run: node cloud/build.mjs   (Vercel runs it on every deploy)
import { readFileSync, writeFileSync, mkdirSync, copyFileSync, readdirSync } from 'node:fs';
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
// wording that only applies to the browser edition
html = html.split('everything stays in this browser').join('one shared QualityCore for your team');

mkdirSync(out, { recursive: true });
writeFileSync(join(out, 'index.html'), html);
for (const f of readdirSync(src)) {
  if (/\.(png|ico|webmanifest)$/.test(f)) copyFileSync(join(src, f), join(out, f));
}
console.log('QualityCore cloud site built: ' + Math.round(html.length / 1024) + ' KB');
