/* TKOT training page: course list, order and checkout (orders go to the website inbox; payment by e-Transfer request) */
(function () {
  const $ = s => document.querySelector(s);
  const money = n => '$' + n.toLocaleString('en-CA');
  // Prices per person, CAD. Core Tools: bundle $900 / 5 = $180; SPC, MSA, PPAP 20% off ($144); the $108 saved is split onto APQP and FMEA ($234).
  const C = [
    { id: 'lead', g: 'iatf', name: 'IATF 16949:2016 Lead Auditor + Supplier Auditor Certification', meta: '5 days · class of 5–6', was: 2095, price: 1965, del: true },
    { id: 'internal', g: 'iatf', name: 'IATF 16949:2016 Understanding & Internal Auditor Certification', meta: '4 days · class of 5–15', was: 1595, price: 1495, del: true },
    { id: 'pfmea', g: 'iatf', name: 'AIAG & VDA Process FMEA', meta: '2 days · understanding and implementing with control plans', was: 975, price: 915, del: true },
    { id: 'rfmea', g: 'iatf', name: 'Reverse FMEA for Practitioners', meta: '1 day', was: 475, price: 445, del: true },
    { id: 'corein', g: 'iatf', name: 'Core Tools bundle, in person with your IATF or ISO course', meta: 'APQP, FMEA, SPC, MSA and PPAP · needs an IATF or ISO course in this order', price: 900, needs: ['lead', 'internal', 'pfmea', 'rfmea'] },
    { id: 'bundle', g: 'core', name: 'Core Tools bundle: all 5 courses', meta: 'APQP, FMEA, SPC, MSA and PPAP · online', price: 900, best: true },
    { id: 'apqp', g: 'core', name: 'APQP: Advanced Product Quality Planning', meta: 'Online', price: 234 },
    { id: 'fmea', g: 'core', name: 'FMEA: Failure Mode & Effects Analysis', meta: 'Online', price: 234 },
    { id: 'spc', g: 'core', name: 'SPC: Statistical Process Control', meta: 'Online', price: 144 },
    { id: 'msa', g: 'core', name: 'MSA: Measurement Systems Analysis', meta: 'Online', price: 144 },
    { id: 'ppap', g: 'core', name: 'PPAP: Production Part Approval Process', meta: 'Online', price: 144 },
    { id: 'fmea5b', g: 'addon', name: 'FMEA5 upgrade with the Core Tools bundle', meta: 'Add to a Core Tools bundle', price: 300, needs: ['bundle', 'corein'] },
    { id: 'fmea5s', g: 'addon', name: 'FMEA5 upgrade with the FMEA course', meta: 'Add to the single FMEA course', price: 450, needs: ['fmea'] }
  ];
  const by = Object.fromEntries(C.map(c => [c.id, c]));
  const qty = {}, del = {};
  try { Object.assign(qty, JSON.parse(sessionStorage.getItem('tkot-cart') || '{}')); } catch (e) { }
  const save = () => { try { sessionStorage.setItem('tkot-cart', JSON.stringify(qty)); } catch (e) { } };

  const row = c => `<div class="crow${c.best ? ' best' : ''}" data-id="${c.id}">
    <div class="cinfo"><b>${c.name.replace(/&/g, '&amp;')}</b><small>${c.meta.replace(/&/g, '&amp;')}</small>${c.best ? '<span class="free">Best value</span>' : ''}</div>
    <div class="cprice">${c.was ? `<s>${money(c.was)}</s>` : ''}<b>${c.g === 'addon' ? '+' : ''}${money(c.price)}</b><small>per person</small></div>
    ${c.del ? `<label class="cdel"><span class="sr">Delivery</span><select data-del="${c.id}"><option>Online</option><option>In person</option></select></label>` : '<span class="cdel"></span>'}
    <div class="cqty"><button type="button" data-step="-1" aria-label="One fewer person">−</button><input type="number" min="0" max="99" value="0" data-q="${c.id}" aria-label="People for ${c.name.replace(/&/g, '&amp;')}"><button type="button" data-step="1" aria-label="One more person">+</button></div>
  </div>`;
  $('#list-iatf').innerHTML = C.filter(c => c.g === 'iatf').map(row).join('');
  $('#list-core').innerHTML = C.filter(c => c.g === 'core').map(row).join('');
  $('#list-addon').innerHTML = C.filter(c => c.g === 'addon').map(row).join('');

  const setQ = (id, v) => { v = Math.max(0, Math.min(99, parseInt(v, 10) || 0)); if (v) qty[id] = v; else delete qty[id]; save(); render(); };
  document.addEventListener('click', e => {
    const b = e.target.closest('[data-step]'); if (!b) return;
    const id = b.closest('.crow').dataset.id; setQ(id, (qty[id] || 0) + +b.dataset.step);
  });
  document.addEventListener('input', e => { if (e.target.dataset.q) setQ(e.target.dataset.q, e.target.value); });
  document.addEventListener('change', e => { if (e.target.dataset.del) { del[e.target.dataset.del] = e.target.value; render(); } });

  const problems = () => {
    const p = [];
    C.filter(c => c.needs && qty[c.id]).forEach(c => {
      const base = c.needs.reduce((n, id) => n + (qty[id] || 0), 0);
      if (!base) p.push(c.name + ' needs ' + (c.id === 'corein' ? 'an IATF or ISO course' : c.id === 'fmea5s' ? 'the FMEA course' : 'a Core Tools bundle') + ' in this order.');
      else if (c.id !== 'corein' && qty[c.id] > base) p.push(c.name + ': no more people than are taking the course it upgrades.');
    });
    return p;
  };

  function render() {
    document.querySelectorAll('[data-q]').forEach(i => { if (document.activeElement !== i) i.value = qty[i.dataset.q] || 0; i.closest('.crow').classList.toggle('on', !!qty[i.dataset.q]); });
    const ids = C.map(c => c.id).filter(id => qty[id]);
    const lines = $('#cart-lines');
    lines.textContent = '';
    if (!ids.length) { const p = document.createElement('p'); p.className = 'small'; p.textContent = 'Nothing added yet. Choose courses on the left.'; lines.append(p); }
    let total = 0;
    ids.forEach(id => {
      const c = by[id], sub = c.price * qty[id]; total += sub;
      const d = document.createElement('div'); d.className = 'cline';
      const t = document.createElement('span'); t.textContent = qty[id] + ' × ' + c.name + (c.del ? ' (' + (del[id] || 'Online') + ')' : '');
      const m = document.createElement('b'); m.textContent = money(sub);
      const x = document.createElement('button'); x.type = 'button'; x.className = 'cx'; x.textContent = '×'; x.setAttribute('aria-label', 'Remove ' + c.name); x.onclick = () => setQ(id, 0);
      d.append(t, m, x); lines.append(d);
    });
    $('#cart-total').textContent = money(total);
    const p = problems(), w = $('#cart-warn');
    w.hidden = !p.length; w.textContent = p.join(' ');
    const n = ids.reduce((s, id) => s + (by[id].g === 'addon' ? 0 : qty[id]), 0);
    const tab = $('#cart-count'); if (tab) tab.textContent = n ? n + ' seat' + (n > 1 ? 's' : '') + ' · ' + money(total) : '';
    const bar = $('#cartbar'); if (bar) bar.hidden = !ids.length;
    return total;
  }
  render();

  const form = $('#order-form');
  // logged in: fill in the buyer's details (never over something already typed)
  let me = null;
  const fill = () => { if (me) ['name', 'company', 'email', 'phone'].forEach(k => { const i = form.elements[k]; if (!i.value) i.value = me[k] || ''; }); };
  if (window.tkotAccount) window.tkotAccount.then(u => {
    me = u; if (!u) return; fill();
    const n = $('#order-acct'); n.textContent = 'Ordering as ' + u.name + '. This order will be listed under ';
    const a = document.createElement('a'); a.href = '/site/training-account.html'; a.textContent = 'My training'; n.append(a, '.');
  });
  form.addEventListener('change', e => { if (e.target.name === 'booking') $('#people-box').hidden = e.target.value === 'Myself'; });
  form.addEventListener('submit', async e => {
    e.preventDefault();
    const out = form.querySelector('.result');
    const show = (cls, t) => { out.className = 'result msg ' + cls; out.textContent = t; };
    const d = Object.fromEntries(new FormData(form).entries());
    const ids = C.map(c => c.id).filter(id => qty[id]);
    const miss = [];
    if (!ids.length) miss.push('at least one course');
    if (!(d.name || '').trim()) miss.push('your name');
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(d.email || '')) miss.push('a valid email');
    if (!/\d{7,}/.test((d.phone || '').replace(/\D/g, ''))) miss.push('a phone number');
    if (miss.length) { show('err', 'Please add ' + miss.join(', ') + '.'); return; }
    const p = problems(); if (p.length) { show('err', p.join(' ')); return; }
    const total = render();
    const msg = ['TRAINING ORDER (prices per person, CAD, before tax)']
      .concat(ids.map(id => { const c = by[id]; return qty[id] + ' x ' + c.name + (c.del ? ' [' + (del[id] || 'Online') + ']' : '') + ' @ ' + money(c.price) + ' = ' + money(c.price * qty[id]); }))
      .concat(['TOTAL: ' + money(total), '', 'Booking for: ' + d.booking, d.people ? 'Attending:\n' + d.people : '', d.dates ? 'Preferred dates: ' + d.dates : '', 'Payment: ' + d.pay])
      .filter(Boolean).join('\n');
    const btn = form.querySelector('button[type=submit]'); btn.disabled = true; btn.textContent = 'Sending…';
    try {
      const r = await fetch('/api/contact', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: d.name, company: d.company || '', phone: d.phone, email: d.email, department: 'Training order', message: msg, website: d.website || '', page: location.pathname }) });
      let j = {}; try { j = await r.json(); } catch (x) { }
      if (!r.ok) throw new Error(j.error || 'The order could not be sent (' + r.status + ').');
      Object.keys(qty).forEach(k => delete qty[k]); save(); form.reset(); fill(); $('#people-box').hidden = true; render();
      show('ok', 'Thank you, your order for ' + money(total) + ' (before tax) was sent. We will confirm your dates and email your invoice with an e-Transfer request within one business day.');
    } catch (err) {
      show('err', (err.message || 'The order could not be sent.') + ' You can also call 226-280-5733 or email DerekD@tkotrss.com.');
    } finally { btn.disabled = false; btn.textContent = 'Place order'; }
  });
})();
