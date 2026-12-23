/* TKOT website: fixed logo bar drop-downs, the contact form and the grant application request form */
(function () {
  const $ = (s, el) => (el || document).querySelector(s);
  const page = document.body.dataset.page || 'home';
  const progOf = { software: 'quality', recruitment: '', training: 'training', services: 'tkot', quality: 'quality', flex: 'flex' };
  const cur = progOf[page];
  if (cur) { const p = $('.prog[data-prog="' + cur + '"]'); if (p) p.setAttribute('aria-current', 'page'); }

  document.querySelectorAll('table.price').forEach(t => {   // labels for the stacked phone layout
    const heads = [...t.querySelectorAll('thead th')].map(th => th.textContent);
    t.querySelectorAll('tbody tr').forEach(tr => [...tr.cells].forEach((td, i) => { td.dataset.l = heads[i] || ''; }));
  });

  // logo bar: click (and hover on desktop, via CSS) opens a program's menu; one open at a time
  const dds = [...document.querySelectorAll('.dd')];
  const setOpen = (dd, o) => { dd.classList.toggle('open', o); dd.querySelector('button').setAttribute('aria-expanded', String(o)); };
  dds.forEach(dd => {
    const b = dd.querySelector('button');
    b.addEventListener('click', e => { e.stopPropagation(); const o = !dd.classList.contains('open'); dds.forEach(x => setOpen(x, false)); setOpen(dd, o); });
    dd.addEventListener('keydown', e => { if (e.key === 'Escape') { setOpen(dd, false); b.focus(); } });
    dd.querySelectorAll('.dd-menu a').forEach(a => a.addEventListener('click', () => { setOpen(dd, false); b.blur(); }));
  });
  document.addEventListener('click', e => dds.forEach(dd => { if (!dd.contains(e.target)) setOpen(dd, false); }));

  // TKOT Training account: the header buttons and the Training menu show Log in / Sign up, or My training / Log out
  window.tkotAccount = fetch('/api/training/me', { credentials: 'same-origin' }).then(r => r.ok ? r.json() : {}).then(j => j.user || null).catch(() => null);
  window.tkotAccount.then(u => {
    if (!u) return;
    document.querySelectorAll('[data-acct]').forEach(box => {
      const [a, b] = box.querySelectorAll('a');
      a.textContent = u.admin ? 'Training admin' : 'My training'; a.href = '/site/training-account.html'; a.title = u.name;
      b.textContent = 'Log out'; b.href = '#';
      b.addEventListener('click', async e => {
        e.preventDefault();
        try { const r = await fetch('/api/training/logout', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' }); if (!r.ok) throw 0; location.href = '/site/training.html'; }
        catch (x) { b.textContent = 'Try again'; }
      });
    });
  });

  // forms
  const sel = $('#cf-dept');
  const pick = v => { if (!v || !sel) return; for (const o of sel.options) if (o.text === v || o.value === v) { sel.value = o.value; return; } };
  pick(document.body.dataset.defaultDept);
  document.querySelectorAll('[data-dept]').forEach(a => a.addEventListener('click', () => pick(a.dataset.dept)));

  const send = async (form, build, what) => {
    const out = form.querySelector('#cf-result, .result');
    const show = (cls, text) => { out.className = (out.id ? '' : 'result ') + 'msg ' + cls; out.textContent = text; };
    const fd = new FormData(form);
    const d = {};
    for (const [k, v] of fd.entries()) d[k] = d[k] ? d[k] + ', ' + String(v).trim() : String(v).trim();
    const miss = [];
    if (!d.name) miss.push('your name');
    if (!/\d{7,}/.test((d.phone || '').replace(/\D/g, ''))) miss.push('a phone number');
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(d.email || '')) miss.push('a valid email');
    const extra = build ? build(d, miss) : (!d.department && miss.push('what you are looking for'), !d.message && miss.push('a short message'), d);
    if (miss.length) { show('err', 'Please add ' + miss.join(', ') + '.'); return; }
    const body = { name: d.name, company: d.company || '', phone: d.phone, email: d.email, department: extra.department, message: extra.message, website: d.website || '', page: location.pathname };
    const btn = form.querySelector('button[type=submit]'), label = btn.textContent; btn.disabled = true; btn.textContent = 'Sending…';
    try {
      const r = await fetch('/api/contact', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      let j = {}; try { j = await r.json(); } catch (x) { }
      if (!r.ok) throw new Error(j.error || ('The message could not be sent (' + r.status + ').'));
      form.reset(); pick(document.body.dataset.defaultDept);
      show('ok', 'Thank you, your ' + (what || (build ? 'grant request' : 'message')) + ' was sent. We will get back to you within one business day.');
    } catch (err) {
      show('err', (err && err.message ? err.message : 'The message could not be sent.') + ' You can also call 226-280-5733 or email ddruer@tkotrss.com.');
    } finally { btn.disabled = false; btn.textContent = label; }
  };

  const contact = $('#contact-form');
  if (contact) contact.addEventListener('submit', e => { e.preventDefault(); send(contact); });

  // tax & bookkeeping appointment request
  const book = $('#book-form');
  if (book) {
    const pad = n => String(n).padStart(2, '0'), t = new Date();
    const today = t.getFullYear() + '-' + pad(t.getMonth() + 1) + '-' + pad(t.getDate());
    book.querySelectorAll('input[type=date]').forEach(i => { i.min = today; });
    const boxes = ['info-personal', 'info-company', 'info-books', 'info-general'];
    // Module pages show their own services first; "bundle" shows every service for one combined quote.
    const mod = book.dataset.module || 'all', names = { tkot: 'TKOT business services', quality: 'Quality', flex: 'Flex', training: 'Training' };
    const bundleT = $('#bundle-toggle');
    if (mod === 'all') $('#bundle-row').hidden = true;
    else { const eb = $('#book-eyebrow'); if (eb) eb.textContent = 'Quote for ' + (names[mod] || mod); }
    const filter = () => {
      const all = mod === 'all' || (bundleT && bundleT.checked);
      book.querySelectorAll('.svcpick label[data-mod]').forEach(l => {
        const show = all || l.dataset.mod.split(' ').includes(mod);
        l.hidden = !show; if (!show) l.querySelector('input').checked = false;
      });
      book.querySelectorAll('.sgroup').forEach(g => { g.hidden = !g.querySelector('label[data-mod]:not([hidden])'); });
    };
    if (bundleT) bundleT.addEventListener('change', () => { filter(); sync(); });
    filter();
    const sync = () => {
      const on = new Set([...book.querySelectorAll('input[name=service]:checked')].map(c => c.dataset.show));
      boxes.forEach(id => { $('#' + id).hidden = !on.has(id); });
      $('#info-none').hidden = on.size > 0;
      const appt = (book.querySelector('input[name=kind]:checked') || {}).value !== 'Quote';
      $('#timebox').hidden = !appt;
      $('#bk-submit').textContent = appt ? 'Request my appointment' : 'Request my quote';
    };
    book.addEventListener('change', e => { if (e.target.name === 'service' || e.target.name === 'kind') sync(); });
    book.addEventListener('reset', () => setTimeout(() => { filter(); sync(); }, 0));
    sync();
    const labelOf = el => { const l = el.labels && el.labels[0]; if (!l) return el.name; const c = l.cloneNode(true); c.querySelectorAll('.hint,.req').forEach(x => x.remove()); return c.textContent.trim(); };
    book.addEventListener('submit', e => {
      e.preventDefault();
      send(book, (d, miss) => {
        if (!d.service) miss.push('the service you need');
        const appt = d.kind !== 'Quote';
        if (appt) {
          if (!d.date) miss.push('a preferred date');
          else if (d.date < today) miss.push('a date that is not in the past');
          if (!d.time) miss.push('a preferred time');
          if (!d.how) miss.push('how you would like to meet');
        }
        const lines = [appt ? 'APPOINTMENT REQUEST' : 'QUOTE REQUEST', 'From page: ' + (names[mod] || 'Book / quote page') + (bundleT && bundleT.checked ? ' (bundled quote)' : ''), 'Services: ' + (d.service || '')];
        if (appt) lines.push('Preferred: ' + (d.date || '') + ', ' + (d.time || '') + (d.date2 ? ' (second choice ' + d.date2 + ')' : ''), 'Meet by: ' + (d.how || ''));
        boxes.forEach(id => {
          const box = $('#' + id); if (box.hidden) return;
          lines.push('', box.querySelector('h4').textContent.toUpperCase());
          box.querySelectorAll('input:not([type=checkbox]),select').forEach(el => { if (el.value.trim()) lines.push(labelOf(el) + ': ' + el.value.trim()); });
          const ticks = [...box.querySelectorAll('input[type=checkbox]:checked')].map(c => c.value);
          if (ticks.length) lines.push('Income: ' + ticks.join(', '));
        });
        if (d.message) lines.push('', 'Notes: ' + d.message);
        return { department: 'Appointment or quote request', message: lines.join('\n') };
      }, (book.querySelector('input[name=kind]:checked') || {}).value === 'Quote' ? 'quote request' : 'appointment request');
    });
  }

  const quote = $('#quote-form');
  if (quote) quote.addEventListener('submit', e => {
    e.preventDefault();
    send(quote, (d, miss) => {
      if (!d.interest) miss.push('what you are interested in');
      if (!d.company) miss.push('your company');
      return { department: 'Software quote', message: 'SOFTWARE QUOTE REQUEST\nInterested in: ' + (d.interest || '') + '\nUsers: ' + (d.users || 'not given') + '\nSites / companies: ' + (d.sites || 'not given') + (d.message ? '\n\n' + d.message : '') };
    }, 'quote request');
  });

  // home page question box: up to 1,000 words, to Christina Kan and Derek Druer (department "General question")
  const qf = $('#question-form');
  if (qf) {
    const words = t => (t.trim().match(/\S+/g) || []).length;
    const msg = $('#qq-msg'), cnt = $('#qq-count');
    const upd = () => { const n = words(msg.value); cnt.textContent = n.toLocaleString() + ' / 1,000 words'; cnt.style.color = n > 1000 ? '#b4231a' : ''; };
    msg.addEventListener('input', upd);
    qf.addEventListener('reset', () => setTimeout(upd, 0));
    qf.addEventListener('submit', e => {
      e.preventDefault();
      send(qf, (d, miss) => {
        if (!d.message) miss.push('your message');
        else if (words(d.message) > 1000) miss.push('a message of 1,000 words or fewer');
        return { department: 'General question', message: d.message };
      }, 'question');
    });
  }

  const grant = $('#grant-form');
  if (grant) grant.addEventListener('submit', e => {
    e.preventDefault();
    send(grant, (d, miss) => {
      if (!d.company) miss.push('your company');
      if (!d.region) miss.push('your province or state');
      if (!d.fund) miss.push('what you would like funded');
      if (!d.message) miss.push('a few words about the project');
      return {
        department: 'Grants & funding',
        message: 'GRANT APPLICATION REQUEST\n' +
          'Province / state: ' + (d.region || '') + '\n' +
          'Employees: ' + (d.employees || 'not given') + '\n' +
          'Funding for: ' + (d.fund || '') + '\n' +
          'Estimated cost: ' + (d.cost || 'not given') + '\n' +
          'Planned start: ' + (d.start || 'not given') + '\n\n' + (d.message || '')
      };
    });
  });
})();
