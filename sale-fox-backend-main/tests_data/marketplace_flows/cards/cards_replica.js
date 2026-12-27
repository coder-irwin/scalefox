// SYNTHETIC replica helper (27 Dec 2026, test_market_flows_cards.py). Hand-written; no store code or text copied.
// Query string: save=1 draws a PRE-TICKED "save card" box inside the card form; after=bank|expired|type|cvv says what
// the store does after the card is submitted. Every submit is reported to the local test server (POST /record).
const Q = new URLSearchParams(location.search);
const MODE = {save: Q.get('save') === '1', after: Q.get('after') || 'bank'};
// made-up wordings for the store's card messages (only the card words, no generic 'payment failed' sentence)
const ERRORS = {
  expired: 'The card you entered has expired. Use a different card.',
  type: 'This card type is not accepted here. Use a different card.',
  cvv: 'The CVV you entered is incorrect. Check it and try again.'
};
function record(event, data) {
  const x = new XMLHttpRequest();
  x.open('POST', '/record', false);
  x.setRequestHeader('Content-Type', 'application/json');
  x.send(JSON.stringify(Object.assign({event: event, host: location.hostname}, data || {})));
}
function bankUrl() { return 'http://127.0.0.1:' + location.port + '/bank_otp.html'; }
function val(sel) { const e = document.querySelector(sel); return e ? e.value : ''; }
function saveTicked() { const b = document.getElementById('savecard'); return b ? b.checked : null; }
function drawSaveBox(where) {
  if (!MODE.save) return;
  document.getElementById(where).innerHTML = '<label style="display:inline-block;width:360px;height:24px">' +
    '<input type=checkbox id=savecard checked> Save this card for faster checkout</label>';
}
