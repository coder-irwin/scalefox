// Checks for src/utils/signinCheck.js (no JS test runner in this project). Run: node tests/signinCheck.check.mjs
import assert from "node:assert/strict";
import { isLostRequest, recordedResult, waitForSigninCheck } from "../src/utils/signinCheck.js";

let passed = 0;
const t = async (name, fn) => { await fn(); passed += 1; console.log(`ok - ${name}`); };

// A fake clock: sleep(ms) advances time at once (then yields one macrotask, as a real timer would), so a 4 min wait
// runs instantly.
function clock() {
  let at = 0;
  return { now: () => at, sleep: (ms) => { at += ms; return new Promise((r) => setImmediate(r)); }, get at() { return at; } };
}
const timeoutError = () => Object.assign(new Error("signal timed out"), { name: "TimeoutError" });
const never = () => new Promise(() => {});

await t("isLostRequest: timeout / abort / network lost, not a server refusal", () => {
  assert.equal(isLostRequest(timeoutError()), true);
  assert.equal(isLostRequest(Object.assign(new Error("x"), { name: "AbortError" })), true);
  assert.equal(isLostRequest(new TypeError("Failed to fetch")), true);
  assert.equal(isLostRequest(new Error("A Amazon checkout is running")), false);
  assert.equal(isLostRequest(null), false);
});

await t("recordedResult: only a record written after the check started", () => {
  assert.equal(recordedResult({}, ""), null);
  assert.equal(recordedResult({ signed_in: true, checked_at: "2026-12-28 01:00:00" }, "2026-12-28 01:00:00"), null);
  assert.deepEqual(recordedResult({ signed_in: true, checked_at: "2026-12-28 02:00:15" }, "2026-12-28 01:00:00"),
    { signed_in: true, checked_at: "2026-12-28 02:00:15", recorded: true });
  assert.equal(recordedResult({ signed_in: false, checked_at: "2026-12-28 02:00:15" }, "").signed_in, false);
});

await t("fast answer: the POST result is returned, no 'still checking', no record read", async () => {
  const c = clock();
  let slow = 0, reads = 0;
  const res = await waitForSigninCheck({ request: async () => ({ signed_in: true }), readSignin: async () => { reads += 1; return {}; },
    onSlow: () => { slow += 1; }, sleep: c.sleep, now: c.now });
  assert.deepEqual(res, { signed_in: true });
  assert.equal(slow, 0);
  assert.equal(reads, 0);
});

await t("live test G: a 95 s first check is not a failure (record read while the POST is still open)", async () => {
  const c = clock();
  let slow = 0;
  const res = await waitForSigninCheck({
    request: never, baseline: "2026-12-15 10:00:00",
    readSignin: async () => (c.at >= 95000 ? { signed_in: true, checked_at: "2026-12-28 02:00:15" } : { signed_in: false, checked_at: "2026-12-15 10:00:00" }),
    onSlow: () => { slow += 1; }, sleep: c.sleep, now: c.now,
  });
  assert.equal(res.signed_in, true);
  assert.equal(res.recorded, true);
  assert.equal(slow, 1, "'Still checking' shown once");
  assert.ok(c.at >= 95000 && c.at < 240000);
});

await t("the old 90 s timeout firing still ends with the recorded result", async () => {
  const c = clock();
  let fail;
  const sleep = (ms) => { const p = c.sleep(ms); if (c.at >= 90000 && fail) { fail(timeoutError()); fail = null; } return p; };
  const res = await waitForSigninCheck({
    request: () => new Promise((_, reject) => { fail = reject; }),
    readSignin: async () => (c.at >= 100000 ? { signed_in: true, checked_at: "2026-12-28 02:00:15" } : {}),
    sleep, now: c.now,
  });
  assert.equal(res.signed_in, true);
  assert.ok(c.at >= 100000);
});

await t("a server refusal is shown at once (not turned into polling)", async () => {
  const c = clock();
  await assert.rejects(waitForSigninCheck({ request: async () => { throw new Error("A Amazon checkout is running; try again when it has finished."); },
    readSignin: async () => ({}), sleep: c.sleep, now: c.now }), /checkout is running/);
  assert.ok(c.at <= 5000);
});

await t("no answer at all: stops at the ceiling with a plain message", async () => {
  const c = clock();
  await assert.rejects(waitForSigninCheck({ request: never, readSignin: async () => ({ checked_at: "old" }), baseline: "old",
    sleep: c.sleep, now: c.now }), (err) => err.name === "CheckCeiling" && /did not finish in 4 minutes/.test(err.message));
  assert.ok(c.at >= 240000 && c.at <= 250000);
});

await t("a failing overview read does not end the wait", async () => {
  const c = clock();
  const res = await waitForSigninCheck({ request: never,
    readSignin: async () => { if (c.at < 60000) throw new TypeError("Failed to fetch"); return { signed_in: false, checked_at: "new" }; },
    sleep: c.sleep, now: c.now });
  assert.equal(res.signed_in, false);
});

console.log(`${passed} checks passed`);
