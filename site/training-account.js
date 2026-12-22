/* TKOT Training account page: log in, sign up, forgotten password, and the list of the person's own orders */
(function () {
  const $ = s => document.querySelector(s);
  const views = [...document.querySelectorAll('[data-view]')];
  const titles = { login: 'Log in to TKOT Training', signup: 'Sign up for TKOT Training', forgot: 'Forgot your password?', reset: 'Choose a new password', account: 'My training' };
  let me = null, token = '';

  const post = async (path, body) => {
    const r = await fetch('/api/training/' + path, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    let j = {}; try { j = await r.json(); } catch (e) { }
    if (!r.ok) throw new Error(j.error || 'Something went wrong (' + r.status + '). Please try again or call 226-280-5733.');
    return j;
  };

  function show() {
    let v = location.hash.slice(1);
    if (v.startsWith('reset=')) { token = v.slice(6); history.replaceState(null, '', location.pathname + '#reset'); v = 'reset'; }
    if (v === 'reset' && !token) v = 'forgot';
    if (!['login', 'signup', 'forgot', 'reset'].includes(v)) v = 'login';
    if (me && v !== 'reset') v = 'account';
    views.forEach(x => { x.hidden = x.dataset.view !== v; });
    $('#acct-title').textContent = titles[v];
    $('#acct-tabs').hidden = v === 'account' || v === 'reset';
    $('#acct-tabs').style.display = $('#acct-tabs').hidden ? 'none' : '';
    document.querySelectorAll('#acct-tabs a').forEach(a => a.getAttribute('href') === '#' + v ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current'));
    if (v === 'account') account();
  }

  async function account() {
    $('#me-name').textContent = me.name;
    $('#me-info').textContent = [me.company, me.email, me.phone, me.kind === 'staff' ? (me.staff_ok ? 'TKOT / RSS staff' : 'TKOT / RSS staff: waiting for confirmation') : 'Client'].filter(Boolean).join(' · ');
    const box = $('#me-orders');
    const say = t => { const p = document.createElement('p'); p.className = 'small'; p.textContent = t; box.replaceChildren(p); };
    try {
      const r = await fetch('/api/training/orders', { credentials: 'same-origin' });
      if (!r.ok) throw 0;
      const { orders } = await r.json();
      if (!orders.length) return say('No orders yet. Orders you place while logged in are listed here.');
      box.replaceChildren(...orders.map(o => {
        const d = document.createElement('details'), s = document.createElement('summary'), p = document.createElement('p');
        const total = (o.message.match(/^TOTAL: (.+)$/m) || [])[1];
        s.textContent = String(o.created).slice(0, 10) + (o.title ? ' · ' + o.title : '') + (total ? ' · ' + total + (o.title ? '' : ' before tax') : '') + ' · ' + (o.status === 'handled' ? 'Processed' : 'Received');
        p.className = 'order'; p.textContent = o.message; d.append(s, p); d.style.padding = '8px 0'; return d;
      }));
    } catch (e) { say('Your orders could not be loaded. Please refresh the page.'); }
  }

  // after logging in: back to the order if courses are waiting in it, otherwise the account page
  const done = () => {
    let cart = '{}'; try { cart = sessionStorage.getItem('tkot-cart') || '{}'; } catch (e) { }
    if (cart !== '{}') location.href = '/site/training.html#order';
    else { history.replaceState(null, '', location.pathname); location.reload(); }
  };

  document.querySelectorAll('form[data-view]').forEach(form => form.addEventListener('submit', async e => {
    e.preventDefault();
    const v = form.dataset.view, out = form.querySelector('.result'), d = Object.fromEntries(new FormData(form).entries());
    const say = (cls, t) => { out.className = 'result msg ' + cls; out.textContent = t; };
    if ('confirm' in d && d.password !== d.confirm) return say('err', 'The two passwords are not the same.');
    delete d.confirm;
    if (v === 'reset') d.token = token;
    const b = form.querySelector('button[type=submit]'), label = b.textContent; b.disabled = true; b.textContent = 'One moment…';
    try {
      await post(v, d);
      if (v === 'forgot') { form.reset(); say('ok', 'If there is an account with that email, a link is on its way within one business day.'); }
      else return done();
    } catch (err) { say('err', err.message); }
    b.disabled = false; b.textContent = label;
  }));

  window.addEventListener('hashchange', show);
  show();
  window.tkotAccount.then(u => { me = u; show(); });
})();
