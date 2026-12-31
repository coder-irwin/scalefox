// 31 Dec 2026 (owner): the delivery PIN typed next to the search box. Each store's own delivery check is asked for it
// during the search (backend pin_check.py). Remembered on this computer; first default = the first saved address.
const KEY = "scalefox.searchPin";

export function isValidPin(pin) {
  return /^[1-9]\d{5}$/.test(String(pin || "").trim());
}

export function readSearchPin() {
  try {
    const v = window.localStorage.getItem(KEY) || "";
    return isValidPin(v) ? v : "";
  } catch {
    return "";
  }
}

export function saveSearchPin(pin) {
  try {
    if (isValidPin(pin)) window.localStorage.setItem(KEY, String(pin).trim());
  } catch {
    /* private mode: not remembered */
  }
}

// One line per verdict, shown on each result card. status: delivers | no_delivery | out_of_stock | unknown
export function pinLine(pinCheck) {
  if (!pinCheck || !pinCheck.pin) return null;
  const { pin, status, words, store } = pinCheck;
  if (status === "delivers") return { kind: "ok", text: `Delivers to ${pin}${words ? ` · ${words}` : ""}` };
  if (status === "no_delivery") return { kind: "bad", text: `Doesn't deliver to ${pin}${words ? ` · ${store}: "${words}"` : ""}` };
  if (status === "out_of_stock") return { kind: "bad", text: `Out of stock for ${pin}${words ? ` · ${store}: "${words}"` : ""}` };
  return { kind: "unknown", text: `Delivery to ${pin} not checked${words ? ` · ${words}` : ""}` };
}
