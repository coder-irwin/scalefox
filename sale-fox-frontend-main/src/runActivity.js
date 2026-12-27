// 17 Dec 2026: tiny shared flag "an automation run is active in this tab" (and "the bank-OTP banner is up").
// SamsungBulkBotModal reports its state here; useBuildWatch reads it so a new version never reloads mid-run.
// Mirrored on window.__salefoxRunActive / window.__salefoxBankOtpVisible for debugging from the console.

const sources = new Map(); // key -> { active, bankOtp }
const listeners = new Set();

function publish() {
  const states = [...sources.values()];
  if (typeof window !== "undefined") {
    window.__salefoxRunActive = states.some((s) => s.active);
    window.__salefoxBankOtpVisible = states.some((s) => s.bankOtp);
  }
  listeners.forEach((fn) => {
    try { fn(); } catch { /* a listener error must not break the others */ }
  });
}

export function setRunActivity(key, { active = false, bankOtp = false } = {}) {
  const prev = sources.get(key);
  if (prev && prev.active === Boolean(active) && prev.bankOtp === Boolean(bankOtp)) return;
  sources.set(key, { active: Boolean(active), bankOtp: Boolean(bankOtp) });
  publish();
}

export function clearRunActivity(key) {
  if (sources.delete(key)) publish();
}

export function isRunActive() {
  return [...sources.values()].some((s) => s.active);
}

export function isBankOtpVisible() {
  if ([...sources.values()].some((s) => s.bankOtp)) return true;
  // belt and braces: the banner itself is on screen
  return typeof document !== "undefined" && Boolean(document.querySelector('[data-testid="bank-otp-banner"]'));
}

export function subscribeRunActivity(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

if (typeof window !== "undefined") {
  window.__salefoxRunActive = false;
  window.__salefoxBankOtpVisible = false;
}
