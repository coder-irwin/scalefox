/* Behaviour of the SYNTHETIC Xiaomi sign-in test pages in xiaomi/ (tests only; all values made up):
   - password form: the Country code column is hidden until digits are typed; then the account box becomes
     type=tel "Phone number" and Country code shows (preset +1);
   - Country code opens a searchable list; choosing an option sets the code and closes it;
   - phone-code form: "Sign in using password" goes to the password form; Next / Sign in are logged by spy.js.
   Query flags: ?code=91 (preset +91), ?captcha=1 (an image captcha shows). */
(function () {
  const s = document.createElement('script'); s.src = '../spy.js'; document.head.appendChild(s);
  const q = new URLSearchParams(location.search);
  const codeBox = document.querySelector('.mi-calling-code');
  const item = codeBox && codeBox.querySelector('.ant-select-selection-item');
  const setCode = c => { if (item) { item.textContent = c; item.setAttribute('title', c); } };
  if (q.get('code')) setCode('+' + q.get('code'));
  const account = document.querySelector('input[name=account]');
  const col = codeBox && codeBox.closest('.ant-row > div');
  if (account && col) {
    const phoneMode = on => { col.style.display = on ? '' : 'none'; account.type = on ? 'tel' : 'text';
                              account.setAttribute('aria-label', on ? 'Phone number' : 'Email/Phone/Account'); };
    phoneMode(/^\d/.test(account.value));
    account.addEventListener('input', () => phoneMode(/^\+?\d/.test(account.value)));
  }
  // made-up list entries; 'Test India' matches the search too, so only the exact name 'India' may be chosen
  const REGIONS = [['Test Region A', '+1'], ['Test Region B', '+246'], ['Test India', '+91'], ['India', '+91'],
                   ['Test Region C', '+62']];
  let dd = null;
  const closeList = () => { if (dd) { dd.classList.add('ant-select-dropdown-hidden'); dd.style.display = 'none'; } };
  const openList = () => {
    if (!dd) {
      dd = document.createElement('div');
      dd.className = 'ant-select-dropdown mi-select-dropdown mi-region-field__dropdown';
      dd.innerHTML = '<div class="mi-region-field__search"><input class="mi-region-field__search-input" name="search" ' +
        'placeholder="Search for country or region" value=""></div><div class="rc-virtual-list-holder-inner">' +
        REGIONS.map(([n, c]) => '<div class="ant-select-item ant-select-item-option"><div class="ant-select-item-option-content">' +
          '<div class="mi-region-field__name">' + n + '</div><div class="mi-region-field__code">' + c + '</div></div></div>').join('') + '</div>';
      document.body.appendChild(dd);
      const search = dd.querySelector('input');
      search.addEventListener('input', () => dd.querySelectorAll('.ant-select-item-option').forEach(o => {
        o.style.display = o.querySelector('.mi-region-field__name').textContent.toLowerCase().includes(search.value.toLowerCase()) ? '' : 'none'; }));
      search.addEventListener('keydown', e => { if (e.key === 'Escape') closeList(); });
      dd.querySelectorAll('.ant-select-item-option').forEach(o => o.addEventListener('click', () => {
        setCode(o.querySelector('.mi-region-field__code').textContent); setTimeout(closeList, 300); }));
    }
    dd.classList.remove('ant-select-dropdown-hidden'); dd.style.display = '';
    setTimeout(() => dd.querySelector('input').focus(), 50);
  };
  if (codeBox) codeBox.querySelector('.ant-select-selector').addEventListener('click', openList);
  [...document.querySelectorAll('a')].filter(a => /sign in using password/i.test(a.innerText)).forEach(a =>
    a.addEventListener('click', e => { e.preventDefault(); location.href = 'password_form.html' + location.search; }));
  [...document.querySelectorAll('button')].filter(b => /^(next|sign in)$/i.test(b.innerText.trim())).forEach(b =>
    b.addEventListener('click', () => window.__spyLog && window.__spyLog('FORBIDDEN_PRESSED:' + b.innerText.trim())));
  if (q.get('captcha')) {
    const img = document.createElement('img'); img.src = 'captcha.png?icode=1'; img.width = 120; img.height = 40;
    img.alt = 'captcha'; (document.querySelector('form') || document.body).prepend(img);
  }
})();
