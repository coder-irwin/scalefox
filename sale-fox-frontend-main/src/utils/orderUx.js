// 18 Dec 2026 (owner, Phase 0 UX): pure helpers for the order window, the Orders page and Account Setup.
// No React and no network here, so every rule can be checked with plain node. Fields the backend is adding
// today (error_code, money_state, store_words, next_action, profile_name, person, preflight extras) are all
// optional: every helper works with rows that do not have them yet.

// ---------------------------------------------------------------- remembered choices (per store, this browser)
const storage = () => {
  try {
    return globalThis.localStorage || null;
  } catch {
    return null;
  }
};
export const lastUsedKey = (kind, store) => `salefox:last-${kind}:${store || "any"}`;
export function readLast(kind, store) {
  try {
    return storage()?.getItem(lastUsedKey(kind, store)) || "";
  } catch {
    return "";
  }
}
export function writeLast(kind, store, value) {
  try {
    if (value) storage()?.setItem(lastUsedKey(kind, store), String(value));
  } catch {
    /* private mode / storage full: the default simply falls back next time */
  }
}

// ---------------------------------------------------------------- order window defaults
// Deliver to: the address used last on this store, else the first saved one, else "" (no address book yet).
export function pickDefaultAddress(addresses, lastId) {
  const ids = (addresses || []).map((a) => a && a.id).filter(Boolean);
  if (lastId && ids.includes(lastId)) return lastId;
  return ids[0] || "";
}

// Payment: the method used last on this store; never a silent Cash on Delivery (it places the order at once).
// Without a remembered method: UPI (the store's QR, needs nothing saved), else the first non-COD method.
export function pickDefaultPaymentMethod(methods, last) {
  const list = (methods || []).filter(Boolean);
  if (last && list.includes(last)) return last;
  if (list.includes("upi")) return "upi";
  return list.find((m) => m !== "cod") || list[0] || "";
}

// ---------------------------------------------------------------- profile names and states
const DEFAULT_LABEL_RE = /^(profile|account)\s*\d+$|^[a-z .]+ id \d+$/i;
// The nickname a person gave the profile ('name' from the backend, else the Setup 'label'); "" for the defaults
// the app fills in by itself ("Profile 3", "Amazon ID 3").
export function profileNick(p) {
  if (!p) return "";
  const raw = String(p.profile_name || p.name || p.label || "").trim();
  return raw && !DEFAULT_LABEL_RE.test(raw) ? raw : "";
}
export function profileTitle(p, account) {
  const acc = account ?? p?.account;
  const nick = profileNick(p);
  return nick ? `${nick} (#${acc})` : `Profile ${acc}`;
}

const isFalse = (...values) => values.some((v) => v === false);
// One profile's state before Buy, from /preflight (signed_in, skipped, skip_until, skip_reason) plus optional extras.
// ready = the run may use it (the backend skips signed-out / skip-listed profiles itself).
export function profileState(p, method = "") {
  if (!p) return { ready: false, key: "unknown", text: "not set up" };
  const notes = [];
  if (p.skipped) {
    return { ready: false, key: "skipped", text: `skipped${p.skip_until ? ` until ${p.skip_until}` : ""}`,
      why: String(p.skip_reason || "").slice(0, 90) };
  }
  if (p.signed_in === false) {
    return { ready: false, key: "signed_out", text: "signed out", why: p.signin_checked_at ? `checked ${p.signin_checked_at}` : "" };
  }
  if (isFalse(p.address_ok, p.has_address, p.address_saved)) {
    return { ready: false, key: "no_address", text: "no address", why: String(p.address_note || "") };
  }
  if (isFalse(p.email_ok, p.has_email, p.contact_email_ok) || p.needs_email === true) {
    return { ready: false, key: "no_email", text: "no email", why: "the store's address form needs a contact email" };
  }
  if (["cards", "card", "credit_debit", "emi"].includes(method) && isFalse(p.card_saved, p.card_ok)) {
    notes.push("card not saved");
  }
  if (typeof p.ready === "boolean" && !p.ready) {
    return { ready: false, key: "not_ready", text: String(p.state || p.reason || "not ready") };
  }
  const base = p.signed_in === true ? "signed in" : "not checked";
  return { ready: true, key: notes.length ? "card_not_saved" : (p.signed_in === true ? "signed_in" : "unchecked"),
    text: [base, ...notes].join(" · "), why: notes.length ? "the app types the card into the store's form" : "" };
}

// "Profiles: X of Y ready" over the profiles the run would use.
export function profilesSummary(profiles, method = "") {
  const list = profiles || [];
  const ready = list.filter((p) => profileState(p, method).ready).length;
  return { ready, total: list.length };
}

// ---------------------------------------------------------------- store warnings: at most N lines that matter now
const METHOD_RE = {
  cod: /cash on delivery|\bcod\b/i,
  upi: /\bupi\b/i,
  cards: /\bcards?\b|\bcvv\b/i,
  card: /\bcards?\b|\bcvv\b/i,
  emi: /\bemi\b|\bcards?\b/i,
  netbanking: /net ?banking/i,
};
const ANY_METHOD_RE = /cash on delivery|\bcod\b|\bupi\b|\bcards?\b|net ?banking|\bemi\b/i;
const QTY_RE = /per order|quantity|\bunits?\b|limit|caps?\b|\bmax/i;
export function noteScore(note, { method = "", gst = false, quantity = 1 } = {}) {
  const text = String(note || "");
  let score = 0;
  const own = METHOD_RE[method];
  const mentionsOwn = Boolean(own && own.test(text));
  if (mentionsOwn) score += 3;
  else if (ANY_METHOD_RE.test(text)) score -= 2; // about another payment method
  if (/\bgst/i.test(text)) score += gst ? 3 : -2;
  if (quantity > 1 && QTY_RE.test(text)) score += 2;
  return score;
}
export function pickNotes(notes, ctx = {}, max = 2) {
  const list = (notes || []).map((text, i) => ({ text, i, score: noteScore(text, ctx) }));
  const top = list.filter((n) => n.score > 0).sort((a, b) => b.score - a.score || a.i - b.i).slice(0, max);
  const shown = new Set(top.map((n) => n.i));
  return { top: top.map((n) => n.text), rest: list.filter((n) => !shown.has(n.i)).map((n) => n.text) };
}

// ---------------------------------------------------------------- reasons, money and next steps
export const REASON_LABELS = {
  BANK_INSUFFICIENT_FUNDS: "Bank refused: insufficient balance",
  BANK_PENDING: "Payment pending at the bank",
  OTP_INVALID: "Bank OTP wrong",
  OTP_TIMEOUT: "Bank OTP not entered in time",
  ACS_TIMEOUT: "Bank page not responding",
  CARD_NOT_ENABLED: "Card not enabled for online use",
  CARD_DECLINED: "Card declined by the bank",
  BANK_DOWN: "Bank unavailable",
  UPI_EXPIRED: "UPI request expired",
  UPI_FAILED: "UPI payment failed",
  UPI_LIMIT: "Above the UPI limit",
  UNPAID_ORDER: "Order open, not paid",
  COD_UNAVAILABLE: "Cash on Delivery not available",
  QTY_LIMIT: "Store quantity limit",
  NOT_SERVICEABLE: "Not deliverable to the address",
  OUT_OF_STOCK: "Out of stock",
  ADDRESS_MISSING: "Address missing on the profile",
  PRICE_CHANGED: "Price changed",
  SIGNED_OUT: "Profile signed out",
  CAPTCHA: "Captcha",
  STORE_DOWN: "Store not answering",
  CARD_NOT_SAVED: "Card not saved on the store",
  STOPPED_AT_BANK: "Stopped at the bank step",
  UNKNOWN: "Unknown",
};
export const reasonLabel = (code) => (code ? REASON_LABELS[code] || String(code).replace(/_/g, " ").toLowerCase() : "");

export const MONEY_LABELS = { not_paid: "Not paid", paid: "Paid", pending: "Payment pending", refund_due: "Refund due", unknown: "" };
export const moneyLabel = (state) => MONEY_LABELS[state] ?? "";
const MONEY_SENTENCE = {
  not_paid: "Nothing was paid.",
  pending: "Payment pending at the bank: do not pay again.",
  refund_due: "A refund is due.",
  paid: "Paid.",
};

const ACTION_KINDS = ["next_card", "use_upi", "profiles", "signin", "orders", "retry", "none"];
const CARD_CODES = ["BANK_INSUFFICIENT_FUNDS", "CARD_DECLINED", "CARD_NOT_ENABLED", "CARD_NOT_SAVED", "OTP_INVALID"];
// next_action (text, or {kind,label}) -> one button the order window can act on by itself.
// kinds: next_card | use_upi | profiles | signin | orders | retry | none
export function actionFromNextAction(nextAction, errorCode = "") {
  if (nextAction && typeof nextAction === "object") {
    const kind = nextAction.kind || nextAction.code || "";
    return { kind: ACTION_KINDS.includes(kind) ? kind : "none", label: String(nextAction.label || nextAction.text || "") };
  }
  const text = String(nextAction || "");
  const label = text;
  if (/another card|other card|different card|next card/i.test(text) || (!text && CARD_CODES.includes(errorCode))) return { kind: "next_card", label };
  if (/\bupi\b/i.test(text) && !/upi (request|qr) expired|new qr/i.test(text)) return { kind: "use_upi", label };
  if (/sign ?in/i.test(text) || (!text && errorCode === "SIGNED_OUT")) return { kind: "signin", label };
  if (/split|other profiles|more profiles|across profiles/i.test(text) || (!text && errorCode === "QTY_LIMIT")) return { kind: "profiles", label };
  if (/cancel|my orders|orders page|check (it )?on|find it|do not pay again/i.test(text)
      || (!text && ["UNPAID_ORDER", "BANK_PENDING", "STOPPED_AT_BANK", "ACS_TIMEOUT"].includes(errorCode))) return { kind: "orders", label };
  if (/retry|try again|new qr|in \d+ ?min/i.test(text) || (!text && ["STORE_DOWN", "UPI_EXPIRED", "BANK_DOWN"].includes(errorCode))) return { kind: "retry", label };
  return { kind: "none", label };
}

// The next real (non-test) card after the current one, or -1.
export function nextCardIndex(cards, current) {
  const list = cards || [];
  for (let step = 1; step < list.length; step += 1) {
    const i = (current + step) % list.length;
    if (list[i] && !list[i].test && list[i].last4 !== list[current]?.last4) return i;
  }
  return -1;
}

const firstSentence = (text, max = 160) => {
  const s = String(text || "").replace(/\s+/g, " ").trim();
  const cut = s.match(/^.*?[.!?](\s|$)/);
  return (cut ? cut[0].trim() : s).slice(0, max);
};

// The row of this run that explains its end: the newest one with a reason, else the newest one.
export function outcomeRow(rows, batchId) {
  const mine = (rows || []).filter((r) => batchId && String(r.batch || "") === String(batchId));
  mine.sort((a, b) => String(b.recorded_at || "").localeCompare(String(a.recorded_at || "")));
  return mine.find((r) => r.next_action || r.error_code || r.store_words) || mine[0] || null;
}

// One plain sentence + one next-step action for the end of a run.
export function runOutcome(batch, row, { cards = [], cardIndex = 0, storeName = "The store" } = {}) {
  if (!batch || ["idle", "running", "paused"].includes(batch.status)) return null;
  const done = Number(batch.units_done || 0);
  const total = Number(batch.total_units || 0);
  if (batch.rehearsal || batch.status === "rehearsed") {
    return { tone: "ok", sentence: `Test finished: ${firstSentence(batch.message) || "every order reached its final step"} Nothing was ordered.`,
      action: { kind: "none", label: "" } };
  }
  if (batch.status === "completed" && total && done >= total && !(row && row.error_code)) {
    const ids = row && row.order_id ? ` (order ${row.order_id})` : "";
    return { tone: "ok", sentence: `Done: ${done} of ${total} unit${total === 1 ? "" : "s"} ordered on ${storeName}${ids}.`,
      action: { kind: "orders", label: "See it on the Orders page" } };
  }
  const code = row?.error_code || "";
  const last4 = row?.card_last4 || "";
  let what;
  if (code === "BANK_INSUFFICIENT_FUNDS" || code === "CARD_DECLINED" || code === "CARD_NOT_ENABLED") {
    const why = code === "BANK_INSUFFICIENT_FUNDS" ? "insufficient balance" : code === "CARD_NOT_ENABLED" ? "card not enabled for online use" : "declined";
    what = `Bank refused ${last4 ? `card ••${last4}` : "the card"} (${why})`;
  } else if (code && REASON_LABELS[code]) {
    what = `${storeName}: ${REASON_LABELS[code].charAt(0).toLowerCase()}${REASON_LABELS[code].slice(1)}`;
  } else {
    what = firstSentence(row?.status_title && row.status_title !== "Failed" ? row.status_title : row?.details || batch.message)
      || `${storeName}: ${batch.status}`;
  }
  const words = row?.store_words ? ` ${storeName} says: "${String(row.store_words).slice(0, 120)}".` : "";
  const money = MONEY_SENTENCE[row?.money_state] ? ` ${MONEY_SENTENCE[row.money_state]}` : "";
  const progress = total ? ` ${done} of ${total} unit${total === 1 ? "" : "s"} done.` : "";
  const sentence = `${what.replace(/[.\s]+$/, "")}.${words}${money}${progress}`.replace(/\s+/g, " ").trim();
  let action = actionFromNextAction(row?.next_action, code);
  if (action.kind === "next_card") {
    const idx = nextCardIndex(cards, cardIndex);
    action = idx >= 0
      ? { kind: "next_card", label: `Use another card (••${cards[idx].last4})`, cardIndex: idx }
      : { kind: "none", label: action.label || "No other card saved: add one in Account Setup → Cards" };
  } else if (!action.label) {
    action.label = { use_upi: "Pay by UPI instead", profiles: "Choose profiles", signin: "Sign in (Account Setup)",
      orders: "Check it on the Orders page", retry: "Try again" }[action.kind] || "";
  }
  return { tone: row?.money_state === "pending" ? "warn" : "bad", sentence, action, nextText: row?.next_action && typeof row.next_action === "string" ? row.next_action : "" };
}

// ---------------------------------------------------------------- Orders page rules
const TEST_STATUS = new Set(["Rehearsed", "Rehearsal passed", "Test only", "Card check passed"]);
export function isTestRun(o) {
  if (!o) return false;
  if (o.rehearsal === true || o.is_test === true || o.test === true) return true;
  if (TEST_STATUS.has(o.status)) return true;
  if (["REHEARSAL", "TEST_ONLY", "CARD_CHECK"].includes(o.error_code)) return true;
  return /\brehearsal\b|test only|card check passed/i.test(`${o.status_title || ""} ${o.details || ""}`);
}

const CLOSED = /cancel|refund|return/i;
const FAILED_STATUSES = new Set(["Failed", "Not placed", "Payment failed", "COD not available", "Cancel not confirmed"]);
export const isFailed = (o) => FAILED_STATUSES.has(o?.status) && o?.status !== "Cancel not confirmed";

// Rows a person must look at: an unpaid / pending order open on the store, a cancel the store did not confirm,
// a refund due, or a failed run the backend left a next step for. Test runs never count.
export function needsAction(o) {
  if (!o || isTestRun(o)) return false;
  if (o.status === "Cancel not confirmed") return true;
  if (o.money_state === "refund_due") return true;
  const closed = o.status === "Cancelled" || CLOSED.test(o.tracking_stage || "");
  if (o.order_id && !closed && (["not_paid", "pending"].includes(o.money_state) || o.status === "Payment pending"
      || String(o.status || "").startsWith("Awaiting") || /payment pending/i.test(o.tracking_stage || ""))) return true;
  return isFailed(o) && Boolean(o.next_action);
}

export const CANCEL_STORES = ["Flipkart", "Amazon", "JioMart", "Croma", "Reliance Digital"];
// The backend cancels any row with an Order ID that is not already cancelled (order_cancel.start).
export function canCancel(o) {
  if (!o || !o.order_id || !CANCEL_STORES.includes(o.store)) return false;
  if (o.status === "Cancelled" || /cancelled|refunded|returned|delivered/i.test(o.tracking_stage || "")) return false;
  return ["Confirmed", "Cancel not confirmed", "Payment pending", "Awaiting confirmation", "Awaiting UPI payment",
    "Awaiting bank login"].includes(o.status) || ["not_paid", "pending"].includes(o.money_state);
}
export const isUnpaidOpen = (o) => Boolean(o && o.order_id && o.status !== "Confirmed"
  && (["not_paid", "pending"].includes(o.money_state) || o.status === "Payment pending" || String(o.status || "").startsWith("Awaiting")));

// 'Get invoice' only where the store issues one: a confirmed or delivered order that was not cancelled / refunded.
export function canInvoice(o) {
  if (!o || !o.order_id || !CANCEL_STORES.includes(o.store)) return false;
  const stage = String(o.tracking_stage || "");
  if (/cancel|refund|return|payment (failed|pending)|not found/i.test(stage)) return false;
  if (/\bdelivered\b/i.test(`${stage} ${o.status}`) && !/not delivered|undelivered/i.test(`${stage} ${o.status}`)) return true;
  return o.status === "Confirmed";
}

// "Asha (Amazon #3)": the person's name across stores, else the profile nickname, else "Amazon #3".
export function personName(o) {
  return String(o?.person || o?.profile_name || "").trim();
}
export function personLabel(o) {
  const who = personName(o);
  const where = `${o?.store || ""} #${o?.account ?? "?"}`.trim();
  return who ? `${who} (${where})` : where;
}
// Filter key: the person across stores when the backend names one, else this store profile.
export const personKey = (o) => personName(o) || `${o?.store || ""} #${o?.account ?? "?"}`.trim();

// ---------------------------------------------------------------- Account Setup: ready summary + keep-alive banner
const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
// "31 of 38 store profiles ready · 4 signed out · 2 unknown (check) · 1 needs a contact email" from /setup/ready summary
export function readySummaryText(s) {
  if (!s || !s.profiles) return "No store profiles set up yet.";
  const parts = [`${s.ready || 0} of ${plural(s.profiles, "store profile")} ready`];
  if (s.signed_out) parts.push(`${s.signed_out} signed out`);
  if (s.stale) parts.push(`${s.stale} unknown (last check over a day ago)`);
  if (s.never_checked) parts.push(`${s.never_checked} never checked`);
  if (s.address_missing) parts.push(`${s.address_missing} without a saved address`);
  if (s.email_missing) parts.push(`${s.email_missing} ${s.email_missing === 1 ? "needs" : "need"} a contact email`);
  if (s.skipped) parts.push(`${s.skipped} skipped for now`);
  return parts.join(" · ");
}

const STORE_TITLES = { amazon: "Amazon", flipkart: "Flipkart", jiomart: "JioMart", croma: "Croma", reliance: "Reliance" };
const hhmm = (t) => { const m = String(t || "").match(/(\d{2}:\d{2})(:\d{2})?$/); return m ? m[1] : String(t || ""); };
// One banner line from GET /setup/keep-signed-in: {tone: ok|warn|bad|info, text}
export function keepAliveBanner(ka) {
  if (!ka) return null;
  const warnings = Array.isArray(ka.warnings) ? ka.warnings : [];
  const last = ka.last_run || null;
  const lastText = last ? `Last sign-in check ${hhmm(last.finished_at || last.started_at)}: ${last.checked || 0} checked, `
    + `${last.still_signed_in || 0} still signed in${last.skipped ? `, ${last.skipped} skipped` : ""}.` : "No sign-in check has run yet.";
  const auto = ka.hours > 0 || ka.scheduler_running ? ` Automatic check every ${ka.hours || "few"} h.` : " Automatic checks are off.";
  // 18 Dec 2026 (by eye): the server sends checking: {} when idle; an empty object is truthy in JS
  if (ka.manual?.running || (ka.checking && ka.checking.store)) {
    return { tone: "info", text: `Checking all sign-ins now${ka.manual?.started_at ? ` (started ${hhmm(ka.manual.started_at)})` : ""}… one profile at a time, hidden; nothing is typed.` };
  }
  if (warnings.length) {
    const list = warnings.slice(0, 4).map((w) => `${STORE_TITLES[w.store] || w.store} #${w.account}${w.checked_at ? ` at ${hhmm(w.checked_at)}` : ""}`).join(", ");
    return { tone: "bad", text: `${plural(warnings.length, "profile")} signed out since the last check (${list}${warnings.length > 4 ? ", …" : ""}): sign in again on the Store accounts tab. ${lastText}` };
  }
  if (last && last.status && !["done", "finished", "ok", "completed"].includes(last.status) && last.reason) {
    return { tone: "warn", text: `${lastText} ${last.reason}${auto}` };
  }
  return { tone: last ? "ok" : "warn", text: `${lastText}${auto}` };
}

// ---------------------------------------------------------------- order window run banners (28 Dec 2026, live test H)
// The result banner's kind from the run's notification. "COD not available" mentions COD but is NOT a confirmed COD
// order: it was shown with a green "COD CONFIRMED" badge. Only "Order Confirmed (Cash on Delivery)"-style titles are.
const COD_WORDS = /\b(cod|cash on delivery)\b/i;
const NOT_DONE_WORDS = /not available|unavailable|not offered|not selected|not seen|not found|not pressed|failed|declined|refused|blocked|error/i;
export function notificationKind(notification) {
  const status = String(notification?.status || "");
  const reason = String(notification?.reason || "");
  if (COD_WORDS.test(status) && /confirm|placed/i.test(status) && !NOT_DONE_WORDS.test(status)) return "cod_confirmed";
  if (!COD_WORDS.test(status) && /\bupi\b/i.test(`${status} ${reason}`) && !/cart|empty|declined/i.test(status)) return "upi";
  return "alert";
}

// Headline of the Buy progress box. A Test-only run orders nothing, so units_done stays 0 ("0 of 1 units ·
// REHEARSED ... All 1 units rehearsed"); it now counts the rehearsed units (total - fill.remaining, the same
// number the backend's own message uses).
export function fillProgressHeadline(batch) {
  const total = Number(batch?.total_units) || 0;
  if (batch?.rehearsal) {
    const left = Number(batch?.fill?.remaining);
    const done = Number.isFinite(left) && batch?.fill?.remaining !== null && batch?.fill?.remaining !== undefined
      ? Math.max(0, Math.min(total, total - left)) : 0;
    return `${done} of ${total} units rehearsed (nothing ordered)`;
  }
  return `${Number(batch?.units_done) || 0} of ${total} units`;
}
