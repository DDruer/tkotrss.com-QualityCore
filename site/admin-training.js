/* Admin panel: TKOT Training accounts (site owner only; the server checks this on every request) */
(function () {
  const $ = s => document.querySelector(s), st = $('#ta-status'), body = $('#ta tbody');
  const cell = (...lines) => { const td = document.createElement('td'); lines.filter(Boolean).forEach(l => { const s = document.createElement('small'); s.style.fontSize = '14px'; s.textContent = l; td.append(s); }); return td; };
  let csrf = '';

  async function act(u, action, ask) {
    if (ask && !confirm(ask)) return;
    st.textContent = 'Saving…';
    try {
      const r = await fetch('/api/training/admin/users/' + u.id, { method: 'PUT', headers: { 'Content-Type': 'application/json', 'X-CSRF': csrf }, body: JSON.stringify({ action }) });
      const j = await r.json(); if (!r.ok) throw new Error(j.error);
      if (j.link) { st.textContent = 'Saved.'; prompt('Send this link to ' + u.email + '. It works once, for 72 hours:', j.link); }
      load();
    } catch (e) { st.textContent = 'Not saved: ' + (e.message || 'please try again.'); }
  }

  async function load() {
    try {
      csrf = ((await (await fetch('/api/me')).json()) || {}).csrf || '';
      const r = await fetch('/api/training/admin/users', { cache: 'no-store' }), j = await r.json();
      if (!r.ok) throw new Error(j.error);
      const wait = j.users.filter(u => u.kind === 'staff' && !u.staff_ok && u.active).length;
      const pending = j.users.filter(u => u.status === 'pending' || (u.kind === 'staff' && !u.staff_ok && u.active)).length;
      st.textContent = j.users.length ? j.users.length + ' account' + (j.users.length > 1 ? 's' : '') + (pending ? ', ' + pending + ' waiting for approval' : '') + '. Open Training admin after you log in on the training account page to approve employees, company profiles and AIAG settings.' : 'Nobody has signed up yet.';
      $('#ta').hidden = !j.users.length;
      body.replaceChildren(...j.users.map(u => {
        const tr = document.createElement('tr'), td = document.createElement('td');
        const btn = (t, a, ask) => { const b = document.createElement('button'); b.type = 'button'; b.className = 'btn ghost'; b.style.cssText = 'padding:4px 10px;min-height:0;font-size:13px;margin:2px'; b.textContent = t; b.onclick = () => act(u, a, ask); td.append(b); };
        if (u.kind === 'staff' && !u.staff_ok) { btn('Confirm staff', 'confirm'); btn('Not staff', 'client'); }
        btn('Password link', 'link');
        u.active ? btn('Turn off', 'off', 'Turn off the account of ' + u.name + '?') : btn('Turn on', 'on');
        tr.append(cell(u.name, u.company), cell(u.email, u.phone), cell(u.kind === 'staff' ? (u.staff_ok ? 'Staff' : 'Staff, waiting') : 'Client', u.active ? '' : 'Turned off'), cell(String(u.orders)), cell(u.last_login || 'Never'), td);
        return tr;
      }));
    } catch (e) { st.textContent = 'The accounts could not be loaded: ' + (e.message || 'please refresh.'); }
  }
  load();
})();
