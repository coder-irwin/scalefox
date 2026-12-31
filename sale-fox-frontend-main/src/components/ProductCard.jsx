import React, { useState, useMemo } from "react";
import { addPriceWatch } from "../services/priceWatchService";
import { UNIFIED_API_BASE } from "../services/scrapersConfig";
import { NO_IMAGE_SRC } from "../utils/placeholderImage";
import { pinLine } from "../utils/searchPin";

function ProductCard({
  name,
  image,
  price,
  originalPrice,
  discount,
  rating,
  delivery,
  seller,
  badge,
  badgeType,
  url,
  channel,
  brand,
  sourceName,
  specs,
  pinCheck,
  matchType,
  onOpenOffersModal,
  onCompareEverywhere,
  onOpenBulkAutomation,
  onSelectProduct,
}) {
  const [isWishListed, setIsWishListed] = useState(false);
  // 19 Dec 2026: brand stores (Apple, Samsung, vivo, OPPO, Mi): Test checkout in the store's profile 1 (stops at the
  // store's sign-in page until that profile is signed in; never pays)
  const brandKey = (() => {
    const host = (() => { try { return new URL(url || "").hostname; } catch { return ""; } })();
    if (/(^|\.)apple\.com$/.test(host)) return "apple";
    if (/(^|\.)samsung\.com$/.test(host)) return "samsung";
    if (/(^|\.)vivo\.com$/.test(host)) return "vivo";
    if (/(^|\.)oppo\.com$/.test(host)) return "oppo";
    if (/(^|\.)mi\.com$/.test(host)) return "xiaomi";
    return "";
  })();
  const [brandTest, setBrandTest] = useState(null);
  // 19 Dec 2026: brand stores with a built UPI end (Samsung): after a Test reaches the payment page, the person can
  // place the order with UPI - the store's own "Place Order", then its QR is shown here. Nothing is paid unless scanned.
  const UPI_PLACE_STORES = ["samsung"];
  const runBrandTest = async (event, placeTotal = "") => {
    event.preventDefault();
    event.stopPropagation();
    const placing = Boolean(placeTotal);
    setBrandTest({ state: "running", text: placing ? "Placing the UPI order (QR will be shown; nothing is paid)..." : "Test checkout running (nothing is ordered)..." });
    try {
      const res = await fetch(`${UNIFIED_API_BASE}/brand/${brandKey}/test`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ account: 1, product_url: url, product_name: name, // PIN = the user's first saved address (backend)
          ...(placing ? { payment_method: "upi", place_order: true, confirm_total: placeTotal } : {}) }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `Server returned ${res.status}`);
      for (let i = 0; i < 100; i += 1) {
        await new Promise((r) => setTimeout(r, 3000));
        const st = await (await fetch(`${UNIFIED_API_BASE}/brand/${brandKey}/test`)).json();
        if (st.state === "done" && st.result) {
          const r = st.result;
          const words = r.store_words ? ` (store: "${r.store_words}")` : "";
          const pay = (r.steps || []).find((x) => x.step === "read_payment_methods" && x.data && x.data.methods);
          const methods = pay ? ` Payment options: ${pay.data.methods.map((m) => (typeof m === "string" ? m : m.label || m.name)).filter(Boolean).join(", ")}.` : "";
          const fin = (r.steps || []).find((x) => x.step === "final_review" && x.data);
          const total = fin && fin.data.total ? String(fin.data.total) : "";
          if (r.state === "AWAITING_PAYMENT") {
            setBrandTest({ state: r.state, qr: r.qr || "", text: `Order placed with UPI${r.order_id ? ` - order ${r.order_id}` : ""}. Scan the QR below only if you want to pay; nothing has been paid. Listed in My Orders as "Awaiting UPI payment".` });
            return;
          }
          const head = r.state === "FINAL_STEP" ? "reached the store's payment page (nothing paid)"
            : r.state === "NEEDS_ACCOUNT" ? "reached the store's sign-in page - sign this store's profile 1 in (Account Setup) to go further"
            : `stopped at '${r.stopped_at}' - ${r.state}`;
          setBrandTest({ state: r.state, total: r.state === "FINAL_STEP" && UPI_PLACE_STORES.includes(brandKey) ? total : "",
            text: `${placing ? "Not placed" : "Test"}: ${head}${words}.${methods} ${r.detail && placing ? r.detail : "Nothing was ordered."}` });
          return;
        }
      }
      setBrandTest({ state: "unknown", text: "The test is still running; see Orders → Show test runs." });
    } catch (err) {
      setBrandTest({ state: "error", text: `Could not test: ${err.message}` });
    }
  };
  const [watchMessage, setWatchMessage] = useState("");

  // ♡ = watch this price; alerts appear on the Price Alerts page when it drops.
  const handleWatchPrice = async (event) => {
    event.stopPropagation();
    if (isWishListed) return;
    setWatchMessage("Adding price alert…");
    try {
      await addPriceWatch({ name, price, url, channel, badgeType });
      setIsWishListed(true);
      setWatchMessage("Price alert on: you'll be notified if this price drops.");
    } catch (err) {
      setWatchMessage(err.message);
    }
  };

  const currentProductObj = useMemo(() => ({
    name,
    image,
    price,
    originalPrice,
    discount,
    rating,
    delivery,
    seller,
    badge,
    badgeType,
    url,
    channel: channel || badgeType || seller || "",
    brand: brand || "",
    sourceName: sourceName || seller || "",
    specs: specs || [],
  }), [name, image, price, originalPrice, discount, rating, delivery, seller, badge, badgeType, url, channel, brand, sourceName, specs]);




  return (
    <div className={`product-card ${badgeType ? `card-${badgeType}` : ""}`}>
      <div
        className="product-image clickable-pdp-trigger"
        onClick={() => onSelectProduct?.(currentProductObj)}
        title={`Click to open product page for ${name}`}
      >
        {badge && (
          <span className={`product-badge-tag badge-${badgeType || "default"}`}>
            {badge}
          </span>
        )}
        {matchType === "related" && (
          <span
            className="product-related-tag"
            title="This store had no exact match for your search. This is its closest real listing."
          >
            Related (not exact)
          </span>
        )}
        <img
          src={image}
          alt={name}
          loading="lazy"
          decoding="async"
          onError={(e) => {
            // Prevent infinite loop if placeholder also fails
            if (!e.target.dataset.errored) {
              e.target.dataset.errored = "1";
              const lBrand = (brand || seller || channel || badgeType || name || "").toLowerCase();
              if (lBrand.includes("oppo")) {
                e.target.src = "https://www.oppo.com/content/dam/oppo_com/common/mkt/v2-2/oppo-reno16-series-en/navigation/reno16/440-440-white.png";
              } else if (lBrand.includes("apple") || lBrand.includes("iphone")) {
                e.target.src = "https://fdn2.gsmarena.com/vv/bigpic/apple-iphone-15.jpg";
              } else if (lBrand.includes("samsung") || lBrand.includes("galaxy")) {
                e.target.src = "https://fdn2.gsmarena.com/vv/bigpic/samsung-galaxy-s24-5g.jpg";
              } else {
                e.target.src = NO_IMAGE_SRC;
              }
            }
          }}
        />
      </div>
      <button
        type="button"
        className={`wishlist-button ${isWishListed ? "Clicked" : "notClicked"}`}
        onClick={handleWatchPrice}
        aria-label={isWishListed ? "Price alert is on" : "Alert me when the price drops"}
        title={watchMessage || "Alert me when the price drops"}
      >
        {isWishListed ? "♥" : "♡"}
      </button>
      {watchMessage && (
        <div
          role="status"
          style={{ fontSize: "11px", padding: "2px 8px", color: isWishListed ? "#15803d" : "#b45309" }}
        >
          {watchMessage}
        </div>
      )}
      <div className="product-info">
        <h3 title={`View product page: ${name}`}>
          <a
            href={url || "#"}
            className="product-title-link"
            title={`Open product page for ${name}`}
            onClick={(e) => {
              if (onSelectProduct) {
                e.preventDefault();
                onSelectProduct(currentProductObj);
              }
            }}
          >
            {name}
          </a>
        </h3>

        <div className="product-price-row">
          <p className={`product-price ${price === "Out of Stock" ? "out-of-stock-price" : ""}`}>
            {price}
          </p>
          {originalPrice && originalPrice !== "₹0" && (
            <span className="product-original-price">{originalPrice}</span>
          )}
          {discount && discount !== "0% OFF" && discount !== "0%" && (
            <span className="product-discount-pill">{discount}</span>
          )}
        </div>

        <div className="product-seller-row" title={`Sold by: ${seller}`}>
          <span className="seller-label">Seller:</span>
          <span className="product-seller-name">{seller}</span>
          {seller && (seller.includes("(FBA)") || seller.toLowerCase().includes("fba")) && (
            <span className="seller-fba-pill" title="Fulfilled by Amazon">FBA</span>
          )}
          {seller && (seller.includes("(F-Assured)") || seller.toLowerCase().includes("f-assured")) && (
            <span className="seller-fassured-pill" title="Flipkart Assured">F-Assured</span>
          )}
          {url && url !== "#" && (
            <a
              href={url}
              target="_blank"
              rel="noopener noreferrer"
              className="seller-store-link-pill"
              title={`Open live store listing on ${sourceName || channel || "Store"}`}
              onClick={(e) => e.stopPropagation()}
            >
              Store ↗
            </a>
          )}
        </div>
      </div>

      <div className="product-details">
        <div className="product-details-left">
          <p className="product-rating">
            {rating ? (
              <>
                <span className="star-icon">★</span> {rating}
              </>
            ) : (
              <span style={{ opacity: 0.6 }}>No rating</span>
            )}
          </p>
          {(() => {
            // 31 Dec 2026 (owner): the store's own delivery answer for the search PIN (backend pin_check.py)
            const line = pinLine(pinCheck);
            if (line) {
              return (
                <p className={`product-delivery product-pin product-pin-${line.kind}${line.kind === "bad" ? " product-delivery-oos" : ""}`}
                  title={line.kind === "unknown" ? "This store's delivery to the PIN could not be read during the search; the order checks it again on the store." : "The store's own delivery check for this PIN, read during the search."}>
                  {line.text}
                </p>
              );
            }
            return delivery ? (
              <p className={`product-delivery${/currently unavailable|out of stock|sold out/i.test(String(delivery)) ? " product-delivery-oos" : ""}`}>
                {delivery}
              </p>
            ) : null;
          })()}
        </div>
      </div>

      {onCompareEverywhere && (
        <button
          type="button"
          className="card-compare-all-btn"
          title="The same model on all 10 stores: every storage, colour, price, offer and GST"
          onClick={(e) => {
            e.preventDefault();
            e.stopPropagation();
            onCompareEverywhere(currentProductObj);
          }}
        >
          Compare on all stores
        </button>
      )}
      {/* Bank Offers Strip & View Offers Modal Trigger (JioMart Style) */}
      <div className="card-bank-offers-row">
        <div className="card-offer-preview">
          {/* Offers are read live from the product page when the offers view opens
              (the old strip showed "BEST OFFER: Bank Offers Available" from a typed-in list). */}
          <span className="card-offer-text">Live offers, delivery & stock</span>
        </div>
        <button
          type="button"
          className="card-view-offers-btn"
          title="Read offers, delivery and stock live from the store, and compare prices"
          onClick={(e) => {
            e.preventDefault();
            e.stopPropagation();
            onOpenOffersModal?.(currentProductObj);
          }}
        >
          <span>Check live</span>
          <span className="offers-btn-arrow">❯</span>
        </button>
      </div>
      {!onOpenBulkAutomation && brandKey && (
        <>
          <button type="button" className="card-view-offers-btn" disabled={brandTest?.state === "running"}
            title="Runs this store's checkout in its profile 1 up to the store's sign-in / final page. Nothing is ordered or paid."
            onClick={runBrandTest}>
            {brandTest?.state === "running" ? "Testing..." : "Test checkout"}
          </button>
          {brandTest && <small className="brand-test-note" role="status">{brandTest.text}</small>}
          {brandTest?.qr && <img src={brandTest.qr} alt="UPI QR code from the store" style={{ width: 220, maxWidth: "100%", background: "#fff", padding: 6 }} />}
          {brandTest?.total && !brandTest.confirming && (
            <button type="button" className="card-view-offers-btn" title="Places a real order on the store with UPI and shows its QR. Nothing is paid unless the QR is scanned."
              onClick={(e) => { e.preventDefault(); e.stopPropagation(); setBrandTest({ ...brandTest, confirming: true }); }}>
              Place order with UPI (QR)
            </button>
          )}
          {brandTest?.confirming && (
            <button type="button" className="card-view-offers-btn" onClick={(e) => runBrandTest(e, brandTest.total)}>
              Confirm: place this {brandTest.total} order (unpaid until QR is scanned)
            </button>
          )}
        </>
      )}
      {onOpenBulkAutomation && (() => {
        // 16 Dec 2026 (bug #34): a listing the search already marks unavailable must not offer a Buy
        const unavailable = /currently unavailable|out of stock|sold out/i.test(String(delivery || "")) || price === "Out of Stock"
          || (pinCheck && (pinCheck.status === "no_delivery" || pinCheck.status === "out_of_stock"));  // 31 Dec 2026: the store's PIN check said no
        return (
          <button
            type="button"
            className="card-view-offers-btn"
            disabled={unavailable}
            title={unavailable ? (pinCheck && pinCheck.status === "no_delivery" ? `The store does not deliver this to ${pinCheck.pin}; choose another listing or another delivery PIN.` : "Not available on the store right now (search result); pick another listing or colour.") : undefined}
            style={unavailable ? { opacity: 0.45, cursor: "not-allowed" } : undefined}
            onClick={(event) => {
              event.preventDefault();
              event.stopPropagation();
              if (!unavailable) onOpenBulkAutomation(currentProductObj);
            }}
          >
            {unavailable ? "Not available" : "Order with bot"}
          </button>
        );
      })()}
    </div>
  );
}

export default ProductCard;
