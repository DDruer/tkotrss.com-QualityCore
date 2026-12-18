/* TKOT website: menu, Software drop-down and the contact form */
(function () {
  const $ = (s, el) => (el || document).querySelector(s);
  const page = document.body.dataset.page || 'home';
  document.querySelectorAll('.nav [data-page]').forEach(a => { if (a.dataset.page === page) a.setAttribute('aria-current', 'page'); });

  document.querySelectorAll('table.price').forEach(t => {   // labels for the stacked phone layout
    const heads = [...t.querySelectorAll('thead th')].map(th => th.textContent);
    t.querySelectorAll('tbody tr').forEach(tr => [...tr.cells].forEach((td, i) => { td.dataset.l = heads[i] || ''; }));
  });
  const menuBtn = $('.menu-btn'), nav = $('#nav');
  if (menuBtn) menuBtn.addEventListener('click', () => { const o = nav.classList.toggle('show'); menuBtn.setAttribute('aria-expanded', String(o)); });
  document.querySelectorAll('.dd').forEach(dd => {
    const b = dd.querySelector('button');
    const set = o => { dd.classList.toggle('open', o); b.setAttribute('aria-expanded', String(o)); };
    b.addEventListener('click', e => { e.stopPropagation(); set(!dd.classList.contains('open')); });
    dd.addEventListener('keydown', e => { if (e.key === 'Escape') { set(false); b.focus(); } });
    document.addEventListener('click', e => { if (!dd.contains(e.target)) set(false); });
  });
  nav && nav.addEventListener('click', e => { if (e.target.closest('a') && nav.classList.contains('show')) { nav.classList.remove('show'); menuBtn.setAttribute('aria-expanded', 'false'); } });

  const form = $('#contact-form');
  if (!form) return;
  const sel = $('#cf-dept'), out = $('#cf-result');
  const pick = v => { if (!v) return; for (const o of sel.options) if (o.text === v || o.value === v) { sel.value = o.value; return; } };
  pick(document.body.dataset.defaultDept);
  document.querySelectorAll('[data-dept]').forEach(a => a.addEventListener('click', () => pick(a.dataset.dept)));
  const show = (cls, text) => { out.className = 'msg ' + cls; out.textContent = text; };
  form.addEventListener('submit', async e => {
    e.preventDefault();
    const d = Object.fromEntries(new FormData(form).entries());
    for (const k in d) d[k] = String(d[k]).trim();
    const miss = [];
    if (!d.name) miss.push('your name');
    if (!/\d{7,}/.test(d.phone.replace(/\D/g, ''))) miss.push('a phone number');
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(d.email)) miss.push('a valid email');
    if (!d.department) miss.push('what you are looking for');
    if (!d.message) miss.push('a short message');
    if (miss.length) { show('err', 'Please add ' + miss.join(', ') + '.'); return; }
    d.page = location.pathname;
    const btn = form.querySelector('button[type=submit]'); btn.disabled = true; btn.textContent = 'Sending…';
    try {
      const r = await fetch('/api/contact', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(d) });
      let j = {}; try { j = await r.json(); } catch (x) { }
      if (!r.ok) throw new Error(j.error || ('The message could not be sent (' + r.status + ').'));
      form.reset(); pick(document.body.dataset.defaultDept);
      show('ok', 'Thank you, your message was sent. We will get back to you within one business day.');
    } catch (err) {
      show('err', (err && err.message ? err.message : 'The message could not be sent.') + ' You can also call 226-280-5733 or email DerekD@tkotrss.com.');
    } finally { btn.disabled = false; btn.textContent = 'Send message'; }
  });
})();
