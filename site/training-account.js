/* TKOT Training account page: log in, sign up, forgotten password, orders, and training admin */
(function () {
  const $ = s => document.querySelector(s);
  const views = [...document.querySelectorAll('[data-view]')];
  const titles = { login: 'Log in to TKOT Training', signup: 'Sign up for TKOT Training', forgot: 'Forgot your password?', reset: 'Choose a new password', account: 'My training' };
  const roles = { student: 'Student / client', employee: 'Employee', company_admin: 'Company profile admin', instructor: 'Instructor', staff: 'TKOT / RSS staff' };
  let me = null, token = '', adminData = null, adminTab = 'admin-requests';

  const post = async (path, body) => {
    const r = await fetch('/api/training/' + path, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    let j = {}; try { j = await r.json(); } catch (e) { }
    if (!r.ok) throw new Error(j.error || 'Something went wrong (' + r.status + '). Please try again or call 226-280-5733.');
    return j;
  };
  const adminFetch = async (path, opt) => {
    const headers = Object.assign({ 'Content-Type': 'application/json' }, (opt && opt.headers) || {});
    if (me && me.csrf) headers['X-CSRF'] = me.csrf;
    const r = await fetch('/api/training/admin/' + path, Object.assign({ credentials: 'same-origin', headers }, opt || {}));
    let j = {}; try { j = await r.json(); } catch (e) { }
    if (!r.ok) throw new Error(j.error || 'The training admin request failed.');
    return j;
  };

  function show() {
    let v = location.hash.slice(1);
    if (v.startsWith('reset=')) { token = v.slice(6); history.replaceState(null, '', location.pathname + '#reset'); v = 'reset'; }
    if (v.startsWith('admin-')) { adminTab = v; v = 'account'; }
    if (v === 'reset' && !token) v = 'forgot';
    if (!['login', 'signup', 'forgot', 'reset'].includes(v)) v = 'login';
    if (me && v !== 'reset') v = 'account';
    views.forEach(x => { x.hidden = x.dataset.view !== v; });
    $('#acct-title').textContent = me && me.admin ? 'Training admin' : titles[v];
    $('#acct-tabs').hidden = v === 'account' || v === 'reset';
    $('#acct-tabs').style.display = $('#acct-tabs').hidden ? 'none' : '';
    $('#acct-box').classList.toggle('wide', !!(me && me.admin && v === 'account'));
    document.querySelectorAll('#acct-tabs a').forEach(a => a.getAttribute('href') === '#' + v ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current'));
    if (v === 'account') account();
  }

  function roleLabel(u) {
    if (u.admin) return 'Training administrator';
    if (u.kind === 'staff') return u.staff_ok ? 'TKOT / RSS staff' : 'TKOT / RSS staff: waiting for confirmation';
    return roles[u.role] || 'Client';
  }

  async function account() {
    $('#me-name').textContent = me.name;
    $('#me-info').textContent = [me.company, me.email, me.phone, me.title, me.department, roleLabel(me), me.status === 'pending' ? 'Waiting for approval' : ''].filter(Boolean).join(' · ');
    $('#me-wait').hidden = me.approved !== false && me.status !== 'pending';
    const box = $('#me-orders');
    const say = t => { const p = document.createElement('p'); p.className = 'small'; p.textContent = t; box.replaceChildren(p); };
    try {
      const r = await fetch('/api/training/orders', { credentials: 'same-origin' });
      if (!r.ok) throw 0;
      const { orders } = await r.json();
      if (!orders.length) say('No orders yet. Orders you place while logged in are listed here.');
      else box.replaceChildren(...orders.map(o => {
        const d = document.createElement('details'), s = document.createElement('summary'), p = document.createElement('p');
        const total = (o.message.match(/^TOTAL: (.+)$/m) || [])[1];
        s.textContent = String(o.created).slice(0, 10) + (o.title ? ' · ' + o.title : '') + (total ? ' · ' + total + (o.title ? '' : ' before tax') : '') + ' · ' + (o.status === 'handled' ? 'Processed' : 'Received');
        p.className = 'order'; p.textContent = o.message; d.append(s, p); d.style.padding = '8px 0'; return d;
      }));
    } catch (e) { say('Your orders could not be loaded. Please refresh the page.'); }
    const adminBox = $('#train-admin');
    adminBox.hidden = !me.admin;
    if (me.admin) loadAdmin();
  }

  function field(label, name, value, type) {
    const wrap = document.createElement('div'); wrap.className = 'f';
    const lab = document.createElement('label'); lab.textContent = label; lab.htmlFor = name;
    const input = document.createElement(type === 'textarea' ? 'textarea' : 'input');
    input.id = name; input.name = name; input.value = value || '';
    if (type && type !== 'textarea') input.type = type;
    wrap.append(lab, input); return wrap;
  }
  function select(label, name, options, value) {
    const wrap = document.createElement('div'); wrap.className = 'f';
    const lab = document.createElement('label'); lab.textContent = label; lab.htmlFor = name;
    const sel = document.createElement('select'); sel.id = name; sel.name = name;
    options.forEach(([v, t]) => { const o = document.createElement('option'); o.value = v; o.textContent = t; if (String(v) === String(value || '')) o.selected = true; sel.append(o); });
    wrap.append(lab, sel); return wrap;
  }
  function btn(text, cls, fn) {
    const b = document.createElement('button'); b.type = 'button'; b.className = 'btn ' + (cls || 'ghost'); b.textContent = text; b.onclick = fn; return b;
  }
  function companyOptions() {
    return [['', 'No company profile yet']].concat((adminData.companies || []).map(c => [String(c.id), c.name]));
  }
  function roleOptions() {
    return Object.keys(roles).map(k => [k, roles[k]]);
  }

  function userCard(u, pending) {
    const card = document.createElement('div'); card.className = 'train-card';
    const head = document.createElement('h3'); head.textContent = u.name || u.email;
    const info = document.createElement('p'); info.className = 'small';
    info.textContent = [u.email, u.phone, u.company, u.title, u.department, roleLabel(u), u.status, u.active ? '' : 'Turned off'].filter(Boolean).join(' · ');
    const form = document.createElement('div'); form.className = 'train-grid';
    form.append(
      select('Approve as', 'role-' + u.id, roleOptions(), u.role || 'student'),
      select('Company profile', 'co-' + u.id, companyOptions(), u.company_id || ''),
      field('Job title', 'title-' + u.id, u.title),
      field('Department', 'dept-' + u.id, u.department),
      field('Employee number', 'emp-' + u.id, u.employee_no),
      field('OEM customer', 'oem-' + u.id, u.oem),
      field('PPAP level', 'ppap-' + u.id, u.ppap_level || (adminData.settings && adminData.settings.default_ppap_level) || '3'),
      field('CSR / customer notes', 'csr-' + u.id, u.csr, 'textarea')
    );
    const actions = document.createElement('div'); actions.className = 'btns';
    const payload = () => ({
      role: $('#role-' + u.id).value, company_id: $('#co-' + u.id).value, title: $('#title-' + u.id).value,
      department: $('#dept-' + u.id).value, employee_no: $('#emp-' + u.id).value, oem: $('#oem-' + u.id).value,
      ppap_level: $('#ppap-' + u.id).value, csr: $('#csr-' + u.id).value
    });
    if (pending) {
      actions.append(btn('Approve request', 'primary', () => saveUser(u, Object.assign({ action: 'approve' }, payload()))));
      actions.append(btn('Decline', 'ghost', () => saveUser(u, { action: 'decline' })));
    } else {
      actions.append(btn('Save profile', 'primary', () => saveUser(u, Object.assign({ action: 'save' }, payload()))));
      if (u.kind === 'staff' && !u.staff_ok) actions.append(btn('Confirm staff', 'sun', () => saveUser(u, Object.assign({ action: 'confirm' }, payload()))));
      actions.append(btn(u.admin ? 'Remove admin' : 'Make training admin', 'ghost', () => saveUser(u, { action: 'admin', admin: !u.admin })));
      actions.append(btn('Password link', 'ghost', () => saveUser(u, { action: 'link' })));
      actions.append(btn(u.active ? 'Turn off' : 'Turn on', 'ghost', () => saveUser(u, { action: u.active ? 'off' : 'on' })));
    }
    card.append(head, info, form, actions);
    return card;
  }

  function companyCard(c) {
    const card = document.createElement('div'); card.className = 'train-card';
    const head = document.createElement('h3'); head.textContent = c && c.name ? c.name : 'New company profile';
    const form = document.createElement('div'); form.className = 'train-grid';
    const id = c && c.id ? c.id : 'new';
    const fields = [
      ['Company name', 'name'], ['Legal name', 'legal_name'], ['Trade name', 'dba'], ['Customer code', 'customer_code'],
      ['Supplier code', 'supplier_code'], ['OEM', 'oem'], ['Address', 'address'], ['City', 'city'], ['Province / state', 'region'],
      ['Postal / ZIP', 'postal'], ['Country', 'country'], ['Phone', 'phone'], ['Email', 'email'], ['Website', 'website'],
      ['IATF 16949', 'iatf'], ['ISO 9001', 'iso9001'], ['ISO 14001', 'iso14001'], ['ISO 45001', 'iso45001'],
      ['Quality contact', 'quality_contact'], ['Purchasing contact', 'purchasing_contact'], ['Billing contact', 'billing_contact'],
      ['Training coordinator', 'training_coordinator'], ['Currency', 'currency'], ['Language', 'language'],
      ['Employees', 'employee_count'], ['Sites', 'sites'], ['Default PPAP level', 'ppap_level'], ['Special characteristics', 'special_chars']
    ];
    fields.forEach(([label, key]) => form.append(field(label, 'co-' + id + '-' + key, c ? c[key] : (key === 'currency' ? 'CAD' : key === 'language' ? 'English' : key === 'ppap_level' ? '3' : ''))));
    form.append(field('CSR / AIAG customer notes', 'co-' + id + '-csr', c ? c.csr : '', 'textarea'));
    form.append(field('Internal notes', 'co-' + id + '-notes', c ? c.notes : '', 'textarea'));
    const actions = document.createElement('div'); actions.className = 'btns';
    actions.append(btn(c && c.id ? 'Save company profile' : 'Add company profile', 'primary', async () => {
      const body = {};
      fields.concat([['csr', 'csr'], ['notes', 'notes']]).forEach(([, key]) => { body[key] = $('#co-' + id + '-' + key).value; });
      body.status = 'approved';
      try {
        if (c && c.id) await adminFetch('companies/' + c.id, { method: 'PUT', body: JSON.stringify(body) });
        else await adminFetch('companies', { method: 'POST', body: JSON.stringify(body) });
        loadAdmin();
      } catch (e) { $('#admin-status').textContent = e.message; }
    }));
    card.append(head, form, actions);
    return card;
  }

  function renderAdmin() {
    document.querySelectorAll('#admin-tabs a').forEach(a => a.getAttribute('href') === '#' + adminTab ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current'));
    ['admin-requests', 'admin-people', 'admin-companies', 'admin-settings'].forEach(id => { $('#' + id).hidden = id !== adminTab; });
    const pending = (adminData.users || []).filter(u => u.status === 'pending' || (u.kind === 'staff' && !u.staff_ok && u.active));
    $('#admin-status').textContent = pending.length ? pending.length + ' request' + (pending.length > 1 ? 's' : '') + ' waiting for approval.' : 'No requests are waiting.';
    const req = $('#admin-requests');
    req.replaceChildren(...(pending.length ? pending.map(u => userCard(u, true)) : [Object.assign(document.createElement('p'), { className: 'small', textContent: 'No new user or employee requests are waiting.' })]));
    const people = $('#admin-people');
    people.replaceChildren(...((adminData.users || []).length ? adminData.users.map(u => userCard(u, false)) : [Object.assign(document.createElement('p'), { className: 'small', textContent: 'Nobody has signed up yet.' })]));
    const cos = $('#admin-companies');
    cos.replaceChildren(companyCard(null), ...((adminData.companies || []).map(companyCard)));
    const set = adminData.settings || {};
    const box = $('#admin-settings');
    const form = document.createElement('div'); form.className = 'train-grid';
    form.append(
      select('New accounts need approval', 'set-require', [['1', 'Yes'], ['0', 'No']], set.require_approval || '1'),
      field('Default currency', 'set-currency', set.default_currency || 'CAD'),
      field('Default language', 'set-language', set.default_language || 'English'),
      field('Default PPAP level', 'set-ppap', set.default_ppap_level || '3'),
      field('OEM choices', 'set-oem', set.oem_choices || ''),
      field('CSR note', 'set-csr', set.csr_note || '', 'textarea'),
      field('Profile note', 'set-profile', set.profile_note || '', 'textarea')
    );
    const save = btn('Save AIAG settings', 'primary', async () => {
      try {
        await adminFetch('settings', { method: 'PUT', body: JSON.stringify({
          require_approval: $('#set-require').value, default_currency: $('#set-currency').value,
          default_language: $('#set-language').value, default_ppap_level: $('#set-ppap').value,
          oem_choices: $('#set-oem').value, csr_note: $('#set-csr').value, profile_note: $('#set-profile').value
        }) });
        loadAdmin();
      } catch (e) { $('#admin-status').textContent = e.message; }
    });
    box.replaceChildren(form, save);
  }

  async function saveUser(u, body) {
    $('#admin-status').textContent = 'Saving…';
    try {
      const j = await adminFetch('users/' + u.id, { method: 'PUT', body: JSON.stringify(body) });
      if (j.link) prompt('Send this link to ' + u.email + '. It works once, for 72 hours:', j.link);
      await loadAdmin();
    } catch (e) { $('#admin-status').textContent = e.message; }
  }

  async function loadAdmin() {
    try {
      adminData = await adminFetch('overview');
      renderAdmin();
    } catch (e) { $('#admin-status').textContent = e.message; }
  }

  const done = () => {
    let cart = '{}'; try { cart = sessionStorage.getItem('tkot-cart') || '{}'; } catch (e) { }
    if (cart !== '{}') location.href = '/site/training.html#order';
    else { history.replaceState(null, '', location.pathname); location.reload(); }
  };

  document.querySelectorAll('form[data-view=signup] input[name=role]').forEach(r => r.addEventListener('change', () => {
    $('#su-kind').value = r.value === 'staff' ? 'staff' : 'client';
  }));

  document.querySelectorAll('form[data-view]').forEach(form => form.addEventListener('submit', async e => {
    e.preventDefault();
    const v = form.dataset.view, out = form.querySelector('.result'), d = Object.fromEntries(new FormData(form).entries());
    const say = (cls, t) => { out.className = 'result msg ' + cls; out.textContent = t; };
    if ('confirm' in d && d.password !== d.confirm) return say('err', 'The two passwords are not the same.');
    delete d.confirm;
    if (v === 'reset') d.token = token;
    if (v === 'signup') d.kind = d.role === 'staff' ? 'staff' : 'client';
    const b = form.querySelector('button[type=submit]'), label = b.textContent; b.disabled = true; b.textContent = 'One moment…';
    try {
      await post(v, d);
      if (v === 'forgot') { form.reset(); say('ok', 'If there is an account with that email, a link is on its way within one business day.'); }
      else return done();
    } catch (err) { say('err', err.message); }
    b.disabled = false; b.textContent = label;
  }));

  document.querySelectorAll('#admin-tabs a').forEach(a => a.addEventListener('click', e => {
    e.preventDefault(); adminTab = a.getAttribute('href').slice(1); loadAdmin();
  }));

  window.addEventListener('hashchange', show);
  show();
  window.tkotAccount.then(u => { me = u; show(); });
})();
