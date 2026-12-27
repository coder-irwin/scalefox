// 28 Dec 2026 (live test G): the first "Check" of a copied profile took 85-95 s (Chrome's first launch of that profile),
// so the old fixed 90 s fetch timeout said "signal timed out" while the backend went on to record signed_in: true.
// POST /api/setup/signin/check answers only when the check is done, and the backend also writes the result into the
// profile's sign-in record (GET /api/setup/overview -> stores[store].profiles[].signin {signed_in, checked_at}).
// So: keep the request open up to a generous ceiling and, after a short while, also read that record; whichever has
// the answer first wins. Pure logic (no React, no fetch) so plain node can check it: tests/signinCheck.check.mjs.

export const CHECK_CEILING_MS = 240000;   // 4 min: well past the slowest first launch seen (95 s)
export const CHECK_SLOW_AFTER_MS = 15000; // a warm profile answers in ~10-20 s
export const CHECK_POLL_MS = 5000;
export const STILL_CHECKING_TEXT = "Still checking… (the first check of a profile can take up to ~3 min)";

// The request itself was lost (our own timeout, an abort, or no connection), not refused by the server.
export const isLostRequest = (err) =>
  Boolean(err) && (err.name === "TimeoutError" || err.name === "AbortError" || err instanceof TypeError);

// A sign-in record written after the check started (checked_at differs from the one seen before pressing Check).
export function recordedResult(signin, baseline = "") {
  const at = String(signin?.checked_at || "");
  if (!at || at === String(baseline || "")) return null;
  return { signed_in: Boolean(signin.signed_in), checked_at: at, ...(signin.address ? { address: signin.address } : {}), recorded: true };
}

const realSleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// request(): the POST (resolves with {signed_in, ...} or rejects); readSignin(): the profile's current sign-in record.
export async function waitForSigninCheck({
  request, readSignin, baseline = "", onSlow,
  ceilingMs = CHECK_CEILING_MS, slowAfterMs = CHECK_SLOW_AFTER_MS, pollMs = CHECK_POLL_MS,
  sleep = realSleep, now = Date.now,
}) {
  const start = now();
  let settled = null;
  const pending = Promise.resolve().then(request).then(
    (value) => { settled = { ok: true, value }; },
    (error) => { settled = { ok: false, error }; },
  );
  let slowSaid = false;
  for (;;) {
    await Promise.race([pending, sleep(pollMs)]);
    if (settled?.ok) return settled.value;
    if (settled && !isLostRequest(settled.error)) throw settled.error; // the server said no (busy store, unknown profile)
    const elapsed = now() - start;
    if (!slowSaid && elapsed >= slowAfterMs) {
      slowSaid = true;
      onSlow?.();
    }
    if (settled || elapsed >= slowAfterMs) {
      let rec = null;
      try {
        rec = recordedResult(await readSignin(), baseline);
      } catch {
        /* the app is busy or restarting: try again next round */
      }
      if (rec) return rec;
    }
    if (elapsed >= ceilingMs) {
      const err = new Error(`The check did not finish in ${Math.round(ceilingMs / 60000)} minutes. The profile may still be `
        + "opening: wait a minute, then press Check again.");
      err.name = "CheckCeiling";
      throw err;
    }
  }
}
