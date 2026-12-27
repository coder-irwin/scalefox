// SYNTHETIC test page script (27 Dec 2026, Phase B): REPLICA behaviour of OPPO's address form for
// add_address_checkout_saved.html / add_address_checkout_empty.html (offline tests only; made-up behaviour and words).
// '+ New address' opens the panel form; a 6-digit PIN fills City / State from a made-up table (999999: the PIN box's
// error); 'Save' checks the boxes (error under a box), then adds the address card OPPO-style
// ('<line2>, <line1>, <city>, <state>, <PIN>'). sessionStorage switches: 'book_full' (Save answered by a toast),
// 'new_active' (the new card becomes the chosen one). Records: 'panel_opened', 'saved', 'default_ticked', 'closed'.
(function () {
  const ss = sessionStorage, count = k => ss.setItem(k, String(+(ss.getItem(k) || 0) + 1));
  const PINS = {'110001': ['Central', 'Delhi'], '400001': ['Mumbai', 'Maharashtra']};
  const vis = e => !!e && e.getClientRects().length > 0;
  const panel = document.querySelector('.oe-panel');
  const forms = [...document.querySelectorAll('.address-detail')];
  const err = (f, n, words) => { const e = f.querySelector('input[name="' + n + '"]').parentElement.querySelector('.oe-input__error');
    e.textContent = words || ''; e.style.display = words ? '' : 'none'; };
  const toast = words => { const d = document.createElement('div'); d.className = 'oe-toast'; d.textContent = words;
    document.body.appendChild(d); setTimeout(() => d.remove(), 4000); };
  const addBtn = document.querySelector('.add-new-address');
  if (addBtn) addBtn.addEventListener('click', () => { count('panel_opened'); panel.style.display = '';
    panel.querySelectorAll('input:not([type=checkbox])').forEach(i => { i.value = ''; }); });
  if (panel) panel.querySelector('.oe-panel__header [aria-label=Close]').addEventListener('click', () => {
    count('closed'); panel.style.display = 'none'; });
  const listEl = () => document.querySelector('.shipping-address .address-list');
  const choose = item => { document.querySelectorAll('.shipping-address .address-list-item').forEach(x => {
      x.classList.remove('active'); x.querySelector('.select-action').setAttribute('aria-pressed', 'false'); });
    item.classList.add('active'); item.querySelector('.select-action').setAttribute('aria-pressed', 'true'); };
  document.addEventListener('click', ev => { const b = ev.target.closest('.shipping-address .select-action');
    if (b) choose(b.closest('.address-list-item')); });
  for (const f of forms) {
    const box = n => f.querySelector('input[name="' + n + '"]');
    box('postal-code').addEventListener('input', () => {
      const p = box('postal-code').value.trim();
      if (p.length < 6) return;
      const hit = PINS[p];
      box('address-level2').value = hit ? hit[0] : ''; box('address-level1').value = hit ? hit[1] : '';
      err(f, 'postal-code', hit ? '' : 'Test store: this PIN code is not served');
    });
    f.querySelector('button').addEventListener('click', () => {
      let bad = false;
      if (box('name').value.trim().length < 2) { err(f, 'name', 'Test store: enter the full name'); bad = true; } else err(f, 'name', '');
      if (!/^[6-9]\d{9}$/.test(box('tel').value)) { err(f, 'tel', 'Test store: enter a valid phone number'); bad = true; } else err(f, 'tel', '');
      if (box('address-line1').value.trim().length < 3) { err(f, 'address-line1', 'Test store: enter the street address'); bad = true; }
      if (!box('address-level2').value) bad = true;
      if (bad) return;
      if (ss.getItem('book_full')) { toast('Test store: the address book is full (at most 10 addresses)'); return; }
      if (f.querySelector('input[type=checkbox]').checked) count('default_ticked');
      count('saved');
      const n = +ss.getItem('saved');
      const html = '<div class="address-list-item"><button class="select-action" type="button" aria-pressed="false"></button>'
        + '<div class="info"><p class="name"></p><span class="tag"></span></div><p class="location"></p><p class="tel"></p></div>';
      let list = listEl();
      if (!list) {   // the inline form (no saved address) turns into the saved list
        const w = document.querySelector('.address-wrapper');
        w.innerHTML = '<div class="shipping-address"><div class="address-header"><div class="title" role="heading" aria-level="2">'
          + 'Shipping Address</div><button class="add-new-address" type="button">+ New address</button></div>'
          + '<div class="address-list column"></div></div>';
        list = listEl();
      }
      list.insertAdjacentHTML('beforeend', html);
      const item = list.lastElementChild;
      item.querySelector('.name').textContent = box('name').value.trim();
      item.querySelector('.location').textContent = [box('address-line2').value.trim(), box('address-line1').value.trim(),
        box('address-level2').value, box('address-level1').value, box('postal-code').value].filter(Boolean).join(', ');
      item.querySelector('.tel').textContent = '+91 ' + box('tel').value;
      item.dataset.n = String(n);
      if (ss.getItem('new_active') || list.children.length === 1) choose(item);
      if (panel) panel.style.display = 'none';
    });
  }
})();
