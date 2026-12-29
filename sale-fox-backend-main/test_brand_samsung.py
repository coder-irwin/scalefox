"""19 Dec 2026: Samsung India brand-store adapter on SYNTHETIC pages (tests_data/brand/samsung, rewritten 27 Dec 2026).

The pages are small hand-written HTML holding only the DOM the adapter reads (built from the structure of the guest pages
seen on 18-23 Dec 2026), with made-up values and no scripts; a local http.server serves them and adds a small test
script (SHIM below) that copies what the live store did when clicked (tick moves, 'No, thanks' gets selected, 'Buy now'
raises the cart count or shows "Please choose an option", 'Buy One More' adds a line, the bin asks "Remove item?",
'Continue to checkout' opens the login-or-guest page). Headless Chrome cannot reach any other host. Nothing is paid."""
import functools
import json
import http.server
import os
import sys
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402
from brand_checkout import adapter_for  # noqa: E402
from brand_checkout.base import (NEEDS_ACCOUNT, OK, PAGE_CHANGED, STORE_REFUSED, UNSUPPORTED, FAILED,  # noqa: E402
                                 FINAL_STEP, AWAITING_PAYMENT,
                                 run_checkout)
from brand_checkout.samsung import SamsungAdapter  # noqa: E402

PAGES = HERE / "tests_data" / "brand" / "samsung"
# made-up guest values
CONTACT = {"name": "Testraj Singh", "email": "guest@example.invalid", "mobile": "9000000001"}
ADDRESS = {"house": "Second Floor, AB-12C, Village Samplepur", "area": "Samplepur Road, Testapuri", "city": "New Delhi",
           "state": "Delhi", "pincode": "110001"}

SHIM = r"""
(function(){
  window.__clicks = []; window.__accepted = false; window.__forbidden = [];
  // 23 Dec 2026 signed-in step 1 (checkout_signed_in_*.html, seen live on profiles 1-3): 'Saved address' + a saved
  // address chosen = nothing to type; ?signed=new pre-fills the contact like the account does (masked values) and ticks
  // 'Save Shipping Address' (Samsung's preset); 'New address' enables the shipping form; ?two=1 puts a second saved
  // address (another PIN) first and chosen, as Samsung presets the first one
  window.savedChosen = () => { const s = document.querySelector('input[name=addressOptionShipping][value=SAVED_ADDRESS]');
    const a = [...document.querySelectorAll('.address-box mat-radio-button input[type=radio]')].find(i => i.checked);
    return s && s.checked && !s.disabled && a ? a.value : ''; };
  const savedChosen = window.savedChosen;
  const qs = new URLSearchParams(location.search), signed = qs.get('signed');
  const shipField = n => document.querySelector('form.shipping-form-v2 [name="' + n + '"]');
  if (signed === 'new') {
    [['firstName', 'TEST'], ['lastName', 'BUYER'], ['phone', '9000000051']].forEach(([n, v]) => { const f = shipField(n); if (f) f.value = v; });
    const sv = shipField('saveInAddressBook'); if (sv) sv.checked = true;
  }
  if (signed === 'saved' && qs.get('two')) {
    const item = document.querySelector('.address-box').closest('.address-item-spacing'), c = item.cloneNode(true);
    const i = c.querySelector('input[type=radio]'); i.value = '1002'; i.id = 'other-address';
    c.querySelector('label').setAttribute('for', 'other-address');
    c.querySelector('.address-content').innerHTML = '<span> OTHER PERSON, 1st Floor, B-2, Sector 5, Testnagar Delhi - 110002 </span>' +
      '<span> other@example.invalid, 9000000009 </span>';
    item.before(c); i.checked = true;
  }
  const SHOWN = ['firstName', 'lastName', 'phone', 'phoneNumber2', 'email', 'postalCode', 'line1', 'floor', 'line2', 'town',
                 'regionIso', 'landmark', 'checkoutAddressType', 'saveInAddressBook'];
  document.addEventListener('change', ev => {
    const t = ev.target; if (t.name !== 'addressOptionShipping') return;
    window.__addressOption = t.value; sessionStorage.setItem('addressOption', t.value);
    if (t.value !== 'NEW_ADDRESS') return;
    document.querySelectorAll('form.shipping-form-v2 [name]').forEach(e => {
      if (!SHOWN.includes(e.getAttribute('name'))) return;
      if (e.tagName === 'MAT-SELECT') e.setAttribute('aria-disabled', 'false'); else e.disabled = false;
      const h = e.closest('[hidden]'); if (h) h.removeAttribute('hidden'); });
  }, true);
  const txt = e => (e ? (e.innerText || e.textContent || '') : '').replace(/\s+/g, ' ').trim();
  const setCount = n => document.querySelectorAll('.gnb-cart-count').forEach(g => {
      g.innerHTML = '<span class="hidden">Number of Products : </span>' + n; g.style.display = ''; });
  // ?late=<ms>|never : the cart lines are drawn but the order summary ('Continue to checkout') and the
  // 'You have N item(s)' header come later (app run 19 Dec 00:47, background window: open_cart read '1 line(s)', then
  // start_checkout found no button)
  const late = new URLSearchParams(location.search).get('late');
  if (late) {
    const held = [...document.querySelectorAll('button')].filter(b => /continue to checkout/i.test(b.textContent))
                   .map(b => [b, b.parentNode, b.nextSibling]);
    held.forEach(([b]) => b.remove());
    const heads = [...document.querySelectorAll('p.item-count')].map(h => [h, h.textContent]);
    heads.forEach(([h]) => { h.textContent = ''; });
    if (late !== 'never') setTimeout(() => { held.forEach(([b, p, n]) => p.insertBefore(b, n));
                                             heads.forEach(([h, t]) => { h.textContent = t; }); }, +late);
  }
  // like Samsung: 'Continue to delivery options' is disabled until the required fields are filled
  window.__validate = () => {
    const val = n => { const all = [...document.querySelectorAll('[name="' + n + '"]')]
                         .filter(e => !e.disabled && e.getAttribute('aria-disabled') !== 'true');
                       const f = all.find(e => e.getClientRects().length) || all[0];
                       return !f ? '' : (f.tagName === 'MAT-SELECT' ? txt(f) : f.value); };
    if (savedChosen()) { document.querySelectorAll('button').forEach(b => {
      if (/continue to delivery options/i.test(b.textContent)) b.disabled = false; }); return; }
    let ok = ['firstName', 'lastName', 'phone', 'email', 'postalCode', 'line1', 'line2', 'town', 'regionIso', 'floor']
                 .every(n => val(n) && !/select a floor/i.test(val(n)));
    const gb = document.querySelector('input[name=businessAddress]');
    if (gb && gb.checked) ok = ok && ['companyTaxNumber', 'companyName'].every(n => val(n)) &&
        ['firstName', 'lastName', 'phone', 'email'].every(n => (after(n) || {}).value);
    document.querySelectorAll('button').forEach(b => { if (/continue to delivery options/i.test(b.textContent)) b.disabled = !ok; });
  };
  document.addEventListener('input', () => setTimeout(window.__validate, 0), true);
  document.addEventListener('input', ev => {          // the PIN fills the read-only City / State (seen for 110001)
    const t = ev.target; if (t.name !== 'postalCode') return;
    const m = {'110001': ['New Delhi', 'Delhi']}[t.value];
    const set = (n, v) => { const f = [...document.querySelectorAll('[name="' + n + '"]')].find(e => !e.disabled); if (f) f.value = v; };
    set('town', m ? m[0] : ''); set('regionIso', m ? m[1] : '');
  }, true);
  // GSTIN (seen 19 Dec): ticking 'Need a GSTIN Invoice' unticks 'Same as delivery address' and selects Work;
  // choosing the registry match fills the business name; the billing copy of each field follows the GST Number box
  const after = (n) => { const g = document.querySelector('input[name=companyTaxNumber]');
    return [...document.querySelectorAll('[name="' + n + '"]')].find(e => !e.disabled && g &&
             (g.compareDocumentPosition(e) & Node.DOCUMENT_POSITION_FOLLOWING)); };
  document.addEventListener('change', ev => {
    const t = ev.target; if (t.name !== 'sameAsShipping' || !t.checked) return;
    const g = document.querySelector('input[name=businessAddress]'); if (g) g.checked = false; setTimeout(window.__validate, 0);
  }, true);
  document.addEventListener('change', ev => {
    const t = ev.target; if (t.name !== 'businessAddress') return;
    window.__gstTicked = t.checked;
    if (t.checked) { const s = document.querySelector('input[name=sameAsShipping]'); if (s) s.checked = false;
      document.querySelectorAll('input[name=checkoutAddressType]').forEach(r => { r.checked = r.value === 'in_work'; }); }
    setTimeout(window.__validate, 0);
  }, true);
  document.addEventListener('click', ev => {
    const o = ev.target.closest('mat-option.in-address-gst-search'); if (!o) return;
    const gst = (document.querySelector('input[name=companyTaxNumber]') || {}).value || '';
    if (gst !== '07AAACT0000A1ZH') return;
    document.querySelector('input[name=companyName]').value = 'EXAMPLE TRADENET PRIVATE LIMITED';
    [['line1', 'AB-12C,SECOND FLOOR,'], ['line2', 'VILLAGE SAMPLEPUR,New Delhi'], ['town', 'New Delhi'],
     ['regionIso', 'Delhi'], ['postalCode', '110001']].forEach(([n, v]) => { const e = after(n); if (e) e.value = v; });
    o.remove(); setTimeout(window.__validate, 0);
  }, true);
  // step-1 'Edit' on Delivery / Payment goes back to the address step, which keeps what was typed
  document.addEventListener('click', ev => {
    const e = ev.target.closest('a.actions__edit'); if (!e) return; ev.preventDefault();
    location.href = '/in/checkout/one?step=CHECKOUT_STEP_CONTACT_INFO&gstform=1';
  }, true);
  // 27 Dec 2026 (fix FA-4): like Samsung, the '1. Contact Details' summary on Delivery / Payment shows the address that
  // was chosen or typed on step 1 (the pages' own text is only the fallback when no step 1 ran in this tab); the final-
  // page address check (review_guard) now reads this block
  if (/CHECKOUT_STEP_(DELIVERY|PAYMENT)/.test(location.search) && sessionStorage.getItem('summary')) {
    const h = [...document.querySelectorAll('h2')].find(x => /^\s*1\.\s*Contact Details\s*$/i.test(x.textContent || ''));
    const p = h && h.nextElementSibling;
    if (p && p.tagName === 'P') p.textContent = sessionStorage.getItem('summary');
  }
  if (/CHECKOUT_STEP_CONTACT_INFO/.test(location.search) && sessionStorage.getItem('typed')) {
    const typed = JSON.parse(sessionStorage.getItem('typed'));
    Object.entries(typed).forEach(([n, v]) => { const f = [...document.querySelectorAll('[name="' + n + '"]')]
      .find(e => !e.disabled && e.getAttribute('aria-disabled') !== 'true'); if (!f || n === 'type') return;
      if (f.tagName === 'MAT-SELECT') f.textContent = v; else f.value = v; });
    setTimeout(() => window.__validate && window.__validate(), 0);
  }
  // a payment panel's contents load when it is opened: copy them from that panel's own page
  const PANEL_PAGES = {'UPI': 'checkout_payment_upi.html', 'Net Banking': 'checkout_payment_netbanking.html',
                       'Credit Card': 'checkout_payment_credit_card.html', 'Debit Card': 'checkout_payment_debit_card.html'};
  window.__loadPanel = (p) => { const title = txt(p.querySelector('.payment-title')); const page = PANEL_PAGES[title];
    const body = p.querySelector('.mat-expansion-panel-body'); if (!page || !body || txt(body)) return;
    fetch('/' + page).then(r => r.text()).then(h => { const doc = new DOMParser().parseFromString(h, 'text/html');
      const src = [...doc.querySelectorAll('mat-expansion-panel[data-index]')].find(x => txt(x.querySelector('.payment-title')) === title);
      if (src) body.innerHTML = src.querySelector('.mat-expansion-panel-body').innerHTML; }); };
  // REPLICA of the step after 'Place Order' (not seen live yet): the UPI choice enables the button; pressing it with
  // 'Scan QR and Pay' draws a QR (img data: or canvas), the amount, a timer and an order number in the URL + page
  document.addEventListener('change', ev => {
    const p = ev.target.closest('mat-expansion-panel'); if (!p || ev.target.type !== 'radio') return;
    p.querySelectorAll('.mat-expansion-panel-body button').forEach(b => { if (/place order/i.test(b.textContent)) {
      b.disabled = false; b.classList.remove('disabled'); } });
  }, true);
  document.addEventListener('click', ev => {
    const b = ev.target.closest('button'); if (!b || !/^\s*place order\s*$/i.test(b.textContent)) return;
    if (b.disabled) return;
    window.__placed = (window.__placed || 0) + 1;
    const p = b.closest('mat-expansion-panel');
    const chosen = [...p.querySelectorAll('mat-radio-button')].find(x => (x.querySelector('input') || {}).checked);
    if (!chosen || /upi id/i.test(chosen.textContent)) { window.__forbidden.push('Place Order with ' + txt(chosen)); return; }
    const box = document.createElement('div'); box.className = 'upi-qr-box';
    if (sessionStorage.getItem('qr') === 'canvas') {
      box.innerHTML = '<canvas class="qr-canvas" width="220" height="220"></canvas>';
      setTimeout(() => { const c = box.querySelector('canvas').getContext('2d'); c.fillStyle = '#000'; c.fillRect(20, 20, 60, 60); }, 0);
    } else {
      box.innerHTML = '<img alt="Scan QR to pay" width="220" height="220" src="data:image/png;base64,' +
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==">';
    }
    box.innerHTML += sessionStorage.getItem('qr_text') || '<p>Pay ₹12999.00</p><p>QR expires in 04:59</p><p>Order No: IN2612190001234</p>';
    setTimeout(() => { document.body.prepend(box);
      history.replaceState(null, '', location.pathname + location.search + '&orderCode=IN2612190001234'); }, 300);
  }, true);
  const count = () => { const g = document.querySelector('.gnb-cart-count'); const m = g && txt(g).match(/(\d+)\s*$/);
                        return m ? +m[1] : 0; };
  document.addEventListener('click', function(ev){
    const t = ev.target;
    const rec = t.closest('a,button,label'); if (rec) window.__clicks.push(txt(rec).slice(0, 60));
    if (t.closest('.cookie-bar__close')) { document.querySelector('.cookie-bar').style.display = 'none'; return; }
    if (t.closest('.cookie-bar__manage a')) { window.__accepted = true; ev.preventDefault(); return; }
    if (t.closest('.js-tradein-btn') || t.closest('.hubble-product__options-payment')
        || /login via samsung|^accept$|\bpay\b/i.test(txt(rec))) {
      window.__forbidden.push(txt(rec)); ev.preventDefault(); return; }
    // --- guest checkout pages (seen live 19 Dec ~10:10) ---
    if (rec && /^guest checkout$/i.test(txt(rec))) {
      location.href = '/in/checkout/one?step=CHECKOUT_STEP_CONTACT_INFO'; ev.preventDefault(); return; }
    const fsel = t.closest('mat-select[name=floor]');
    if (fsel) { if (fsel.getAttribute('aria-disabled') === 'true') return;
      document.querySelectorAll('.test-overlay').forEach(o => o.remove());
      const ov = document.createElement('div'); ov.className = 'test-overlay cdk-overlay-container';
      ov.innerHTML = ['Select a Floor', 'Ground Floor', '1st Floor', '2nd Floor', '3rd Floor', '4th Floor']
                       .map(x => '<mat-option>' + x + '</mat-option>').join('');
      ov.__sel = fsel; document.body.appendChild(ov); return; }
    const opt = t.closest('.test-overlay mat-option');
    if (opt) { const ov = opt.closest('.test-overlay'); ov.__sel.textContent = txt(opt); ov.remove(); window.__validate(); return; }
    const head = t.closest('mat-expansion-panel[data-index] mat-expansion-panel-header');
    if (head) { const open = head.getAttribute('aria-expanded') === 'true';
                head.setAttribute('aria-expanded', open ? 'false' : 'true');
                if (!open) { sessionStorage.setItem('panel', txt(head.querySelector('.payment-title')));
                             window.__loadPanel(head.closest('mat-expansion-panel')); }
                return; }
    if (rec && /^continue to delivery options$/i.test(txt(rec))) {
      const sv = savedChosen();
      if (sv) { sessionStorage.setItem('typed', JSON.stringify({saved: sv}));
                const chosen = [...document.querySelectorAll('.address-box mat-radio-button input[type=radio]')].find(i => i.checked);
                const box = chosen && chosen.closest('mat-radio-button').querySelector('.address-content');
                if (box) sessionStorage.setItem('summary', txt(box));
                location.href = '/in/checkout/one?step=CHECKOUT_STEP_DELIVERY'; return; }
      const val = n => { const all = [...document.querySelectorAll('[name="' + n + '"]')]
                           .filter(e => !e.disabled && e.getAttribute('aria-disabled') !== 'true');
                         const f = all.find(e => e.getClientRects().length) || all[0];
                         return !f ? '' : (f.tagName === 'MAT-SELECT' ? txt(f) : f.value); };
      const need = ['firstName', 'lastName', 'phone', 'email', 'postalCode', 'line1', 'line2', 'town', 'regionIso', 'floor'];
      const typed = {}; need.concat(['landmark']).forEach(n => { typed[n] = val(n); });
      typed.type = (document.querySelector('input[name=checkoutAddressType]:checked') || {}).value || '';
      window.__missing = need.filter(n => !typed[n] || /select a floor/i.test(typed[n]));
      if (window.__missing.length) return;
      sessionStorage.setItem('typed', JSON.stringify(typed));
      sessionStorage.setItem('summary', [typed.firstName + ' ' + typed.lastName, typed.floor, typed.line1, typed.line2,
                                         typed.town + ' ' + typed.postalCode].filter(Boolean).join(', '));
      const gb = document.querySelector('input[name=businessAddress]');
      if (gb && gb.checked) sessionStorage.setItem('gst', JSON.stringify({gst: val('companyTaxNumber'), name: val('companyName'),
        billing: ['firstName', 'lastName', 'phone', 'email'].map(n => (after(n) || {}).value)}));
      location.href = '/in/checkout/one?step=CHECKOUT_STEP_DELIVERY' + (gb && gb.checked ? '&gst=1' : ''); return; }
    if (rec && /^continue to payment$/i.test(txt(rec))) {
      location.href = '/in/checkout/one?step=CHECKOUT_STEP_PAYMENT' + (/gst=1/.test(location.search) ? '&gst=1' : ''); return; }
    const lab = t.closest('.hubble-pd-radio label');
    if (lab) {
      const w = lab.closest('.hubble-pd-radio'), sec = lab.closest('.hubble-product__options');
      sec.querySelectorAll('.hubble-pd-radio').forEach(x => { if (x.closest('.hubble-product__options-payment')) return;
        x.classList.remove('is-checked'); const l = x.querySelector('label');
        if (l && l.hasAttribute('aria-select')) l.setAttribute('aria-select', 'false'); });
      w.classList.add('is-checked'); if (lab.hasAttribute('aria-select')) lab.setAttribute('aria-select', 'true');
      const m = sec.querySelector('.js-select-msg'); if (m) m.style.display = 'none';
      const cta = document.querySelector('a.add-to-cart-btn');
      if (cta && !sec.classList.contains('s-option-care')) cta.setAttribute('data-modelcode', 'SM-TEST-' + txt(w).split(' ')[0]);
      ev.preventDefault(); return;
    }
    const no = t.closest('a.js-no-tradein');
    if (no) { no.classList.add('is-selected'); const m = no.closest('.hubble-product__options').querySelector('.js-select-msg');
              if (m) m.style.display = 'none'; ev.preventDefault(); return; }
    const cta = t.closest('a.add-to-cart-btn, a.price-bar-cart-btn');
    if (cta) {
      ev.preventDefault();
      if (/stock alert/i.test(txt(cta))) { window.__stock_alert = true; return; }
      const trade = document.querySelector('.s-option-trade'), care = document.querySelector('.s-option-care');
      const tradeOk = !trade || !!trade.querySelector('a.js-no-tradein.is-selected');
      const careOk = !care || !!care.querySelector('.js-smc-none.is-checked');
      if (!tradeOk) trade.querySelector('.js-select-msg').style.display = 'block';
      if (!careOk) care.querySelector('.js-select-msg').style.display = 'block';
      if (tradeOk && careOk) { setCount(count() + 1); window.__added = (window.__added || 0) + 1; }
      return;
    }
    const rm = t.closest('button.cart-item__remove--btn');
    if (rm) {
      const line = rm.closest('.cart-item'); window.__rmLine = line;
      const m = document.createElement('app-cart-item-remove-modal');
      m.innerHTML = '<div role="dialog"><h1>Remove item?</h1><p>You\'re about to remove ' + txt(line.querySelector('.cart-item__name')) +
        ' from your cart. Are you sure you want to proceed?</p><button class="m-no">No</button><button class="m-yes">Yes</button></div>';
      document.body.appendChild(m); return;
    }
    if (t.closest('app-cart-item-remove-modal .m-yes')) { window.__rmLine.remove(); t.closest('app-cart-item-remove-modal').remove(); return; }
    if (t.closest('app-cart-item-remove-modal .m-no')) { t.closest('app-cart-item-remove-modal').remove(); return; }
    const more = t.closest('button.btn-buy-one-more');
    if (more) { const line = more.closest('.cart-item'); line.after(line.cloneNode(true)); return; }
    if (t.closest('.s-service-delivery-detail button.s-btn-search')) {        // PIN check answer seen live on 18 Dec
      let dd = document.querySelector('.s-service-delivery-desc');
      if (!dd) { dd = document.createElement('div'); dd.className = 's-service-delivery-desc';
                 document.querySelector('.s-service-delivery-detail').after(dd); }
      dd.style.display = 'block';
      dd.innerHTML = 'Priority Delivery : By 20th December<br>Fulfillment By:<br>Test Seller' +
                     '<br>Cash on delivery is not available for this location.';
      ev.preventDefault(); return;
    }
    if (rec && /^continue to checkout$/i.test(txt(rec))) {
      const si = sessionStorage.getItem('signedIn');
      location.href = si ? '/in/checkout/one?step=CHECKOUT_STEP_CONTACT_INFO&signed=' + si : '/in/guestlogin/checkout';
      return; }
  }, true);
})();
"""


class Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):  # quiet
        pass

    def do_GET(self):
        path, _, query = self.path.partition("?")
        if path == "/__shim.js":
            body = SHIM.encode()
            ctype = "application/javascript"
        else:
            if path.endswith("/buy/"):
                name = "buy_a37_new.html"              # the marketing page's 'Buy' link (Test Phone Y)
            elif path.startswith("/in/checkout/one"):
                step = (query.split("step=")[-1]).split("&")[0]
                gst = "gst=1" in query or "gstform=1" in query
                signed = (query.split("signed=")[-1]).split("&")[0] if "signed=" in query else ""
                if step == "CHECKOUT_STEP_CONTACT_INFO" and signed in ("saved", "new"):
                    step = f"signed_{signed}"
                name = {("signed_saved", False): "checkout_signed_in_saved_address.html",
                        ("signed_new", False): "checkout_signed_in_new_address.html",
                        ("CHECKOUT_STEP_CONTACT_INFO", False): "checkout_contact_address.html",
                        ("CHECKOUT_STEP_CONTACT_INFO", True): "checkout_gst_suggestion.html",
                        ("CHECKOUT_STEP_DELIVERY", False): "checkout_delivery_options.html",
                        ("CHECKOUT_STEP_DELIVERY", True): "checkout_delivery_with_gst.html",
                        ("CHECKOUT_STEP_PAYMENT", False): "checkout_payment.html",
                        ("CHECKOUT_STEP_PAYMENT", True): "checkout_payment_with_gst.html"}.get((step, gst), "missing")
            elif "guestlogin/checkout" in path:
                name = "after_checkout_login_or_guest.html"
            else:
                name = path.lstrip("/")
            f = PAGES / name
            if not f.is_file() or ".." in name:
                self.send_error(404)
                return
            body = f.read_bytes().replace(b"</body>", b'<script src="/__shim.js"></script></body>', 1)
            ctype = "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class SamsungAdapterOnSavedPages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=str(PAGES)))
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        from selenium import webdriver
        o = webdriver.ChromeOptions()
        for a in ("--headless=new", "--window-size=1400,1000", "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1"):
            o.add_argument(a)
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()
        cls.srv.shutdown()

    def setUp(self):
        self.logs = []
        self.a = adapter_for("samsung")(self.d, log=lambda m, lvl="INFO": self.logs.append((lvl, m)),
                                        request={"wait_s": 2, "allow_any_host": True})
        self.a.cart_url = self.url("cart_one_item.html")

    def url(self, name):
        return f"{self.base}/{name}"

    def js(self, s):
        return self.d.execute_script(s)

    def clicks(self):
        return self.js("return window.__clicks || []")

    # --- re-newed (refurbished) listings ------------------------------------------------------------------------
    def test_renewed_marketing_page_is_refused_before_buying(self):
        r = self.a.open_product(self.url("pdp_s25_ultra_renewed.html"))
        self.assertEqual(r.state, FAILED, r)
        self.assertEqual(r.data.get("refused"), "renewed")
        self.assertIn("Certified Re-Newed", r.store_words)
        self.assertNotIn("BUY NOW", " ".join(self.clicks()))
        self.assertTrue(self.d.current_url.endswith("pdp_s25_ultra_renewed.html"))   # did not follow BUY NOW

    def test_renewed_buy_page_refused_unless_the_request_asks(self):
        r = self.a.open_product(self.url("buy_s25_ultra_renewed.html"))
        self.assertEqual((r.state, r.data.get("refused")), (FAILED, "renewed"), r)
        self.assertEqual(self.a.add_to_cart().data.get("refused"), "renewed")
        b = SamsungAdapter(self.d, request={"wait_s": 1, "allow_any_host": True, "condition": "Certified Re-Newed"})
        r2 = b.open_product(self.url("buy_s25_ultra_renewed.html"))
        self.assertIsNone(r2.data.get("refused"), r2)   # asked for a renewed phone: not refused (that page is another
        #                                                 template the adapter does not drive yet -> PAGE_CHANGED)

    def test_renewed_model_code_alone_is_enough(self):
        self.assertTrue(SamsungAdapter.__dict__["_renewed_evidence"])  # exists
        self.d.get(self.url("cart_empty.html"))
        self.js("const a=document.createElement('a'); a.className='add-to-cart-btn'; a.setAttribute('data-modelcode',"
                "'SM5TX256S'); document.body.appendChild(a)")
        self.assertIn("SM5TX256S", self.a._renewed_evidence())

    # --- product page --------------------------------------------------------------------------------------------
    def test_cookie_bar_is_closed_never_accepted(self):
        r = self.a.open_product(self.url("product_s25_cookie_banner.html"))
        self.assertEqual(r.state, OK, r)
        self.assertEqual(r.data["cookie_bar"], "closed")
        self.assertFalse(self.js("return window.__accepted"))
        self.assertEqual(self.js("return document.querySelector('.cookie-bar').style.display"), "none")

    def test_buying_tool_is_read(self):
        r = self.a.open_product(self.url("product_s25_buy_ready.html"))
        self.assertEqual(r.state, OK, r)
        self.assertEqual(r.data["chosen"], {"Device": "Test Phone X", "Storage": "128 GB | 12 GB", "Colour": "Navy"})
        self.assertEqual((r.data["model_code"], r.data["button"], r.data["price"]), ("SM-TX128N", "Buy now", "12999"))

    def test_marketing_page_follows_its_buy_link(self):
        r = self.a.open_product(self.url("pdp_a37_new.html"))
        self.assertEqual(r.state, OK, r)
        self.assertTrue(self.d.current_url.endswith("/in/smartphones/test-phone-y/buy/"), self.d.current_url)
        self.assertEqual(r.data["chosen"]["Colour"], "Alpha Black")
        self.assertEqual(r.data["chosen"]["Storage"], "8 GB | 256 GB")

    def test_variant_choice_declines_exchange_and_care(self):
        self.assertEqual(self.a.open_product(self.url("product_s25_buy_untouched.html")).state, OK)
        r = self.a.choose_variant({"model": "Test Phone X", "storage": "256 GB", "colour": "Mint"})
        self.assertEqual(r.state, OK, r)
        self.assertEqual(r.data["chosen"], {"Device": "Test Phone X", "Storage": "256 GB｜12 GB", "Colour": "Mint"})
        t = self.a._tool()
        self.assertTrue(t["trade"]["no_selected"])
        self.assertTrue(t["care"]["no_selected"])
        self.assertEqual(self.js("return window.__forbidden"), [])     # never 'Yes, please' / a Care+ plan
        self.assertNotIn("Test Phone X Pro", self.clicks())                # exact device name only

    def test_ram_first_storage_label_matches_by_numbers(self):
        self.assertEqual(self.a.open_product(self.url("pdp_a37_new.html")).state, OK)
        r = self.a.choose_variant({"storage": "128 GB", "colour": "Blue"})
        self.assertEqual(r.state, OK, r)
        self.assertEqual((r.data["chosen"]["Storage"], r.data["chosen"]["Colour"]), ("8 GB | 128 GB", "Alpha Blue"))

    def test_unavailable_or_unknown_variant_is_refused_with_the_offer(self):
        self.a.open_product(self.url("product_s25_buy_untouched.html"))
        r = self.a.choose_variant({"colour": "Black"})                 # shown greyed out (is-out-stock)
        self.assertEqual(r.state, STORE_REFUSED, r)
        self.assertIn("unavailable", r.detail)
        r = self.a.choose_variant({"colour": "Purple"})
        self.assertEqual(r.state, STORE_REFUSED, r)
        self.assertIn("Navy", r.store_words)

    def test_stock_alert_variant_is_refused_and_not_pressed(self):
        self.a.open_product(self.url("product_s25_256_mint_stock_alert.html"))
        r = self.a.add_to_cart()
        self.assertEqual((r.state, r.store_words), (STORE_REFUSED, "Get stock alert"), r)
        self.assertFalse(self.js("return !!window.__stock_alert"))

    def test_pincode_check_reads_the_delivery_answer(self):
        self.a.open_product(self.url("product_s25_buy_ready.html"))
        self.assertEqual(self.a.set_pincode("1100").state, FAILED)
        r = self.a.set_pincode("110001")
        self.assertEqual(r.state, OK, r)
        self.assertIn("Priority Delivery", r.store_words)
        self.assertFalse(r.data["cod_available"])
        self.assertEqual(self.js("return document.getElementById('deliveryPinCode').value"), "110001")

    def test_add_control_answers_choices_then_buy_now_once(self):
        self.a.open_product(self.url("product_s25_buy_untouched.html"))   # Exchange / Care+ not answered yet
        self.assertTrue(self.a._tool()["msgs"])                         # the store's "Please choose an option"
        r = self.a.add_to_cart()
        self.assertEqual(r.state, OK, r)
        self.assertEqual((r.data["cart_count"], self.js("return window.__added")), (1, 1))
        self.assertEqual(self.js("return window.__forbidden"), [])

    def test_renamed_continue_button_adds_like_buy_now(self):
        # 29 Dec 2026 live (Galaxy A17 buy page): the same a.add-to-cart-btn now reads 'Continue'
        self.a.open_product(self.url("product_s25_buy_continue.html"))
        r = self.a.add_to_cart()
        self.assertEqual(r.state, OK, r)
        self.assertEqual((r.data["cart_count"], self.js("return window.__added")), (1, 1))
        self.assertEqual(self.js("return window.__forbidden"), [])

    def test_other_button_wording_still_stops(self):
        self.a.open_product(self.url("product_s25_buy_prebook.html"))
        r = self.a.add_to_cart()
        self.assertEqual(r.state, PAGE_CHANGED, r)
        self.assertIn("Pre-book", r.detail)
        self.assertFalse(self.js("return window.__added"))

    # --- cart ----------------------------------------------------------------------------------------------------
    def test_cart_line_and_units_are_read(self):
        r = self.a.open_cart()
        self.assertEqual(r.state, OK, r)
        self.assertEqual(r.detail, "You have 1 item in your cart")
        line = r.data["items"][0]
        self.assertEqual((line["title"], line["options"], line["sku"], line["price"]),
                         ("Test Phone X", "Navy, 128 GB 12 GB", "SM-TX128N", "₹12999.00"))
        self.a.cart_url = self.url("cart_two_lines.html")
        r = self.a.open_cart()
        self.assertEqual((r.data["lines"], r.data["units"]), (2, {"SM-TX128N": 2}))
        self.a.cart_url = self.url("cart_empty.html")
        self.assertTrue(self.a.open_cart().data["empty"])

    def test_quantity_is_lines_buy_one_more_and_remove_with_yes(self):
        self.assertEqual(self.a.open_cart().state, OK)
        r = self.a.set_quantity(3)
        self.assertEqual((r.state, r.data.get("units")), (OK, 3), r)
        self.assertEqual(self.clicks().count("Buy One More"), 2)
        r = self.a.set_quantity(1)
        self.assertEqual((r.state, r.data.get("units")), (OK, 1), r)
        self.assertEqual(self.clicks().count("Yes"), 2)

    def test_clean_cart_keeps_one_line_of_the_wanted_phone(self):
        self.a.cart_url = self.url("cart_two_lines.html")
        r = self.a.clean_cart("Test Phone X 5G (Navy, 128 GB, 12 GB)")
        self.assertEqual((r.state, len(r.data["kept"]), len(r.data["removed"])), (OK, 1, 1), r)
        self.d.get(self.url("cart_two_lines.html"))
        r = self.a.clean_cart("Test Phone X Ultra (Silver, 256 GB)")   # X is not X Ultra
        self.assertEqual((r.state, r.data["kept"], len(r.data["removed"])), (OK, [], 2), r)

    # --- checkout and the sign-in wall ---------------------------------------------------------------------------
    def test_checkout_stops_at_samsung_sign_in_wall(self):
        self.assertEqual(self.a.open_cart().state, OK)
        r = self.a.start_checkout()
        self.assertEqual(r.state, OK, r)
        self.assertIn("guestlogin/checkout", r.data["url"])
        r = self.a.sign_in_check()
        self.assertEqual(r.state, NEEDS_ACCOUNT, r)
        self.assertIn("Login via Samsung account", r.store_words)
        self.assertTrue(r.data["guest_checkout_offered"])
        self.assertEqual(r.data["header"], "guest")
        self.assertEqual(self.js("return window.__forbidden"), [])     # neither login nor guest checkout pressed

    def test_late_order_summary_is_waited_for(self):
        # app run 19 Dec 00:47 (background window): lines drawn, 'Continue to checkout' not yet -> PAGE_CHANGED
        self.a.cart_url = self.url("cart_one_item.html?late=1200")
        r = self.a.open_cart()
        self.assertEqual((r.state, r.detail), (OK, "You have 1 item in your cart"), r)
        self.d.get(self.url("cart_one_item.html?late=1200"))          # start_checkout alone must wait as well
        self.a.cart_url = self.url("cart_one_item.html")
        r = self.a.start_checkout()
        self.assertEqual(r.state, OK, r)
        self.assertIn("guestlogin/checkout", r.data["url"])

    def test_missing_checkout_button_reports_what_the_cart_shows(self):
        self.a.cart_url = self.url("cart_one_item.html?late=never")
        self.assertEqual(self.a.open_cart().state, OK)
        r = self.a.start_checkout()
        self.assertEqual(r.state, PAGE_CHANGED, r)
        self.assertEqual(r.data["lines"], 1)
        self.assertIn("Test Phone X", r.store_words)

    def test_guest_run_end_to_end_stops_at_needs_account(self):
        out = run_checkout(self.a, self.url("product_s25_buy_untouched.html"),
                           variant={"storage": "128 GB", "colour": "Navy"}, pincode="110001", quantity=2)
        self.assertEqual((out["state"], out["stopped_at"]), (NEEDS_ACCOUNT, "sign_in_check"), out)
        steps = [s["step"] for s in out["steps"]]
        self.assertEqual(steps[:3], ["open_product", "choose_variant", "set_pincode"])
        self.assertLess(steps.index("add_to_cart"), steps.index("set_quantity"))
        self.assertEqual(steps[-3:], ["set_quantity", "start_checkout", "sign_in_check"])
        self.assertEqual(self.js("return window.__forbidden"), [])

    def test_guest_run_with_cart_cleaning_keeps_one_line_and_does_not_add_it_twice(self):
        self.a.cart_url = self.url("cart_two_lines.html")
        out = run_checkout(self.a, self.url("product_s25_buy_ready.html"), variant={"storage": "128 GB", "colour": "Navy"},
                           quantity=2, keep_title="Test Phone X 5G (Navy, 128 GB, 12 GB)")
        self.assertEqual((out["state"], out["stopped_at"]), (NEEDS_ACCOUNT, "sign_in_check"), out)
        by = {s["step"]: s for s in out["steps"]}
        self.assertEqual(len(by["clean_cart"]["data"]["kept"]), 1)
        self.assertTrue(by["add_to_cart"]["data"].get("already_in_cart"), by["add_to_cart"])
        self.assertFalse(self.js("return !!window.__added"))

    def test_checkout_steps_refuse_to_act_off_the_checkout_pages(self):
        self.d.get(self.url("cart_one_item.html"))
        r = self.a.set_gst("07AAAAA0000A1Z5")
        self.assertEqual(r.state, PAGE_CHANGED, r)                      # the GSTIN lives on the checkout address step
        for r in (self.a.select_address(ADDRESS), self.a.read_payment_methods(), self.a.select_payment("upi"),
                  self.a.final_review()):
            self.assertEqual(r.state, PAGE_CHANGED, r)

    # --- guest checkout to the payment page (synthetic pages of the 19 Dec ~10:10 steps) -----------------------
    def checkout(self, step):
        self.d.get(f"{self.base}/in/checkout/one?step=CHECKOUT_STEP_{step}")

    def test_guest_button_then_contact_details(self):
        self.d.get(self.url("after_checkout_login_or_guest.html"))
        r = self.a.continue_as_guest(CONTACT)
        self.assertEqual(r.state, OK, r)
        self.assertTrue(r.data["guest_checkout"])
        self.assertIn("CHECKOUT_STEP_CONTACT_INFO", self.d.current_url)
        got = self.js("return ['firstName','lastName','phone','email'].map(n=>document.querySelector('[name='+n+']').value)")
        self.assertEqual(got, ["Testraj", "Singh", "9000000001", "guest@example.invalid"])
        self.assertEqual(self.js("return window.__forbidden"), [])
        self.assertEqual(self.a.continue_as_guest({"name": "Testraj", "email": "a@b.in", "mobile": "9000000001"}).state,
                         FAILED)                                        # Samsung needs a last name

    def test_guest_session_page_is_not_mistaken_for_signed_in(self):
        self.checkout("CONTACT_INFO")
        r = self.a.sign_in_check()
        self.assertEqual(r.state, NEEDS_ACCOUNT, r)
        self.assertTrue(r.data["guest_checkout_offered"])
        self.assertEqual(r.data["header"], "guest")                     # 'Sign in & Earn ... Rewards points' link

    def test_address_form_then_delivery_then_payment(self):
        self.checkout("CONTACT_INFO")
        self.assertEqual(self.a.continue_as_guest(CONTACT).state, OK)
        r = self.a.select_address(ADDRESS)
        self.assertEqual(r.state, OK, r)
        self.assertIn("CHECKOUT_STEP_PAYMENT", self.d.current_url)
        self.assertEqual((r.data["city"], r.data["region"], r.data["floor"]), ("New Delhi", "Delhi", "2nd Floor"))
        typed = json.loads(self.js("return sessionStorage.getItem('typed')"))
        self.assertEqual(typed["line1"], "AB-12C, Village Samplepur")   # the floor went to its own dropdown
        self.assertEqual((typed["line2"], typed["postalCode"], typed["floor"], typed["type"]),
                         ("Samplepur Road, Testapuri", "110001", "2nd Floor", "in_home"))
        self.assertEqual(typed["landmark"], "")
        self.assertTrue(r.data["delivery"].startswith("Priority Delivery"), r.data)
        self.assertEqual([o["text"] for o in r.data["delivery_options"]],
                         ["Priority Delivery: By Tomorrow", "Free Delivery: by Tuesday, Dec 22nd"])

    def test_address_needs_a_floor_and_a_matching_state(self):
        self.checkout("CONTACT_INFO")
        r = self.a.select_address(dict(ADDRESS, house="AB-12C, Village Samplepur"))
        self.assertEqual(r.state, FAILED, r)
        self.assertIn("Floor", r.detail)
        r = self.a.select_address(dict(ADDRESS, state="Haryana"))
        self.assertEqual(r.state, STORE_REFUSED, r)
        self.assertIn("Delhi", r.store_words)

    def test_payment_methods_are_read_without_clicking(self):
        self.checkout("PAYMENT")
        r = self.a.read_payment_methods()
        self.assertEqual(r.state, OK, r)
        self.assertEqual(r.data["methods"], ["Credit Card", "Debit Card", "Credit Card EMI", "Wallets", "Net Banking",
                                             "UPI", "NEFT/RTGS"])
        self.assertFalse(r.data["cod_offered"])
        self.assertEqual(r.data["total"], "₹12999.00")
        self.assertEqual(r.data["pay_buttons"], [])
        self.assertIn("not in the page", r.data["card_form"])
        self.assertEqual((self.clicks(), self.js("return sessionStorage.getItem('panel')")), ([], None))

    def test_final_review_is_the_payment_step_and_presses_nothing(self):
        self.checkout("PAYMENT")
        r = self.a.final_review()
        self.assertEqual(r.state, FINAL_STEP, r)
        self.assertEqual((r.data["total"], r.data["button_text"]), ("₹12999.00", ""))
        self.assertIn("Priority Delivery", r.data["delivery"])
        self.assertEqual(self.clicks(), [])

    def test_select_payment_opens_only_the_named_panel_on_the_page(self):
        self.checkout("PAYMENT")
        r = self.a.select_payment("upi")
        self.assertEqual(r.state, OK, r)
        self.assertEqual(self.js("return sessionStorage.getItem('panel')"), "UPI")
        self.assertEqual(self.js("return document.querySelectorAll('mat-expansion-panel-header[aria-expanded=true]').length"), 1)
        self.assertEqual(self.a.select_payment("cod").state, STORE_REFUSED)
        self.assertEqual(self.a.select_payment("paypal").state, STORE_REFUSED)
        self.assertEqual(self.js("return window.__forbidden"), [])

    def test_guest_run_end_to_end_reaches_the_last_page_before_payment(self):
        out = run_checkout(self.a, self.url("product_s25_buy_untouched.html"),
                           variant={"storage": "128 GB", "colour": "Navy"}, pincode="110001",
                           allow_guest=True, contact=CONTACT, address=ADDRESS)
        self.assertEqual((out["state"], out["stopped_at"]), (FINAL_STEP, "final_review"), out)
        steps = [s["step"] for s in out["steps"]]
        self.assertEqual(steps[-5:], ["sign_in_check", "continue_as_guest", "select_address", "read_payment_methods",
                                      "final_review"])
        self.assertEqual(self.js("return window.__forbidden"), [])
        self.assertIsNone(self.js("return sessionStorage.getItem('panel')"))   # no payment option touched

    def test_payment_and_signin_buttons_are_never_pressed(self):
        self.d.get(self.url("after_checkout_login_or_guest.html"))
        for label in ("Guest checkout", "Login via Samsung account"):
            el = self.js(f"return [...document.querySelectorAll('button')].find(b=>b.innerText.trim()==={label!r})")
            with self.assertRaises(RuntimeError):
                self.a._click(el, "test")
        self.assertEqual(self.js("return window.__forbidden"), [])



@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class SamsungGstAndPaymentPanels(unittest.TestCase):
    """19 Dec ~11:15: GSTIN invoice (owner-approved 07AAACT0000A1ZH / Example Tradenet Private Limited) and the payment
    panels opened one at a time (read only). Snapshots: checkout_gst_suggestion, checkout_*_with_gst, checkout_payment_*."""
    GST = "07AAACT0000A1ZH"
    BIZ = "Example Tradenet Private Limited"

    # same local server + headless Chrome + helpers as the class above (its tests are not repeated)
    setUpClass = SamsungAdapterOnSavedPages.__dict__["setUpClass"]
    tearDownClass = SamsungAdapterOnSavedPages.__dict__["tearDownClass"]
    setUp, url, js, clicks, checkout = (SamsungAdapterOnSavedPages.__dict__[n] for n in
                                        ("setUp", "url", "js", "clicks", "checkout"))

    def guest_to_contact(self, adapter, gstform=False):
        self.d.get(f"{self.base}/in/checkout/one?step=CHECKOUT_STEP_CONTACT_INFO" + ("&gstform=1" if gstform else ""))
        self.js("sessionStorage.clear()")
        self.assertEqual(adapter.continue_as_guest(CONTACT).state, OK)

    def test_gstin_goes_on_the_address_step_when_the_request_has_it(self):
        a = SamsungAdapter(self.d, request={"wait_s": 2, "allow_any_host": True, "gst_number": self.GST,
                                            "gst_business_name": self.BIZ})
        self.guest_to_contact(a, gstform=True)
        r = a.select_address(ADDRESS)
        self.assertEqual(r.state, OK, r)
        self.assertIn("&gst=1", self.d.current_url)
        self.assertEqual(r.data["gst"]["legal_name"], "EXAMPLE TRADENET PRIVATE LIMITED")
        self.assertIn("VILLAGE SAMPLEPUR", r.data["gst"]["registered"])
        self.assertEqual(r.data["gst"]["address_type"], "in_work")          # Samsung switches to Work
        sent = json.loads(self.js("return sessionStorage.getItem('gst')"))
        self.assertEqual(sent["gst"], self.GST)
        self.assertEqual(sent["billing"], ["Testraj", "Singh", "9000000001", "guest@example.invalid"])
        self.assertEqual(a.read_payment_methods().data["gst"], self.GST)
        self.assertEqual(a.set_gst(self.GST, self.BIZ).detail, f"GSTIN {self.GST} is already on the order.")

    def test_gstin_registered_to_another_business_is_refused(self):
        a = SamsungAdapter(self.d, request={"wait_s": 2, "allow_any_host": True})
        self.guest_to_contact(a, gstform=True)
        r = a._apply_gst("set_gst", self.GST, "Some Other Traders LLP")
        self.assertEqual(r.state, STORE_REFUSED, r)
        self.assertIn("EXAMPLE TRADENET PRIVATE LIMITED", r.store_words)
        self.assertEqual(a.set_gst("07AAACT0000", self.BIZ).state, FAILED)  # not 15 characters

    def test_set_gst_after_the_address_step_goes_back_through_edit(self):
        a = SamsungAdapter(self.d, request={"wait_s": 2, "allow_any_host": True})
        self.guest_to_contact(a)
        self.assertEqual(a.select_address(ADDRESS).state, OK)                 # payment step, no GSTIN yet
        self.assertNotIn("gst=1", self.d.current_url)
        r = a.set_gst(self.GST, self.BIZ)
        self.assertEqual(r.state, OK, r)
        self.assertIn("CHECKOUT_STEP_PAYMENT&gst=1", self.d.current_url)
        self.assertIn("Billing GSTIN: 07AAACT0000A1ZH", self.js("return document.body.innerText"))
        self.assertEqual(json.loads(self.js("return sessionStorage.getItem('gst')"))["name"],
                         "EXAMPLE TRADENET PRIVATE LIMITED")

    def test_an_old_gstin_left_ticked_is_cleared_when_none_is_asked(self):
        a = SamsungAdapter(self.d, request={"wait_s": 2, "allow_any_host": True})
        self.guest_to_contact(a, gstform=True)
        self.js("const c=document.querySelector('input[name=businessAddress]'); c.checked=true;"
                "c.dispatchEvent(new Event('change',{bubbles:true}))")             # as Samsung restores it
        r = a.select_address(ADDRESS)
        self.assertEqual(r.state, OK, r)
        self.assertNotIn("gst=1", self.d.current_url)
        self.assertIsNone(self.js("return sessionStorage.getItem('gst')"))

    def test_upi_panel_is_read_not_used(self):
        self.checkout("PAYMENT")
        r = self.a.select_payment("upi")
        self.assertEqual(r.state, OK, r)
        self.assertEqual(r.data["options"], ["Scan QR and Pay", "Pay with UPI ID"])
        self.assertEqual((r.data["button_text"], r.data["button_enabled"], r.data["terms_ticked"]),
                         ("Place Order", False, True))
        self.assertEqual(self.js("return [...document.querySelectorAll('input[type=radio]')].filter(i=>i.checked).length"), 0)
        f = self.a.final_review()
        self.assertEqual((f.state, f.data["button_text"], f.data["opened_method"]), (FINAL_STEP, "Place Order", "UPI"))

    def test_net_banking_panel_lists_banks_and_one_panel_stays_open(self):
        self.checkout("PAYMENT")
        self.assertEqual(self.a.select_payment("upi").state, OK)
        r = self.a.select_payment("netbanking")
        self.assertEqual(r.state, OK, r)
        self.assertEqual(r.data["radios"], 6)
        self.assertIn("Find your bank", " ".join(r.data["dropdowns"]))
        self.assertEqual(r.data["button_text"], "Confirm order and pay")
        self.assertEqual(self.js("return [...document.querySelectorAll('mat-expansion-panel[data-index] "
                                 "mat-expansion-panel-header[aria-expanded=true]')].map(h=>h.innerText.trim())"),
                         ["Net Banking"])
        self.assertEqual(self.a.final_review().data["button_text"], "Confirm order and pay")

    def test_card_form_tells_where_the_fields_are_and_nothing_is_typed(self):
        self.checkout("PAYMENT")
        self.assertEqual(self.a.card_form(), {})                              # no card panel open
        r = self.a.select_payment("cards")
        self.assertEqual(r.state, OK, r)
        f = r.data["card_form"]
        self.assertEqual(f["panel"], "Credit Card")
        self.assertTrue(f["number"]["selector"].endswith("#card-number"), f)
        self.assertEqual((f["name"]["id"], f["expiry"]["id"], f["cvv"]["id"]), ("card-name", "expiry", "cvnNumber"))
        self.assertEqual((f["cvv"]["type"], f["cvv"]["maxlength"], f["iframes"], f["save_card"]), ("password", 4, 0, None))
        self.assertEqual(f["button"], {"text": "Confirm order and pay", "enabled": False})
        self.assertEqual(self.js(f"return document.querySelector('{f['number']['selector']}').value"), "")
        d = self.a.select_payment("debit card")
        self.assertEqual(d.data["card_form"]["panel"], "Debit Card")

    def test_cod_is_refused_with_samsungs_words(self):
        self.checkout("PAYMENT")
        r = self.a.select_payment("COD")
        self.assertEqual((r.state, r.store_words), (STORE_REFUSED, "Cash on delivery is not available for this location."))

    def test_guest_run_with_gstin_and_upi_reaches_final_step(self):
        self.js("sessionStorage.clear()")
        out = run_checkout(self.a, self.url("product_s25_buy_untouched.html"), variant={"storage": "128 GB", "colour": "Navy"},
                           pincode="110001", allow_guest=True, contact=CONTACT, address=ADDRESS,
                           gst_number=self.GST, gst_business_name=self.BIZ, payment_method="upi")
        self.assertEqual((out["state"], out["stopped_at"]), (FINAL_STEP, "final_review"), out)
        by = {s["step"]: s for s in out["steps"]}
        self.assertEqual(by["set_gst"]["state"], OK, by["set_gst"])
        self.assertEqual(by["select_payment"]["data"]["method"], "UPI")
        self.assertEqual((by["final_review"]["data"]["button_text"], by["final_review"]["data"]["gst"]),
                         ("Place Order", self.GST))
        self.assertEqual(self.js("return window.__forbidden"), [])



@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class SamsungUpiQrEndOfFlow(unittest.TestCase):
    """19 Dec: place_order_upi_qr / read_order_status on REPLICA pages (the page after 'Place Order' is not seen live yet;
    nothing is placed live until the owner's explicit go)."""
    setUpClass = SamsungAdapterOnSavedPages.__dict__["setUpClass"]
    tearDownClass = SamsungAdapterOnSavedPages.__dict__["tearDownClass"]
    setUp, url, js, clicks, checkout = (SamsungAdapterOnSavedPages.__dict__[n] for n in
                                        ("setUp", "url", "js", "clicks", "checkout"))

    def test_not_approved_presses_nothing(self):
        self.checkout("PAYMENT")
        for approved in (False, None, "yes", 1):
            r = self.a.place_order_upi_qr(approved)
            self.assertEqual(r.state, UNSUPPORTED, r)
            self.assertIn("Not approved", r.detail)
        self.assertEqual(self.clicks(), [])
        self.assertIsNone(self.js("return window.__placed || null"))

    def test_approved_chooses_scan_qr_presses_place_order_once_and_returns_the_qr(self):
        self.checkout("PAYMENT")
        r = self.a.place_order_upi_qr(approved=True)
        self.assertEqual(r.state, AWAITING_PAYMENT, r)
        self.assertTrue(r.data["qr_data_url"].startswith("data:image/png;base64,iVBORw0KGgo"), r.data["qr_data_url"][:60])
        self.assertEqual((r.data["order_id"], r.data["amount"], r.data["timer_text"]),
                         ("IN2612190001234", "₹12999.00", "expires in 04:59"))
        self.assertIn("orderCode=IN2612190001234", r.data["url"])
        self.assertEqual(self.js("return window.__placed"), 1)
        self.assertEqual(self.js("return window.__forbidden"), [])
        self.assertNotIn("Pay with UPI ID", self.clicks())
        chosen = self.js("return [...document.querySelectorAll('mat-radio-button')].filter(b=>b.querySelector('input').checked)"
                         ".map(b=>b.textContent.trim())")
        self.assertEqual(chosen, ["Scan QR and Pay"])
        o = self.a.read_order_status("IN2612190001234")
        self.assertEqual((o.state, o.data["order_id"]), (OK, "IN2612190001234"))
        self.assertIn("OTP", o.data["lookup_note"])
        self.assertEqual(self.js("return window.__placed"), 1)                   # reading pressed nothing

    def test_amount_is_never_an_offer_line_on_the_page(self):
        # 24 Dec 2026 live (a phone of ₹48,999): the order row said "scan the QR to pay ₹4000"; Samsung's 'Scan QR & Pay'
        # pop-up shows no amount, and the first '₹' on the page was an offer line
        self.checkout("PAYMENT")
        self.js("const o = document.createElement('div'); o.className = 'offer-strip';"
                "o.innerText = 'Get ₹4000 instant discount with HDFC Bank cards'; document.body.prepend(o);"
                "sessionStorage.setItem('qr_text', '<p>Scan QR &amp; Pay</p><p>This QR code will expire 01 : 58</p>"
                "<p>Order No: IN2612190001234</p>')")
        try:
            r = self.a.place_order_upi_qr(True)
        finally:
            self.js("sessionStorage.removeItem('qr_text')")
        self.assertEqual(r.state, AWAITING_PAYMENT, r)
        self.assertEqual(r.data["amount"], "₹12999.00")                 # the order total, not the ₹4000 offer
        self.assertNotIn("4000", r.detail)

    def test_an_offer_line_inside_the_qr_panel_is_not_the_amount(self):
        self.checkout("PAYMENT")
        self.js("sessionStorage.setItem('qr_text', '<p>Save ₹4000 instant discount</p><p>Amount payable ₹12,999</p>"
                "<p>QR expires in 04:59</p>')")
        try:
            r = self.a.place_order_upi_qr(True)
        finally:
            self.js("sessionStorage.removeItem('qr_text')")
        self.assertEqual(r.state, AWAITING_PAYMENT, r)
        self.assertEqual(r.data["amount"], "₹12,999")

    def test_canvas_qr_is_returned_as_a_data_url(self):
        self.checkout("PAYMENT")
        self.js("sessionStorage.setItem('qr','canvas')")
        r = self.a.place_order_upi_qr(True)
        self.js("sessionStorage.removeItem('qr')")
        self.assertEqual(r.state, AWAITING_PAYMENT, r)
        self.assertTrue(r.data["qr_data_url"].startswith("data:image/png;base64,"))
        self.assertGreater(len(r.data["qr_data_url"]), 200)

    def test_upi_id_chosen_beforehand_is_never_used(self):
        self.checkout("PAYMENT")
        self.assertEqual(self.a.select_payment("upi").state, OK)
        self.js("const b=[...document.querySelectorAll('mat-radio-button')].find(b=>/upi id/i.test(b.textContent));"
                "const i=b.querySelector('input'); i.checked=true; i.dispatchEvent(new Event('change',{bubbles:true}))")
        r = self.a.place_order_upi_qr(True)          # switches to 'Scan QR and Pay' before pressing
        self.assertEqual(r.state, AWAITING_PAYMENT, r)
        self.assertEqual(self.js("return window.__forbidden"), [])

    def test_order_status_without_an_order_page_points_to_the_manual_lookup(self):
        self.checkout("PAYMENT")
        r = self.a.read_order_status("IN0000000000")
        self.assertEqual(r.state, UNSUPPORTED, r)
        self.assertIn("mypage/orders", r.detail)
        self.assertIn("OTP", r.detail)


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class SamsungSignedIn(unittest.TestCase):
    """23 Dec 2026: signed-in profiles 1-3 (checkout step 1 as seen live, rewritten as synthetic pages with made-up values):
    no login-or-guest page; an account with saved addresses gets 'Saved address' + the list, one with none gets the
    guest form pre-filled from the account (email empty, 'Save Shipping Address' ticked)."""
    setUpClass = SamsungAdapterOnSavedPages.__dict__["setUpClass"]
    tearDownClass = SamsungAdapterOnSavedPages.__dict__["tearDownClass"]
    url, js, clicks = (SamsungAdapterOnSavedPages.__dict__[n] for n in ("url", "js", "clicks"))
    PERSON = dict(ADDRESS, name="Sample Person", mobile="9000000003", email="buyer@example.invalid", type="Work")

    def setUp(self):
        SamsungAdapterOnSavedPages.__dict__["setUp"](self)
        self.d.get(self.url("cart_empty.html"))
        self.js("sessionStorage.clear()")

    def tearDown(self):
        self.d.get(self.url("cart_empty.html"))   # a data: page has no sessionStorage
        self.js("sessionStorage.clear()")

    def step1(self, kind, extra=""):
        self.d.get(f"{self.base}/in/checkout/one?step=CHECKOUT_STEP_CONTACT_INFO&signed={kind}{extra}")
        r = self.a.sign_in_check()
        self.assertEqual(r.state, OK, r)
        return r

    def typed(self):
        return json.loads(self.js("return sessionStorage.getItem('typed')") or "{}")

    def test_signed_in_checkout_is_recognised_with_its_saved_addresses(self):
        r = self.step1("saved")
        self.assertEqual(r.data["header"], "signed_in")
        self.assertEqual(len(r.data["saved_addresses"]), 1)
        self.assertIn("AB-12C, Village Samplepur", r.data["saved_addresses"][0])
        r = self.step1("new")
        self.assertEqual(r.data["saved_addresses"], [])
        # the guest step-1 page is still a guest (its 'Sign in & Earn' link), never taken as signed in
        self.d.get(f"{self.base}/in/checkout/one?step=CHECKOUT_STEP_CONTACT_INFO")
        self.assertEqual(self.a.sign_in_check().state, NEEDS_ACCOUNT)

    def test_matching_saved_address_is_chosen_and_nothing_is_typed(self):
        self.step1("saved")
        r = self.a.select_address(self.PERSON)
        self.assertEqual(r.state, OK, r)
        self.assertIn("CHECKOUT_STEP_PAYMENT", self.d.current_url)
        self.assertFalse(r.data["new_address"])
        self.assertEqual(r.data["saved_address_id"], "1001")
        self.assertEqual(self.typed(), {"saved": "1001"})
        self.assertNotIn("Edit", self.clicks())                         # the saved address's Edit is never pressed
        self.assertEqual(self.js("return window.__forbidden"), [])

    def test_the_matching_address_wins_over_samsungs_preset_first_one(self):
        self.step1("saved", "&two=1")
        self.assertEqual(self.js("return document.querySelector('#other-address').checked"), True)
        r = self.a.select_address(self.PERSON)
        self.assertEqual(r.state, OK, r)
        self.assertEqual(self.typed(), {"saved": "1001"})
        self.assertIn("Testnagar", r.data["other_saved"][0])

    def test_no_matching_saved_address_is_added_as_a_new_address(self):
        self.step1("saved")
        other = dict(self.PERSON, house="Second Floor, A-1, Block C", area="Testapuri")
        r = self.a.select_address(other)
        self.assertEqual(r.state, OK, r)
        self.assertTrue(r.data["new_address"])
        self.assertEqual(self.js("return sessionStorage.getItem('addressOption')"), "NEW_ADDRESS")
        t = self.typed()
        self.assertEqual((t["line1"], t["line2"], t["postalCode"], t["floor"], t["type"]),
                         ("A-1, Block C", "Testapuri", "110001", "2nd Floor", "in_work"))
        self.assertEqual((t["firstName"], t["lastName"], t["phone"], t["email"]),
                         ("Sample", "Person", "9000000003", "buyer@example.invalid"))

    def test_new_address_uses_the_address_contact_not_the_account_prefill(self):
        self.step1("new")
        r = self.a.select_address(self.PERSON)
        self.assertEqual(r.state, OK, r)
        self.assertTrue(r.data["new_address"])
        self.assertTrue(r.data["save_in_address_book"])               # Samsung's preset, read and left alone
        t = self.typed()
        self.assertEqual((t["firstName"], t["lastName"], t["phone"], t["email"]),
                         ("Sample", "Person", "9000000003", "buyer@example.invalid"))   # account had TEST BUYER 9000000051
        self.assertEqual((t["line1"], t["postalCode"]), ("AB-12C, Village Samplepur", "110001"))

    def test_new_address_without_any_email_stops_before_continuing(self):
        self.step1("new")
        self.a._contact_email = lambda a: ""
        r = self.a.select_address({k: v for k, v in self.PERSON.items() if k != "email"})
        self.assertEqual(r.state, FAILED, r)
        self.assertIn("Email Address", r.detail)
        self.assertIn("CONTACT_INFO", self.d.current_url)
        self.assertEqual(self.typed(), {})

    def test_signed_in_run_end_to_end_reaches_the_last_page_before_payment(self):
        self.d.get(self.url("product_s25_buy_untouched.html"))
        self.js("sessionStorage.setItem('signedIn', 'saved')")
        out = run_checkout(self.a, self.url("product_s25_buy_untouched.html"),
                           variant={"storage": "128 GB", "colour": "Navy"}, pincode="110001",
                           address=self.PERSON, payment_method="upi",
                           allow_guest=True, contact=CONTACT)             # offered, but a signed-in run never uses it
        self.assertEqual((out["state"], out["stopped_at"]), (FINAL_STEP, "final_review"), out)
        steps = [s["step"] for s in out["steps"]]
        self.assertNotIn("continue_as_guest", steps)
        self.assertEqual(steps[-5:], ["sign_in_check", "select_address", "read_payment_methods", "select_payment",
                                      "final_review"])
        by = {s["step"]: s for s in out["steps"]}
        self.assertEqual(by["select_address"]["data"]["saved_address_id"], "1001")
        self.assertEqual(by["final_review"]["data"]["button_text"], "Place Order")
        self.assertEqual(self.js("return window.__placed || 0"), 0)
        self.assertEqual(self.js("return window.__forbidden"), [])

    def test_header_markers_and_privacy_layer(self):
        page = ("data:text/html,<a class='loginBtn' style='display:none'>Log-In/Sign-Up</a><a class='logoutBtn'>Log Out</a>"
                "<div id='layerPrivacy' class='layer-popup gnb__popup-privacy show'><p>Privacy Policy</p>"
                "<input type='checkbox' id='privacy-checkbox-1'><button id='privacyBtn'>PROCEED TO SAMSUNG.COM</button></div>")
        self.d.get(page)
        self.assertEqual(self.a.header_sign_in_state(), "signed_in")
        self.assertTrue(self.a.privacy_layer_shown())
        self.assertFalse(self.js("return document.querySelector('#privacy-checkbox-1').checked"))
        self.d.get("data:text/html,<button class='profile-header-menu__trigger profile-header-menu__trigger--signed-in'>"
                   "My Profile</button>")
        self.assertEqual(self.a.header_sign_in_state(), "signed_in")
        self.assertFalse(self.a.privacy_layer_shown())
        self.d.get("data:text/html,<a class='loginBtn'>Log-In/Sign-Up</a><a class='logoutBtn' style='display:none'>x</a>")
        self.assertEqual(self.a.header_sign_in_state(), "guest")


class SamsungMatching(unittest.TestCase):
    def test_saved_address_matching(self):
        live = ("TESTRAJ SINGH, 2nd Floor, AB-12C, Village Samplepur, Samplepur Road, Testapuri New Delhi, Delhi - 110001 "
                "guest@example.invalid, 9000000001")             # a saved address as Samsung lists it (made-up values)
        self.assertTrue(SamsungAdapter.saved_address_matches(live, ADDRESS))
        self.assertFalse(SamsungAdapter.saved_address_matches(live, dict(ADDRESS, pincode="110059")))
        self.assertFalse(SamsungAdapter.saved_address_matches(live, dict(ADDRESS, house="Second Floor, AB-15B, Village Samplepur")))
        self.assertFalse(SamsungAdapter.saved_address_matches(live.replace("110001", "1100589"), ADDRESS))
        self.assertNotIn("second", SamsungAdapter.address_tokens(ADDRESS))
        self.assertNotIn("floor", SamsungAdapter.address_tokens(ADDRESS))

    def test_contact_email_order(self):
        a = SamsungAdapter(None, request={"account": 2, "contact_email": "req@example.invalid"})
        self.assertEqual(a._contact_email({"email": "addr@example.invalid"}), "addr@example.invalid")
        self.assertEqual(a._contact_email({}), "req@example.invalid")

    def test_cart_line_matching(self):
        m = SamsungAdapter._line_matches.__get__(SamsungAdapter.__new__(SamsungAdapter))
        y = {"title": "Test Phone Y 5G (8 GB Memory)", "options": "Alpha Blue, 256 GB 8 GB", "sku": "SM-TY256B"}
        self.assertTrue(m(y, "Test Phone Y 5G (Alpha Blue, 256 GB, 8 GB)"))
        self.assertFalse(m(y, "Test Phone Y 5G (Alpha Black, 256 GB, 8 GB)"))
        self.assertFalse(m(y, "Test Phone Y 5G (Alpha Blue, 128 GB, 8 GB)"))
        self.assertTrue(m(y, "anything SM-TY256B"))
        x = {"title": "Test Phone X", "options": "Navy, 128 GB 12 GB", "sku": "SM-TX128N"}
        self.assertFalse(m(x, "Test Phone X Ultra 5G (Navy, 128 GB, 12 GB)"))
        self.assertFalse(m(x, "Test Phone X+ 5G (Navy, 128 GB, 12 GB)"))

    def test_registered(self):
        self.assertIs(adapter_for("samsung"), SamsungAdapter)
        self.assertEqual(SamsungAdapter.cart_url, "https://shop.samsung.com/in/cart")


if __name__ == "__main__":
    unittest.main()
