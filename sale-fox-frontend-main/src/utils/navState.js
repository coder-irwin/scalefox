// 28 Dec 2026 (supervisor H16, content_positions.json / sidebar_check.json): which page shows the big search hero, and
// which left-menu item is lit. Pure (no React) so plain node checks it: tests/navState.check.mjs.

// The ~640 px search hero belongs to the search / store pages. On Orders, Store Health, Price Alerts, Settings, Sellers
// (and Setup / Admin / Payment tests) it pushed the page's own heading to y~747, below a 1366x768 or 1280x600 screen.
export const HERO_TABS = new Set([
  "Dashboard", "All Products", "Search Results", "Price Comparison",
  "Flipkart", "Flipkart Deals", "Amazon", "Amazon Deals",
]);
export const showsSearchHero = (tab) => HERO_TABS.has(tab);

// The store items in the left menu open "All Products" filtered to that store (App's onSelectItem); the hero's store
// pills use the scraper names ("Reliance Digital"; older saved views may hold "Reliance").
const STORE_MENU_ITEM = {
  amazon: "Amazon", flipkart: "Flipkart", croma: "Croma", jiomart: "JioMart",
  reliance: "Reliance Digital", "reliance digital": "Reliance Digital",
};

// The one menu item for the open page. Was: the selected store, matched loosely ("Amazon" also lit "Amazon Deals"
// = Lightning Deals, and on Orders the last store chosen stayed lit).
export function activeMenuItem(activeTab, selectedPlatform) {
  if (activeTab === "All Products" || activeTab === "Search Results") {
    return STORE_MENU_ITEM[String(selectedPlatform || "").trim().toLowerCase()] || "All Products";
  }
  return activeTab || "";
}
