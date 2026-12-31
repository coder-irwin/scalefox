import { useMemo, useState } from "react";
import { relevance } from "../services/relevance";
import { addPriceWatch, storeKeyFor, WATCHABLE_STORES } from "../services/priceWatchService";

// 17 Dec 2026 (owner): one click watches this phone on every ordering store it is listed on (the cheapest listing per
// store); the 30-minute price check then covers all of them and the dashboard shows a drop on any store.
function WatchAllButton({ group }) {
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);
  const targets = useMemo(() => {
    const best = new Map();
    for (const p of group.items) {
      const key = storeKeyFor(p);
      if (!WATCHABLE_STORES.has(key) || !(p.priceNum > 0)) continue;
      if (!best.has(key) || p.priceNum < best.get(key).priceNum) best.set(key, p);
    }
    return [...best.values()];
  }, [group]);
  if (!targets.length) return null;
  const run = async () => {
    setBusy(true);
    const ok = []; const failed = [];
    for (const p of targets) {
      try { await addPriceWatch(p); ok.push(p.sourceName || p.channel); }
      catch (err) { failed.push(`${p.sourceName || p.channel}: ${err.message}`); }
    }
    setBusy(false);
    setMsg(`Price alert on for ${ok.length} store${ok.length === 1 ? "" : "s"}${ok.length ? ` (${ok.join(", ")})` : ""}` +
      (failed.length ? `; not added: ${failed.join("; ")}` : "") + ". Checked every 30 minutes.");
  };
  return (
    <>
      <button type="button" className="ce-linkbtn" disabled={busy} onClick={run} title="Alert me if the price drops on any store">
        🔔 Watch price on {targets.length} store{targets.length > 1 ? "s" : ""}
      </button>
      {msg && <div className="mg-meta" role="status">{msg}</div>}
    </>
  );
}

// One card per product model (all stores, colours and storages of that model together). The backend tags every
// listing with _model_key / _model_name (product_identity.py), so grouping here is exact, not a title guess.
const inr = (n) => `₹${Math.round(n).toLocaleString("en-IN")}`;
const gb = (g) => (g >= 1024 ? `${g / 1024} TB` : `${g} GB`);

export default function ModelGroupGrid({ products, onCompare, onShowListings, query = "" }) {
  const groups = useMemo(() => {
    const map = new Map();
    for (const p of products) {
      const key = p.modelKey || `title:${(p.name || "").toLowerCase()}`;
      if (!map.has(key)) map.set(key, { key, name: p.modelName || p.name, items: [] });
      map.get(key).items.push(p);
    }
    return [...map.values()]
      .map((g) => {
        const priced = g.items.filter((p) => p.priceNum > 0).sort((a, b) => a.priceNum - b.priceNum);
        // 31 Dec 2026 (live, 'iphone 13'): 'from ₹39,990' came from an out-of-stock listing; the price shown is the
        // cheapest listing a store can sell now, and a model no store has in stock says so.
        const inStock = priced.filter((p) => p.inStock !== false);
        return {
          ...g,
          cheapest: inStock[0] || priced[0] || g.items[0],
          inStockCount: g.items.filter((p) => p.inStock !== false).length,
          // 31 Dec 2026: listings whose store said it does not deliver to the search PIN (pin_check.py)
          noDeliveryCount: g.items.filter((p) => p.pinCheck && p.pinCheck.status === "no_delivery").length,
          pin: (g.items.find((p) => p.pinCheck && p.pinCheck.pin) || {}).pinCheck?.pin || "",
          stores: [...new Set(g.items.map((p) => p.sourceName || p.channel))],
          colours: new Set(g.items.map((p) => p.colour).filter(Boolean)).size,
          sizes: [...new Set(g.items.map((p) => p.storageGB).filter(Boolean))].sort((a, b) => a - b),
          related: g.items.every((p) => p.matchType === "related"),
          score: relevance(g.name, query),
        };
      })
      .sort((a, b) => a.related - b.related || b.score - a.score || b.stores.length - a.stores.length
        || (a.cheapest.priceNum || 0) - (b.cheapest.priceNum || 0));
  }, [products, query]);

  return (
    <div className="product-grid">
      {groups.map((g) => (
        <div key={g.key} className="mg-card" data-model-key={g.key}>
          {g.cheapest.image && <img src={g.cheapest.image} alt="" loading="lazy" />}
          <div className="mg-name">{g.name}</div>
          {g.inStockCount === 0 ? (
            <div className="mg-price mg-oos" role="status">
              {g.noDeliveryCount > 0 && g.pin
                ? `Not available for ${g.pin} on any store (out of stock or not delivered there)`
                : "Out of stock on every store"}{g.cheapest.priceNum > 0 ? ` (was ${inr(g.cheapest.priceNum)})` : ""}
            </div>
          ) : g.cheapest.priceNum > 0 && (
            <div className="mg-price">
              from {inr(g.cheapest.priceNum)} <span className="mg-meta">on {g.cheapest.sourceName}</span>
            </div>
          )}
          <div className="mg-meta">
            {g.items.length} listing{g.items.length > 1 ? "s" : ""} · {g.stores.length} store{g.stores.length > 1 ? "s" : ""}
            {g.colours ? ` · ${g.colours} colour${g.colours > 1 ? "s" : ""}` : ""}
            {g.sizes.length ? ` · ${g.sizes.map(gb).join(" / ")}` : ""}
            {g.related ? " · related (not the searched product)" : ""}
            {g.inStockCount > 0 && g.inStockCount < g.items.length
              ? ` · ${g.items.length - g.inStockCount} ${g.noDeliveryCount > 0 && g.pin ? `not available for ${g.pin}` : "out of stock"}` : ""}
          </div>
          <div className="mg-stores">{g.stores.map((s) => <span key={s}>{s}</span>)}</div>
          <button type="button" className="mg-compare" onClick={() => onCompare(g.cheapest)}>
            Compare on all stores
          </button>
          <button type="button" className="ce-linkbtn" onClick={() => onShowListings(g)}>
            See the {g.items.length} listing{g.items.length > 1 ? "s" : ""}
          </button>
          <WatchAllButton group={g} />
        </div>
      ))}
    </div>
  );
}
