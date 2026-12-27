// Checks for the 28 Dec 2026 UI-state helpers (no JS test runner in this project). Run: node tests/uiState.check.mjs
//   src/utils/navState.js   - which page shows the search hero, which menu item is lit
//   src/utils/orderUx.js    - order window result banner kind + Buy progress headline
//   src/utils/placeholderImage.js - local "No image" picture
import assert from "node:assert/strict";
import { activeMenuItem, showsSearchHero } from "../src/utils/navState.js";
import { fillProgressHeadline, notificationKind } from "../src/utils/orderUx.js";
import { NO_IMAGE_SRC } from "../src/utils/placeholderImage.js";

let passed = 0;
const t = (name, fn) => { fn(); passed += 1; console.log(`ok - ${name}`); };

t("search hero: search / store pages only", () => {
  for (const tab of ["Dashboard", "All Products", "Search Results", "Price Comparison", "Flipkart", "Flipkart Deals", "Amazon", "Amazon Deals"]) {
    assert.equal(showsSearchHero(tab), true, tab);
  }
  for (const tab of ["Orders", "Store Health", "Wishlist", "Settings", "Sellers", "Setup", "Admin", "Payment tests", "Account Setup", ""]) {
    assert.equal(showsSearchHero(tab), false, tab);
  }
});

t("menu item: the open page, exactly one", () => {
  assert.equal(activeMenuItem("Orders", "JioMart"), "Orders"); // was: JioMart stayed lit on Orders
  assert.equal(activeMenuItem("Store Health", "Amazon"), "Store Health");
  assert.equal(activeMenuItem("Amazon Deals", "Amazon"), "Amazon Deals"); // was: Amazon Store + Lightning Deals
  assert.equal(activeMenuItem("All Products", "Amazon"), "Amazon");
  assert.equal(activeMenuItem("All Products", "Flipkart"), "Flipkart");
  assert.equal(activeMenuItem("All Products", "Reliance Digital"), "Reliance Digital");
  assert.equal(activeMenuItem("All Products", "Reliance"), "Reliance Digital");
  assert.equal(activeMenuItem("All Products", "All 10 Stores"), "All Products");
  assert.equal(activeMenuItem("All Products", "Samsung"), "All Products"); // brand stores have no menu item
  assert.equal(activeMenuItem("Search Results", "Croma"), "Croma");
  assert.equal(activeMenuItem("Setup", "Amazon"), "Setup");
});

t("banner kind: COD not available is never 'COD CONFIRMED' (live test H)", () => {
  assert.equal(notificationKind({ status: "COD not available", reason: "Cash on Delivery not available (profile 1, 1 unit)." }), "alert");
  assert.equal(notificationKind({ status: "Order Confirmed (Cash on Delivery)", reason: "Amazon order confirmed! Order ID: 1." }), "cod_confirmed");
  assert.equal(notificationKind({ status: "Place Order clicked - confirmation not seen", reason: "Cash on Delivery was selected" }), "alert");
  assert.equal(notificationKind({ status: "Awaiting UPI payment", reason: "Scan the QR" }), "upi");
  assert.equal(notificationKind({ status: "Rehearsal passed", reason: "reached 'Pay with UPI'" }), "upi");
  assert.equal(notificationKind({ status: "Card declined", reason: "UPI next?" }), "alert");
  assert.equal(notificationKind({ status: "Cart empty", reason: "UPI" }), "alert");
  assert.equal(notificationKind(null), "alert");
});

t("Buy progress headline: a Test-only run counts rehearsed units (live test H)", () => {
  // shot 26: "0 of 1 units · REHEARSED ... All 1 units rehearsed"
  assert.equal(fillProgressHeadline({ rehearsal: true, total_units: 1, units_done: 0, fill: { remaining: 0 } }),
    "1 of 1 units rehearsed (nothing ordered)");
  assert.equal(fillProgressHeadline({ rehearsal: true, total_units: 5, units_done: 0, fill: { remaining: 2 } }),
    "3 of 5 units rehearsed (nothing ordered)");
  assert.equal(fillProgressHeadline({ rehearsal: true, total_units: 2, fill: {} }), "0 of 2 units rehearsed (nothing ordered)");
  assert.equal(fillProgressHeadline({ rehearsal: false, total_units: 3, units_done: 2, fill: { remaining: 1 } }), "2 of 3 units");
  assert.equal(fillProgressHeadline({ total_units: 1 }), "0 of 1 units");
});

t("No-image picture is local (no third-party request)", () => {
  assert.match(NO_IMAGE_SRC, /^data:image\/svg\+xml,/);
  assert.doesNotMatch(NO_IMAGE_SRC, /placehold\.co/);
});

console.log(`${passed} checks passed`);
