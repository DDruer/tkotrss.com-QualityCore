/* Admin panel change log: every update to the website and QualityCore (from the GitHub repository the site is
   built from), checked against what the site reports it is running (/api/site-version). Refreshes on its own. */
(function () {
  const REPO = 'DDruer/tkotrss.com-QualityCore';
  const $ = s => document.querySelector(s);
  const el = (tag, text, cls) => { const e = document.createElement(tag); if (text != null) e.textContent = text; if (cls) e.className = cls; return e; };
  const when = iso => new Date(iso).toLocaleString('en-CA', { year: 'numeric', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
  const files = {};   // commit sha -> list of changed files (fetched once, kept for this visit)
  try { Object.assign(files, JSON.parse(sessionStorage.getItem('tkot-log-files') || '{}')); } catch (e) { }

  // full names for the accounts that update the site (add a line here for each new person)
  const FULL = { ddruer: 'Derek Druer', 'derek druer': 'Derek Druer', 'derek druer (via claude)': 'Derek Druer (through Claude)', claude: 'Claude (for Derek Druer)' };
  const fullName = (name, login) => FULL[(login || '').toLowerCase()] && !/via claude/i.test(name || '') ? FULL[(login || '').toLowerCase()] : (FULL[(name || '').toLowerCase()] || name || login || '?');
  const program = (msg, fl) => {
    if (fl) {
      const site = fl.some(f => f.startsWith('site/')), qc = fl.some(f => !f.startsWith('site/'));
      return site && qc ? 'Website + QualityCore' : site ? 'Website' : 'QualityCore';
    }
    return /^(Website|Training|www\.tkotrss\.com)\b/i.test(msg) ? 'Website' : 'QualityCore';
  };

  let running = null;
  async function loadRunning() {
    try {
      const r = await fetch('/api/site-version', { cache: 'no-store' });
      running = r.ok ? await r.json() : null;
    } catch (e) { running = null; }
    const host = $('#host'); host.textContent = '';
    const box = (title, lines) => { const d = el('div'); d.append(el('b', title)); lines.forEach(l => d.append(el('span', l))); host.append(d); };
    box('Where it is hosted', ['Website + QualityCore: Vercel, project "qualitycore"' + (running && running.region ? ', region ' + running.region : ''),
      'Addresses: www.tkotrss.com (domain registered and DNS at GoDaddy), qualitycore-delta.vercel.app',
      'Code: GitHub, ' + REPO]);
    box('Running right now', running && running.commit
      ? ['Update ' + running.commit.slice(0, 7) + ': ' + (running.message || ''), 'Made by ' + fullName(running.author, running.login) + (running.login ? ' (GitHub: ' + running.login + ')' : ''), 'Branch ' + (running.branch || '?') + ' · ' + (running.environment || '')]
      : ['The site did not report its running version just now.']);
    box('Other programs', ['FlexERP: Vercel, project "flexerp" (flexerp-omega.vercel.app)', 'RSS / Training portal: Vercel, project "rss-portal" (rss-portal.vercel.app)', 'Not in this log yet.']);
  }

  async function loadFiles(sha) {
    if (files[sha]) return files[sha];
    const r = await fetch('https://api.github.com/repos/' + REPO + '/commits/' + sha);
    if (!r.ok) throw new Error(r.status);
    const j = await r.json();
    files[sha] = (j.files || []).map(f => f.filename);
    try { sessionStorage.setItem('tkot-log-files', JSON.stringify(files)); } catch (e) { }
    return files[sha];
  }

  async function loadLog() {
    const status = $('#log-status');
    let list;
    try {
      const r = await fetch('https://api.github.com/repos/' + REPO + '/commits?per_page=40');
      if (r.status === 403 || r.status === 429) { status.textContent = 'GitHub limits how often this list can be read. It will try again in a few minutes.'; return; }
      if (!r.ok) throw new Error('GitHub answered ' + r.status);
      list = await r.json();
    } catch (e) { status.textContent = 'Could not load the change log just now (' + e.message + ').'; return; }
    const runIdx = running && running.commit ? list.findIndex(c => c.sha === running.commit) : -1;
    const tb = $('#log tbody'); tb.textContent = '';
    list.forEach((c, i) => {
      const msg = c.commit.message, first = msg.split('\n')[0].replace(/\s*\(#\d+\)$/, '');
      const tr = document.createElement('tr');
      tr.append(el('td', when(c.commit.author.date)));
      const prog = el('td', program(first, files[c.sha])); tr.append(prog);
      const what = el('td'); what.append(el('b', first));
      const det = el('details'); det.append(el('summary', 'Details and files changed'));
      const body = msg.split('\n').slice(1).join('\n').replace(/^(Co-authored-by|Claude-Session):.*$/gim, '').trim();
      if (body) det.append(el('pre', body));
      const fl = el('pre', files[c.sha] ? files[c.sha].join('\n') : 'Open to list the files…');
      det.append(fl);
      det.addEventListener('toggle', async () => {
        if (!det.open || files[c.sha]) return;
        try { const f = await loadFiles(c.sha); fl.textContent = f.join('\n') || '(no files)'; prog.textContent = program(first, f); }
        catch (e) { fl.textContent = 'Could not list the files just now.'; }
      });
      det.append(el('span', 'Update ' + c.sha.slice(0, 7), 'small'));
      what.append(det); tr.append(what);
      const who = el('td'); who.append(el('b', fullName(c.commit.author.name, c.author && c.author.login)));
      if (c.author && c.author.login) who.append(el('div', 'GitHub: ' + c.author.login, 'small'));
      tr.append(who);
      const st = el('td');
      if (runIdx < 0) st.append(el('span', running && running.commit ? 'Not found' : '?', 'run old'));
      else if (i === runIdx) st.append(el('span', 'Running now', 'run now'));
      else if (i < runIdx) st.append(el('span', 'Not live yet', 'run wait'));
      else st.append(el('span', 'Replaced', 'run old'));
      tr.append(st);
      tb.append(tr);
    });
    const now = new Date().toLocaleTimeString('en-CA', { hour: 'numeric', minute: '2-digit' });
    status.textContent = list.length + ' latest updates · checked at ' + now +
      (runIdx === 0 ? ' · the site is running the newest update' : runIdx > 0 ? ' · ' + runIdx + ' newer update(s) not live yet' : '');
  }

  async function refresh() { await loadRunning(); await loadLog(); }
  $('#log-refresh').addEventListener('click', refresh);
  refresh();
  setInterval(refresh, 5 * 60 * 1000);   // GitHub allows about 60 reads an hour without a key
})();
