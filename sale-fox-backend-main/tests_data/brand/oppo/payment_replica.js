// SYNTHETIC test page script: REPLICA behaviour for payment_page.html (offline tests only; the markup is hand-written,
// only the structure payment_systems.brand_pay_pages.OppoPaymentPage reads, all values made up). What it does when
// pressed: one accordion section open at a time, a bank tile marked 'active' when pressed, the 'Additional Bank' list
// opening under its box, 'Pay now' going to the bank. Assumed: the box showing the chosen additional bank, the UPI ID
// suggestions closing on Escape, the page after 'Pay now' with a UPI ID or a card ('card_declined': back on this page
// with a 'Payment failed' note). Every control reacts only to a REAL (trusted) click.
(function () {
  const ss = sessionStorage;
  const count = k => ss.setItem(k, String(+(ss.getItem(k) || 0) + 1));
  const trusted = ev => { if (!ev.isTrusted) { count('untrusted'); return false; } return true; };
  document.addEventListener('input', ev => {
    const t = JSON.parse(ss.getItem('typed') || '[]');
    t.push([ev.target.getAttribute('placeholder') || ev.target.name || ev.target.tagName, ev.target.value]);
    ss.setItem('typed', JSON.stringify(t));
  }, true);
  const items = [...document.querySelectorAll('.payment-method__list .method-item')];
  for (const m of items) {
    const head = m.querySelector(':scope > .header');
    head.addEventListener('click', ev => {
      if (!trusted(ev)) return;
      for (const o of items) {
        const on = o === m;
        o.querySelector(':scope > .header').setAttribute('aria-expanded', String(on));
        o.querySelector(':scope > .content').style.display = on ? '' : 'none';
      }
    });
  }
  const nb = document.querySelector('.pay-net-bank');
  const tiles = [...nb.querySelectorAll('.bank-list__item')];
  const nbBox = nb.querySelector('.oe-select input[role=combobox]');
  const nbDrop = nb.querySelector('.oe-select__dropdown');
  for (const t of tiles) t.addEventListener('click', ev => {
    if (!trusted(ev)) return;
    tiles.forEach(x => x.classList.remove('active')); t.classList.add('active'); nbBox.value = '';
  });
  nbBox.addEventListener('click', ev => { if (!trusted(ev)) return; nbDrop.style.display = nbDrop.style.display === 'none' ? '' : 'none'; });
  for (const li of nbDrop.querySelectorAll('li[role=option]')) li.addEventListener('click', ev => {
    if (!trusted(ev)) return;
    nbDrop.querySelectorAll('li').forEach(x => x.setAttribute('aria-selected', 'false'));
    li.setAttribute('aria-selected', 'true'); nbBox.value = li.textContent.trim(); nbDrop.style.display = 'none';
    tiles.forEach(x => x.classList.remove('active'));
  });
  const upi = document.querySelector('.pay-upi');
  const vpa = upi.querySelector('input[placeholder="username@bank"]');
  const upiDrop = upi.querySelector('.oe-select__dropdown');
  vpa.addEventListener('focus', () => { upiDrop.style.display = ''; });
  vpa.addEventListener('keydown', ev => { if (ev.key === 'Escape') upiDrop.style.display = 'none'; });
  for (const li of upiDrop.querySelectorAll('li[role=option]')) li.addEventListener('click', ev => {
    if (!trusted(ev)) return;
    vpa.value = vpa.value.split('@')[0] + li.textContent.trim(); upiDrop.style.display = 'none'; count('suggestion');
  });
  if (/[?&]failed=1/.test(location.search)) setTimeout(() => {
    const d = document.createElement('div'); d.className = 'pay-result'; d.textContent = 'Payment failed. Your bank declined the transaction.';
    document.body.prepend(d); }, 50);
  const toast = words => { const d = document.createElement('div'); d.className = 'oe-toast'; d.setAttribute('role', 'status');
    d.textContent = words; document.body.appendChild(d); };
  for (const m of items) {
    const btn = m.querySelector('.payment-bar button');
    if (!btn) continue;
    btn.addEventListener('click', ev => {
      if (!trusted(ev)) return;
      const name = m.querySelector('.header .label span').textContent.trim();
      count('paynow');
      if (name === 'UPI') {
        ss.setItem('pay', 'UPI ' + vpa.value);
        if (ss.getItem('refuse_vpa')) { toast('Please enter a valid VPA'); return; }
        setTimeout(() => { location.href = '/upi_wait.html?vpa=' + encodeURIComponent(vpa.value); }, 100);
      } else if (name === 'Net Banking') {
        const t = nb.querySelector('.bank-list__item.active .label');
        const bank = t ? t.textContent.trim() : nbBox.value;
        ss.setItem('pay', 'NB ' + bank);
        setTimeout(() => { location.href = '/bank_login.html?bank=' + encodeURIComponent(bank); }, 100);
      } else if (name === 'Credit/Debit Card') {
        const v = a => (m.querySelector('.pay-card input[autocomplete="' + a + '"]') || {}).value || '';
        ss.setItem('pay', 'CARD');
        if (v('cc-number').replace(/\D/g, '').length < 12 || v('cc-exp').length < 4 || v('cc-csc').length < 3) {
          toast('Please enter valid card details'); return;
        }
        // REPLICA: the bank's 3-D Secure page (OPPO's own after-'Pay now' page with a card was NOT seen)
        setTimeout(() => { location.href = ss.getItem('card_declined') ? '/in/payment?ref=replica&failed=1'
                                                                       : '/bank_otp.html'; }, 100);
      } else {
        ss.setItem('pay', name);
      }
    });
  }
})();
