/* 23 Dec 2026 replica spy (tests only): records every click, form submit and Enter key in sessionStorage 'spy' so a
   test can prove prefill() never pressed Next / Sign in / a code button. Submits are blocked (nothing leaves the page). */
(function () {
  const log = m => { const a = JSON.parse(sessionStorage.getItem('spy') || '[]'); a.push(m); sessionStorage.setItem('spy', JSON.stringify(a)); };
  const words = e => ((e.innerText || e.value || e.getAttribute('aria-label') || e.className || '') + '').replace(/\s+/g, ' ').trim().slice(0, 50);
  document.addEventListener('click', e => {
    const t = e.target.closest('button, a, input, [role=button], [role=option], .ant-select-item-option, .ant-select-selector') || e.target;
    log('click:' + t.tagName.toLowerCase() + ':' + words(t));
  }, true);
  document.addEventListener('submit', e => { e.preventDefault(); log('SUBMIT'); }, true);
  document.addEventListener('keydown', e => { if (e.key === 'Enter') log('ENTER'); }, true);
  window.__spyLog = log;
})();
