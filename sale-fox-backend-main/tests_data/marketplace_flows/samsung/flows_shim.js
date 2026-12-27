/* SYNTHETIC REPLICA script for test_market_flows_samsung.py (27 Dec 2026). Loaded after the shared Samsung test
   script (test_brand_samsung.SHIM + test_brand_orders.EXTRA_SHIM). Each behaviour is switched on by a sessionStorage
   key the test sets, so it survives the page changes of one checkout. All words and values are made up; where the real
   store's wording is not known the text is marked REPLICA (invented). Listeners here sit on `window` in the capture
   phase, so they run before the shared script's document listeners and can hold a press back. */
(function () {
  const S = k => sessionStorage.getItem(k);
  const txt = e => (e ? (e.innerText || e.textContent || '') : '').replace(/\s+/g, ' ').trim();
  const step = () => ((location.search.match(/step=CHECKOUT_STEP_([A-Z_]+)/) || [])[1] || '');
  const field = n => { const all = [...document.querySelectorAll('[name="' + n + '"]')]
      .filter(e => !e.disabled && e.getAttribute('aria-disabled') !== 'true');
    return all.find(e => e.getClientRects().length) || all[0] || null; };
  const fieldError = (n, words) => { const f = field(n); if (!f) return;
    const box = f.closest('mat-form-field') || f.parentNode; if (box.querySelector('mat-error.sf-err')) return;
    const e = document.createElement('mat-error'); e.className = 'sf-err'; e.textContent = words; box.appendChild(e); };
  const savedChosen = () => (window.savedChosen ? window.savedChosen() : '');
  const qs = new URLSearchParams(location.search);

  // 1. sf_saved_text: the account's saved address is written differently (case / punctuation / order)
  if (S('sf_saved_text') && qs.get('signed') === 'saved') {
    const c = document.querySelector('.address-box .address-content');
    if (c) c.innerHTML = '<span>' + S('sf_saved_text') + '</span>';
  }
  // 2. signed-in New address: Samsung presets 'Save Shipping Address' (seen 23 Dec on the no-address account)
  document.addEventListener('change', ev => {
    if (ev.target.name === 'addressOptionShipping' && ev.target.value === 'NEW_ADDRESS') {
      const b = field('saveInAddressBook'); if (b) b.checked = true; }
  }, true);
  if (qs.get('signed') === 'newgst') {   // signed in, no saved address, GSTIN form on the page
    [['firstName', 'TEST'], ['lastName', 'BUYER'], ['phone', '9000000051']].forEach(([n, v]) => {
      const f = document.querySelector('form.shipping-form-v2 [name="' + n + '"]'); if (f) f.value = v; });
    const b = document.querySelector('form.shipping-form-v2 [name=saveInAddressBook]'); if (b) b.checked = true;
  }
  // 3. sf_pin_refused=<PIN>: REPLICA words under Pincode for a PIN Samsung does not deliver to (City / State stay empty)
  document.addEventListener('input', ev => {
    if (ev.target.name !== 'postalCode' || !S('sf_pin_refused')) return;
    if (ev.target.value === S('sf_pin_refused'))
      setTimeout(() => fieldError('postalCode', 'Sorry, we do not deliver to this pincode yet.'), 0);
  }, true);
  const continueBtn = t => { const b = t.closest('button'); return b && /^continue to delivery options$/i.test(txt(b)) ? b : null; };
  window.addEventListener('click', ev => {
    const b = continueBtn(ev.target); if (!b || b.disabled) return;
    const box = field('saveInAddressBook');
    sessionStorage.setItem('sf_save_address', box ? String(!!box.checked) : 'none');   // state at the press
    if (savedChosen()) { sessionStorage.setItem('sf_used_saved', savedChosen()); return; }
    sessionStorage.setItem('sf_new_address_pressed', String(+(S('sf_new_address_pressed') || 0) + 1));
    // 4. sf_reject_street=<words>: Samsung's form refuses the typed street line after the press (REPLICA words)
    if (S('sf_reject_street')) { ev.stopPropagation(); ev.preventDefault(); fieldError('line2', S('sf_reject_street')); return; }
    // 5. sf_book_full=<words>: the account's address book is full; Samsung answers with a toast (REPLICA words/place)
    if (S('sf_book_full')) { ev.stopPropagation(); ev.preventDefault();
      if (!document.querySelector('.sf-toast')) { const d = document.createElement('div');
        d.className = 'toast-container sf-toast'; d.setAttribute('role', 'alert');
        d.style.cssText = 'position:fixed;bottom:20px;left:20px;width:520px;background:#222;color:#fff;padding:12px';
        d.textContent = S('sf_book_full'); document.body.appendChild(d); }
      return; }
  }, true);
  // 6. sf_signed_out=payment: the session ended between Delivery Options and Payment: Samsung shows its sign-in page
  window.addEventListener('click', ev => {
    const b = ev.target.closest('button'); if (!b || !/^continue to payment$/i.test(txt(b))) return;
    if (S('sf_signed_out') === 'payment') { ev.stopPropagation(); ev.preventDefault(); location.href = '/in/guestlogin/checkout'; }
  }, true);
  // 7. sf_price=<₹ text>: the total on the payment step is not the price the order was searched at
  if (S('sf_price') && step() === 'PAYMENT') {
    const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n = w.nextNode(); n; n = w.nextNode()) if (/₹\s?12999\.00/.test(n.nodeValue)) n.nodeValue = n.nodeValue.replace(/₹\s?12999\.00/, S('sf_price'));
  }
  // 8. card panel checks (REPLICA words): an expiry in the past, a card network Samsung does not take (15-digit 3xxx)
  const cardCheck = () => {
    const p = [...document.querySelectorAll('mat-expansion-panel[data-index]')].find(x =>
      (x.querySelector('mat-expansion-panel-header') || {getAttribute: () => ''}).getAttribute('aria-expanded') === 'true');
    if (!p) return; p.querySelectorAll('mat-error.sf-card').forEach(e => e.remove());
    const v = n => (p.querySelector('input[formcontrolname=' + n + ']') || {}).value || '';
    const add = (n, words) => { const f = p.querySelector('input[formcontrolname=' + n + ']'); if (!f) return;
      const e = document.createElement('mat-error'); e.className = 'sf-card'; e.textContent = words;
      (f.closest('mat-form-field') || f.parentNode).appendChild(e); };
    const ex = v('cardExpiry').replace(/\D/g, '');
    if (ex.length === 4 && (+ex.slice(2) * 100 + +ex.slice(0, 2)) < 2612) add('cardExpiry', 'Card has expired. Please check the expiry date.');
    const num = v('cardNumber').replace(/\D/g, '');
    if (/^3[47]\d{13}$/.test(num)) add('cardNumber', 'This card type is not supported. Please use a Visa, Mastercard or RuPay card.');
  };
  document.addEventListener('input', () => setTimeout(cardCheck, 0), true);
  // 9. sf_cvv_wrong: the card Pay comes back from the gateway refused for the CVV (the shared script's 'pay_fails'
  //    banner, its words replaced with a CVV reason on one line - REPLICA words)
  if (S('sf_cvv_wrong')) sessionStorage.setItem('pay_fails', '1');
  new MutationObserver(() => {
    const m = document.querySelector('.payment-error-banner');
    if (m && S('sf_cvv_wrong') && !m.dataset.sf) { m.dataset.sf = '1';
      m.innerText = 'Your payment has failed! The CVV entered is incorrect. If any money is deducted, it will be refunded within 7-10 business days'; }
  }).observe(document.documentElement, {childList: true, subtree: true});
})();
