/* 23 Dec 2026 Samsung replica behaviour for the synthetic pages (tests only): Next is disabled until the ID box has text;
   Enter / Next would submit (here: blocked and logged by spy.js). */
(function () {
  const s = document.createElement('script'); s.src = '../spy.js'; document.head.appendChild(s);
  const box = document.querySelector('input#account');
  const next = [...document.querySelectorAll('button')].find(b => b.innerText.trim() === 'Next');
  if (box && next) {
    const sync = () => { next.disabled = !box.value; };
    box.addEventListener('input', sync); sync();
    next.addEventListener('click', () => window.__spyLog && window.__spyLog('NEXT_PRESSED'));
  }
  if (box && !document.activeElement.matches('input')) box.focus();  // live: autoFocus on the ID box
})();
