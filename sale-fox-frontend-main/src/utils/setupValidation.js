// 27 Dec 2026 (public app step 11): field checks for Account Setup and the first-run wizard. Same rules and words as
// account_setup.py (phone_problem, email_problem, login_problem, pin_problem, gstin_problem, expiry_problem,
// card_number_problem), so a mistake shows while typing and the server says the same thing if it gets through.
// Each function returns "" when the value is fine, else a message for the person.

export const MOBILE_ONLY_STORES = ["jiomart", "croma", "reliance"];
const STORE_NAMES = { jiomart: "JioMart", croma: "Croma", reliance: "Reliance Digital" };

export function phoneProblem(value) {
  let digits = String(value || "").replace(/\D/g, "");
  if (digits.length === 12 && digits.startsWith("91")) digits = digits.slice(2);
  if (digits.length !== 10) return "Enter a 10-digit mobile number (without +91 or 0 in front).";
  if (!/^[6-9]/.test(digits)) return "An Indian mobile number starts with 6, 7, 8 or 9.";
  return "";
}

export function emailProblem(value) {
  return /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(String(value || "").trim()) ? "" : "Enter an email address like name@example.com.";
}

export function loginProblem(value, store = "") {
  const text = String(value || "").trim();
  if (!text) return "Enter the mobile number or email you sign in to the store with.";
  if (text.includes("@")) {
    if (MOBILE_ONLY_STORES.includes(store)) {
      return `${STORE_NAMES[store] || store} signs in with a mobile number + OTP: enter the 10-digit mobile number.`;
    }
    return emailProblem(text);
  }
  return phoneProblem(text);
}

export function pinProblem(value) {
  return /^[1-9]\d{5}$/.test(String(value || "").replace(/\s/g, "")) ? "" : "Enter the 6-digit PIN code (it does not start with 0).";
}

const GST_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ";
// Same rules as accounts.py: format + check character, so a mistyped GSTIN is caught while typing.
export function isValidGstin(value) {
  const g = String(value || "").replace(/\s+/g, "").toUpperCase();
  if (!/^[0-3][0-9][A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$/.test(g)) return false;
  let total = 0;
  for (let i = 0; i < 14; i += 1) {
    const v = GST_CHARS.indexOf(g[i]) * (i % 2 ? 2 : 1);
    total += Math.floor(v / 36) + (v % 36);
  }
  return GST_CHARS[(36 - (total % 36)) % 36] === g[14];
}

export function gstinProblem(value) {
  const g = String(value || "").replace(/\s+/g, "").toUpperCase();
  if (g.length !== 15) return "A GSTIN has 15 characters (for example 07ABCDE1234F1Z5).";
  return isValidGstin(g) ? "" : "This GSTIN is not valid: check each character (the last one is a check character).";
}

export function luhnOk(digits) {
  let sum = 0;
  for (let i = 0; i < digits.length; i += 1) {
    let d = Number(digits[digits.length - 1 - i]);
    if (i % 2) { d *= 2; if (d > 9) d -= 9; }
    sum += d;
  }
  return sum % 10 === 0;
}

export function cardNumberProblem(value) {
  const digits = String(value || "").replace(/\D/g, "");
  if (digits.length < 12 || digits.length > 19) return "A card number has 12-19 digits (most have 16).";
  return luhnOk(digits) ? "" : "That card number is not valid (check the digits).";
}

// "MM/YY" (or MM/YYYY); `now` is for tests.
export function expiryProblem(value, now = new Date()) {
  let digits = String(value || "").replace(/\D/g, "");
  if (digits.length === 6) digits = digits.slice(0, 2) + digits.slice(4);
  if (digits.length !== 4) return "Enter the expiry as MM/YY (for example 08/29).";
  const month = Number(digits.slice(0, 2));
  const year = 2000 + Number(digits.slice(2));
  if (month < 1 || month > 12) return "The expiry month must be 01-12.";
  if (year < now.getFullYear() || (year === now.getFullYear() && month < now.getMonth() + 1)) {
    return "This card has expired (the expiry month has passed).";
  }
  return "";
}
