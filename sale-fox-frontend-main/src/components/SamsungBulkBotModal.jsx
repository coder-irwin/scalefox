import { CardImage } from "./SetupPage";
import React, { useState, useEffect, useRef } from "react";
import "./SamsungBulkBotModal.css";
import { DeliverToPicker, useAddresses } from "./AddressBook";
import { clearRunActivity, setRunActivity } from "../runActivity";
import { outcomeRow, pickDefaultPaymentMethod, pickNotes, profileNick, profileState, profileTitle,
  profilesSummary, readLast, runOutcome, writeLast, notificationKind, fillProgressHeadline } from "../utils/orderUx";

const CARD_METHODS = ["cards", "card", "credit_debit", "emi"];
// the server's UPI ID shape (unified_automation.validate_checkout_request)
const UPI_ID_RE = /^[\w.-]{2,64}@[A-Za-z][\w]{1,32}$/;
const DEFAULT_ACCOUNTS = [
  { id: 1, name: "Profile 1", profile: "account_1", desc: "Local browser profile" },
  { id: 2, name: "Profile 2", profile: "account_2", desc: "Local browser profile" },
  { id: 3, name: "Profile 3", profile: "account_3", desc: "Local browser profile" },
  { id: 4, name: "Profile 4", profile: "account_4", desc: "Local browser profile" },
  { id: 5, name: "Profile 5", profile: "account_5", desc: "Local browser profile" },
];

const MAX_BULK_QUANTITY = 10;
const MAX_TOTAL_QUANTITY = 500; // 15 Dec 2026: one Quantity box; above 1 the app fills profile by profile

// Store limits and warnings seen in live runs (7–8 Dec 2026). Shown at the top of the order window for single and bulk
// orders, so nobody learns them the hard way. Each line is something the bot actually hit on that store.
// 16 Dec 2026 (QA after the demo): only facts seen on the stores, with the date. Profile numbers are not listed
// (they change; Account Setup shows which profiles are signed in). The Buy adjusts to these limits by itself.
const STORE_NOTES = {
  amazon: [
    "Buy with quantity above 1: the bot reads Amazon's own cart limit (3 per order for a Galaxy M06 on 16 Dec) and orders that many on each profile, one order per profile.",
    "Cash on Delivery is 'Unavailable for this payment' on some profiles (seen 15 Dec); with COD those profiles are skipped.",
    "GST invoice only on an Amazon Business account that has the GSTIN saved; with a GSTIN on a normal account nothing is started.",
    "If Amazon shows a Prime offer at checkout, the bot presses 'No Thanks' / 'Not right now' (never Join) before the final step. The bot reads Amazon's final Order Total incl. its fees (e.g. ₹129 Open Box Inspection from some sellers, 16 Dec).",
    "Orders go to the address in 'Deliver to' (the one used last on Amazon is chosen for you).",
    "UPI without a UPI ID: Amazon's 'Scan and Pay with UPI' QR is shown large here straight away.",
    "Cards / Net Banking: the bank's page opens straight away in the store window. Cards: the app types the card and the bank OTP you enter at the top of this window. Net banking: you log in by clicking and typing in the live view. The order is confirmed here once the payment succeeds.",
  ],
  flipkart: [
    "Cash on Delivery per order is limited by value: 4 phones for ₹60,425 were accepted, ₹75,320 and more refused (15-16 Dec). The Buy finds each profile's limit itself.",
    "Repeat COD orders of the same phone on ONE profile were cancelled by the seller 'as per seller policy restrictions applicable to this brand' (15 Dec), so the Buy places one order per profile.",
    "UPI is 'Unavailable' above about ₹1 lakh per order.",
    "Several units in one order go through the cart: other cart items are moved to 'Save for later' first.",
    "GST invoice: 'Use GST Invoice' on the order summary; a profile where Flipkart shows no GST form is skipped (never ordered without GST).",
    "UPI: Flipkart's QR appears large here straight away; scan and pay, and the bot marks the order Confirmed when it is paid.",
    "Cards / Net Banking: the bank's page opens straight away in the store window. Cards: the app types the card and the bank OTP you enter at the top of this window. Net banking: you log in by clicking and typing in the live view. The order is confirmed here once the payment succeeds.",
  ],
  jiomart: [
    "JioMart caps some items per order (3 of a cable; 2 on one profile, 15 Dec): the Buy takes the number JioMart allows.",
    "On some profiles JioMart greys out 'Pay online' (Cash on Delivery only, seen 15 Dec).",
    "Per-customer limits: e.g. iPhone 17 is 1 per account ('Max limit reached').",
    "GST invoice: the bot adds the GSTIN in the cart; JioMart checks it against the GST register (business name + Active) before payment.",
    "UPI: the store's QR appears large here straight away; scan and pay, and the bot marks the order Confirmed when it is paid.",
    "Cards / Net Banking: the bank's page opens straight away in the store window. Cards: the app types the card and the bank OTP you enter at the top of this window. Net banking: you log in by clicking and typing in the live view. The order is confirmed here once the payment succeeds.",
  ],
  reliance: [
    "1 unit per order for the items tested ('Maximum quantity allowed for the product has been exceeded', 15 Dec).",
    "No Cash on Delivery. The card form appears only after 'Pay Now' (the bot presses it, then Reliance's payment page opens).",
    "The location in Reliance's header can show 400001; checkout still uses the profile's delivery address (seen 15 Dec).",
    "Reliance sometimes blocks the automated price search (HTTP 403); ordering uses the signed-in profile and is not affected.",
    "GST invoice: Reliance's own GST check failed for every GSTIN on 8 Dec; with a GSTIN the bot stops before payment if Reliance refuses it.",
    "UPI: the store's QR appears large here straight away; scan and pay, and the bot marks the order Confirmed when it is paid.",
    "Cards / Net Banking: the bank's page opens straight away in the store window. Cards: the app types the card and the bank OTP you enter at the top of this window. Net banking: you log in by clicking and typing in the live view. The order is confirmed here once the payment succeeds.",
  ],
  croma: [
    "No Cash on Delivery on Croma (UPI / cards / EMI / net banking).",
    "1 unit per order: Croma's cart has no quantity control. The Buy places 1 per profile.",
    "Croma needs an email on the account: without one its checkout says 'Email is required' (seen 15 Dec).",
    "GST invoice: the GSTIN goes in Croma's 'GST Number' box on the shipping step; only GSTINs that pass the format + check-digit test are accepted.",
    "Net Banking: choosing the bank opens the bank's page at once.",
    "UPI: the store's QR appears large here straight away; scan and pay, and the bot marks the order Confirmed when it is paid.",
    "Cards / Net Banking: the bank's page opens straight away in the store window. Cards: the app types the card and the bank OTP you enter at the top of this window. Net banking: you log in by clicking and typing in the live view. The order is confirmed here once the payment succeeds.",
  ],
  oppo: [
    "'Place order' creates the order; OPPO then opens its payment page (seen 24 Dec), where the app continues.",
    "UPI: OPPO's payment page has no QR, only a UPI ID box: enter your UPI ID here; OPPO sends the payment request to that UPI app and you approve it there.",
    "Net Banking: featured ICICI Bank, AXIS bank, SBI, Bank Of India + an 'Additional Bank' list (no HDFC, seen 24 Dec). A bank OPPO does not offer stops the run with OPPO's list (the order then stays unpaid in OPPO's My Orders).",
    "Cards: the app types the saved card (and the CVV you type for this buy) into OPPO's card boxes after 'Place order', presses 'Pay now', and you enter the bank OTP in this window. Built on a copy of OPPO's page; not yet run on the live store.",
    "No Cash on Delivery through the app on OPPO.",
  ],
};

const CARD_GRADIENTS = [
  "linear-gradient(135deg, #1e3c72 0%, #2a5298 100%)",
  "linear-gradient(135deg, #eb3349 0%, #f45c43 100%)",
  "linear-gradient(135deg, #134e5e 0%, #71b280 100%)",
];

const STORES = {
  amazon: { name: "Amazon", logo: "AMAZON", defaultUrl: "https://www.amazon.in/" },
  apple: { name: "Apple", logo: "Apple", defaultUrl: "https://www.apple.com/in/" },
  croma: { name: "Croma", logo: "CROMA", defaultUrl: "https://www.croma.com/" },
  flipkart: { name: "Flipkart", logo: "FLIPKART", defaultUrl: "https://www.flipkart.com/" },
  jiomart: { name: "JioMart", logo: "JIOMART", defaultUrl: "https://www.jiomart.com/" },
  reliance: { name: "Reliance Digital", logo: "RELIANCE", defaultUrl: "https://www.reliancedigital.in/" },
  samsung: { name: "Samsung", logo: "SAMSUNG", defaultUrl: "https://www.samsung.com/in/" },
  vivo: { name: "Vivo", logo: "VIVO", defaultUrl: "https://shop.vivo.com/in/" },
  // 24 Dec 2026: OPPO orders (signed-in profiles; UPI by UPI ID only, Net Banking / card on OPPO's payment page)
  oppo: { name: "OPPO", logo: "OPPO", defaultUrl: "https://www.oppo.com/in/" },
  // 24 Dec 2026: Mi orders since 23 Dec (backend) but had no entry here, so its order window said "Unsupported Store"
  xiaomi: { name: "Mi", logo: "MI", defaultUrl: "https://www.mi.com/in/" },
};

const STORE_ALIASES = {
  "amazon": "amazon",
  "apple": "apple",
  "croma": "croma",
  "flipkart": "flipkart",
  "jio mart": "jiomart",
  "jiomart": "jiomart",
  "reliance": "reliance",
  "reliance digital": "reliance",
  "samsung": "samsung",
  "vivo": "vivo",
  "oppo": "oppo",
  "xiaomi": "xiaomi",
  "xiaomi mi": "xiaomi",
  "mi": "xiaomi",
};

export default function SamsungBulkBotModal({ product, onClose }) {
  const productUrl = product?.url || product?.link || "";
  const explicitStore = [product?.channel, product?.scraper, product?.store]
    .map((value) => String(value || "").trim().toLowerCase())
    .map((value) => STORE_ALIASES[value])
    .find(Boolean);
  const urlHost = (() => {
    try {
      return new URL(productUrl).hostname.toLowerCase();
    } catch {
      return "";
    }
  })();
  const urlStore = Object.keys(STORES).find((key) => {
    const host = new URL(STORES[key].defaultUrl).hostname;
    return urlHost === host || urlHost.endsWith(`.${host}`);
  });
  const brandKey = explicitStore || urlStore || "";
  const store = STORES[brandKey];
  const brandName = store?.name || "Unsupported Store";
  const brandLogo = store?.logo || "STORE";
  const defaultUrl = store?.defaultUrl || "";
  const apiBase = brandKey ? `/api/automation/${brandKey}` : "";
  // 18 Dec 2026 (owner): before Buy, which profiles can take an order (signed in, not on the 3-hour skip list)
  const [preflight, setPreflight] = useState(null);
  useEffect(() => {
    if (!apiBase) return undefined;
    let active = true;
    fetch(`${apiBase}/preflight`).then((r) => (r.ok ? r.json() : null)).then((d) => { if (active && d && d.profiles) setPreflight(d); })
      .catch(() => {});
    return () => { active = false; };
  }, [apiBase]);
  // 18 Dec 2026: per-profile facts from the saved records (GET /api/setup/ready; nothing is opened): saved address on
  // the store, contact email, card refused as "not saved". Optional: an older server simply has no such route.
  const [readyCells, setReadyCells] = useState({});
  useEffect(() => {
    if (!brandKey) return undefined;
    let active = true;
    fetch("/api/setup/ready").then((r) => (r.ok ? r.json() : null)).then((d) => {
      if (!active || !d) return;
      const cells = [...(d.people || []).map((row) => row?.stores?.[brandKey]).filter(Boolean),
        ...(d.unlinked || []).filter((c) => c && c.store === brandKey)];
      setReadyCells(Object.fromEntries(cells.map((c) => [Number(c.account), c])));
    }).catch(() => {});
    return () => { active = false; };
  }, [brandKey]);

  const isApple = brandKey === "apple";
  const isCroma = brandKey === "croma";

  const [selectedAccount, setSelectedAccount] = useState(1);
  const [selectedCardIndex, setSelectedCardIndex] = useState(0);
  // 16 Dec 2026: CVV typed for this buy only (sent once with the Buy request). 27 Dec 2026 (owner): a card whose CVV is
  // saved in Account Setup (config cvv_saved: true) needs nothing here; the box shows only for a card without one.
  const [cardCvv, setCardCvv] = useState("");
  // 16 Dec 2026: complete a last-4-only card right here (number + expiry), saved to Account Setup -> Cards
  const [fixCard, setFixCard] = useState({ number: "", expiry: "", name: "" });
  const [fixMsg, setFixMsg] = useState("");
  const [quantity, setQuantity] = useState(1);
  const [confirmAutoPlace, setConfirmAutoPlace] = useState(false);
  // 14 Dec 2026 (owner): Cash on Delivery orders place without approval when every detail checks out at the final step.
  const [autoCod, setAutoCod] = useState(true);
  const [botStatus, setBotStatus] = useState("idle");
  const [currentStep, setCurrentStep] = useState(0);
  const [logs, setLogs] = useState([]);
  const [browserLaunching, setBrowserLaunching] = useState(false);
  const [cards, setCards] = useState([]);
  const [availablePaymentMethods, setAvailablePaymentMethods] = useState([]);
  const [configurationError, setConfigurationError] = useState("");
  const [screenTab, setScreenTab] = useState("screen"); // "screen" | "terminal"
  const [liveScreenshot, setLiveScreenshot] = useState(null);
  const [liveUrl, setLiveUrl] = useState(defaultUrl);
  const [notification, setNotification] = useState(null);
  // Set while the bot is paused before Place Order / Pay (backend review_guard).
  const [finalPending, setFinalPending] = useState(null);
  const [upi, setUpi] = useState(null); // store UPI QR + payment watch (paid / failed / expired), from /status
  const [clock, setClock] = useState(() => Date.now());
  const [approving, setApproving] = useState(false);

  // Croma Payment & OTP state
  // 18 Dec 2026 (owner): starts empty and becomes the method used last on this store (never a silent COD) once the
  // store's methods are known (config below)
  const [paymentMethod, setPaymentMethod] = useState("");
  // 28 Dec 2026 (live test H): a finished run's result banner belongs to that run's payment method; choosing another
  // method clears it (a running run keeps its banner: the status poll sets it again).
  // The status poll runs on for 25 s after a run ends; the dismissed result is remembered so it does not come back.
  const dismissedNoteRef = useRef("");
  const noteKey = (n) => (n ? `${n.status || ""}|${n.reason || ""}|${n.time || ""}` : "");
  const choosePaymentMethod = (method) => {
    setPaymentMethod(method);
    if (!["starting", "running", "awaiting_otp", "awaiting_upi_qr", "awaiting_bank", "awaiting_confirmation"].includes(botStatus)) {
      setNotification((current) => {
        if (current) dismissedNoteRef.current = noteKey(current);
        return null;
      });
    }
  };
  // 16 Dec 2026 (owner): the delivery address chosen for this order (address book id); "" = each profile's own address.
  // 18 Dec 2026 (owner): null = not chosen yet -> DeliverToPicker pre-selects the last used / first saved address.
  const [deliverTo, setDeliverTo] = useState(null);
  const [upiId, setUpiId] = useState("");
  // 24 Dec 2026 (owner): how this store's UPI step works (backend config upi_mode): "qr" = the store shows a UPI QR
  // (UPI ID optional), "upi_id_required" = no QR, only a UPI ID (OPPO), "not_seen" = the store's UPI page not seen yet
  const [upiMode, setUpiMode] = useState("qr");
  const [bankName, setBankName] = useState("");
  const [gstNumber, setGstNumber] = useState("");
  const [gstBusinessName, setGstBusinessName] = useState("");
  const [gstRegistry, setGstRegistry] = useState([]);
  const [autoPicked, setAutoPicked] = useState("");
  const [orderIn, setOrderIn] = useState("sets"); // "sets": as many per order as the store allows; "single": 1 per order
  // 18 Dec 2026 (client: "20 as 4 orders x 5"): the units in each set; the store's own limit may cut it (shown below)
  const [setSize, setSetSize] = useState(10);
  // Login ID + default GST per profile, from backend accounts.json
  const [profileAccounts, setProfileAccounts] = useState([]);
  // 12 Dec 2026: list every profile the server sends (up to 40 per store); profiles 1-5 only until it answers.
  const allAccounts = profileAccounts.length
    ? profileAccounts.map((a) => ({ id: Number(a.account), name: `Profile ${a.account}`, profile: `account_${a.account}`,
        desc: "Local browser profile" }))
    : DEFAULT_ACCOUNTS;
  const [otpCode, setOtpCode] = useState("");
  const [otpSubmitting, setOtpSubmitting] = useState(false);
  const [otpRequired, setOtpRequired] = useState(false);
  const [otpError, setOtpError] = useState("");
  // 17 Dec 2026 (client at the bank's OTP page): the live view is clickable and has a type-in row; clicks / keys
  // are replayed in the store window on the owner's computer (POST live/click, live/type). Text is never logged.
  const [liveText, setLiveText] = useState("");
  const [liveEnter, setLiveEnter] = useState(true);
  const [liveBusy, setLiveBusy] = useState(false);
  const [liveNote, setLiveNote] = useState("");
  const [clickMark, setClickMark] = useState(null);
  // The bank (card OTP / net-banking) step is open: the OTP banner at the top of the modal is the way in.
  // 24 Dec 2026 live (Samsung net banking, HDFC): the card-style OTP box was shown for a net-banking run. The backend
  // says which bank step it is (upi.method / notification.method: 'card' | 'netbanking'; older state: the row's
  // 'NETBANKING' card text, else the method chosen in this window). The OTP box is for cards only.
  const bankStepOpen = Boolean((upi?.kind === "bank" || botStatus === "awaiting_bank") && (!upi || upi.state === "waiting"));
  const bankMethod = upi?.method || notification?.method
    || (/NETBANKING/i.test(String(notification?.card || "")) ? "netbanking" : "")
    || (paymentMethod === "netbanking" ? "netbanking" : "card");
  const netBankingStep = bankStepOpen && bankMethod === "netbanking";
  const bankOtpWaiting = bankStepOpen && !netBankingStep;

  const pipelineSteps = [
    { id: 1, name: "Browser Profile", desc: `Open the local ${brandName} profile` },
    { id: 2, name: "Product & Cart", desc: "Navigate to the selected product and store checkout" },
    { id: 3, name: "Account Verification", desc: "Use the signed-in profile or enter a verification code" },
    { id: 4, name: "Delivery & Payment", desc: "Use saved details and the selected payment method" },
    { id: 5, name: "Review", desc: "Review the checkout result in the visible browser" },
  ];

  const logsEndRef = useRef(null);
  const pollTimerRef = useRef(null);

  // Auto-scroll logs terminal
  useEffect(() => {
    logsEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [logs]);

  useEffect(() => {
    if (upi?.state !== "waiting") return undefined;
    const t = setInterval(() => setClock(Date.now()), 1000);
    return () => clearInterval(t);
  }, [upi?.state]);

  const startPolling = () => {
    if (pollTimerRef.current) clearInterval(pollTimerRef.current);
    // eslint-disable-next-line prefer-const
    let pollId;
    pollId = setInterval(async () => {
      try {
        const statusRes = await fetch(`${apiBase}/status`);
        if (!statusRes.ok) return;
        const data = await statusRes.json();
        if (data.logs && data.logs.length > 0) {
          setLogs(data.logs);
        }
        if (data.screenshot) {
          setLiveScreenshot(data.screenshot);
        }
        if (data.current_url) {
          setLiveUrl(data.current_url);
        }
        if (data.current_step !== undefined && data.current_step > 0) {
          setCurrentStep(data.current_step);
        }
        if (data.otp_required !== undefined) {
          setOtpRequired(Boolean(data.otp_required));
        }
        setFinalPending(data.final_pending || null);
        setUpi(data.upi || null);
        if (data.status) {
          setBotStatus(data.status);
          if (data.status === "awaiting_otp") {
            setOtpRequired(true);
          } else if (data.status === "awaiting_upi_qr") {
            setOtpRequired(false);
            // Keep polling active to stream live UPI QR code
          } else if (data.status === "completed" || data.status === "error" || data.status === "cancelled") {
            setOtpRequired(false);
            // Keep streaming for 20 more seconds so live mirror doesn't freeze abruptly. Stop only THIS poll: on
            // 9 Dec 2026 a new run started within 25 s and this timer killed its polling (approval bar never shown).
            setTimeout(() => {
              clearInterval(pollId);
              if (pollTimerRef.current === pollId) pollTimerRef.current = null;
            }, 25000);
          }
        }
        // 28 Dec 2026 (live test H): mirror the server, which clears the notification when a run starts; keeping the
        // last non-empty one showed the previous run's "COD NOT AVAILABLE" banner after a UPI run.
        const note = data.notification || null;
        setNotification(note && noteKey(note) !== dismissedNoteRef.current ? note : null);
      } catch {
        // ignore transient poll errors
      }
    }, 350);
    pollTimerRef.current = pollId;
  };

  // Load automation cards config from backend & check initial status
  useEffect(() => {
    if (!apiBase) {
      setConfigurationError("Automated checkout is not available for this store.");
      return;
    }

    let active = true;
    const loadConfiguration = async () => {
      try {
        const response = await fetch(`${apiBase}/config`);
        const config = await response.json();
        if (!response.ok) throw new Error(config.error || `Server returned ${response.status}`);
        if (!active) return;
        const methods = config.payment_methods || [];
        setAvailablePaymentMethods(methods);
        setProfileAccounts(Array.isArray(config.accounts) ? config.accounts : []);
        setGstRegistry(Array.isArray(config.gst_registry) ? config.gst_registry : []);
        // client setup defaults (tools/apply_setup.py); only fill what the person has not chosen yet
        if (config.defaults?.netbanking_bank) setBankName((b) => b || config.defaults.netbanking_bank);
        if (config.defaults?.upi_id) setUpiId((u) => u || config.defaults.upi_id);
        setUpiMode(config.upi_mode || "qr");
        // 16 Dec 2026 (owner rule, audit bug #3): no hidden auto-pick of a profile or GSTIN; the person chooses.
        // 18 Dec 2026 (owner): the method used last on this store, else UPI / the first non-COD method (COD places at once)
        setPaymentMethod((current) => methods.includes(current) ? current : pickDefaultPaymentMethod(methods, readLast("method", brandKey)));
        setCards((config.cards || []).map((card, index) => ({
          ...card,
          id: `configured-${index}`,
          color: CARD_GRADIENTS[index % CARD_GRADIENTS.length],
        })));
        { const firstReal = (config.cards || []).findIndex((c) => !c.test); if (firstReal >= 0) setSelectedCardIndex(firstReal); }
        setConfigurationError("");

        const statusResponse = await fetch(`${apiBase}/status`);
        const status = await statusResponse.json();
        if (!statusResponse.ok) throw new Error(status.error || `Server returned ${statusResponse.status}`);
        if (!active) return;
        if (status.screenshot) setLiveScreenshot(status.screenshot);
        if (status.current_url) setLiveUrl(status.current_url);
        if (status.logs?.length) setLogs(status.logs);
        setUpi(status.upi || null);
        if (["starting", "running", "awaiting_otp", "awaiting_upi_qr", "awaiting_bank", "awaiting_confirmation"].includes(status.status)) {
          setBotStatus(status.status);
          startPolling();
        }
      } catch (error) {
        if (active) setConfigurationError(`Could not load automation settings: ${error.message}`);
      }
    };
    loadConfiguration();
    return () => {
      active = false;
    };
  }, [apiBase, brandKey]); // eslint-disable-line react-hooks/exhaustive-deps

  // Cleanup polling interval on unmount
  useEffect(() => {
    return () => {
      if (pollTimerRef.current) {
        clearInterval(pollTimerRef.current);
      }
    };
  }, []);

  // Initial greeting log
  useEffect(() => {
    const timestamp = new Date().toLocaleTimeString();
    setLogs([
      `[${timestamp}] [SYSTEM] ${brandName} Automation Bot initialized.`,
      `[${timestamp}] [SYSTEM] Connected to /api/automation/${brandKey}.`,
      `[${timestamp}] [INFO] Target Device: ${product?.name || brandName + " Smartphone"}.`,
      `[${timestamp}] [INFO] Active Account: Account ${selectedAccount} (profile: account_${selectedAccount}).`,
      `[${timestamp}] [INFO] Ready to open the store flow in a visible Chrome browser.`,
    ]);
  }, [product, selectedAccount, brandName, brandKey]);

  // Calculate pricing
  const unitPriceNum = (() => {
    if (typeof product?.price === "number") return product.price;
    const cleaned = String(product?.price || "").replace(/[^0-9.]/g, "");
    return parseFloat(cleaned) || 0;
  })();
  const estimatedTotalPrice = unitPriceNum * quantity;

  // Add a log entry helper
  const addLog = (msg, level = "INFO") => {
    const ts = new Date().toLocaleTimeString();
    setLogs((prev) => [...prev, `[${ts}] [${level}] ${msg}`]);
  };

  // Launch Live Chrome Window via Backend
  const handleLaunchBrowser = async () => {
    if (!apiBase) return;
    setBrowserLaunching(true);
    addLog(`Opening the local ${brandName} browser profile ${selectedAccount}...`, "ACTION");
    try {
      const res = await fetch(`${apiBase}/launch-browser`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ account: selectedAccount }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `Server returned ${res.status}`);
      addLog(`Browser profile ${selectedAccount} is starting.`, "SUCCESS");
      startPolling();
    } catch (error) {
      addLog(`Could not launch browser: ${error.message}`, "ERROR");
    } finally {
      setBrowserLaunching(false);
    }
  };

  // Submit OTP handler
  const handleSubmitOtp = async () => {
    if (!otpCode || otpCode.trim().length === 0) {
      alert("Please enter the verification OTP");
      return;
    }
    setOtpSubmitting(true);
    setOtpError("");
    addLog(`Submitting the verification code to ${brandName}...`, "ACTION");
    try {
      const res = await fetch(`${apiBase}/submit-otp`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ otp: otpCode.trim() }),
      });
      const data = await res.json();
      if (res.ok) {
        addLog("Verification code accepted by the local backend.", "SUCCESS");
        setOtpCode("");
        setOtpRequired(false);
      } else {
        throw new Error(data.error || `Server returned ${res.status}`);
      }
    } catch (err) {
      setOtpError(err.message);
      addLog(`Failed to send OTP: ${err.message}`, "ERROR");
    } finally {
      setOtpSubmitting(false);
    }
  };

  // 17 Dec 2026: a click on the live-view picture is replayed in the store window. The picture is drawn with
  // object-fit: contain, so work out the drawn box inside the <img> element and send the click relative to it.
  const handleLiveClick = async (e) => {
    const img = e.currentTarget;
    if (!apiBase || !img.naturalWidth || !img.naturalHeight || liveBusy) return;
    const rect = img.getBoundingClientRect();
    const scale = Math.min(rect.width / img.naturalWidth, rect.height / img.naturalHeight);
    const drawnW = img.naturalWidth * scale;
    const drawnH = img.naturalHeight * scale;
    const offX = (rect.width - drawnW) / 2;
    const offY = (rect.height - drawnH) / 2;
    const x = e.clientX - rect.left - offX;
    const y = e.clientY - rect.top - offY;
    if (x < 0 || y < 0 || x > drawnW || y > drawnH) return;
    setClickMark({ left: ((x + offX) / rect.width) * 100, top: ((y + offY) / rect.height) * 100, at: Date.now() });
    setLiveBusy(true);
    setLiveNote("Clicking in the store window…");
    try {
      const res = await fetch(`${apiBase}/live/click`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ x: Math.round(x), y: Math.round(y), w: Math.round(drawnW), h: Math.round(drawnH) }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.error || `Server returned ${res.status}`);
      setLiveNote(`Clicked${data.target ? ` ${data.target}` : ""} · the view refreshes in a moment. Type below if a box is now focused.`);
    } catch (err) {
      setLiveNote(err.message);
    } finally {
      setLiveBusy(false);
    }
  };

  const handleLiveType = async () => {
    if (!apiBase || liveBusy || (!liveText && !liveEnter)) return;
    const count = liveText.length;
    setLiveBusy(true);
    setLiveNote("Typing into the store window…");
    try {
      const res = await fetch(`${apiBase}/live/type`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: liveText, enter: liveEnter }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.error || `Server returned ${res.status}`);
      setLiveText("");
      const what = `${count} character${count === 1 ? "" : "s"}${liveEnter ? " and pressed Enter" : ""}`;
      setLiveNote(`Typed ${what}.`);
      addLog(`Typed ${what} into the ${brandName} window.`, "ACTION"); // the text itself is never logged
    } catch (err) {
      setLiveNote(err.message);
    } finally {
      setLiveBusy(false);
    }
  };

  // Start the selected store's checkout flow.
  const handleStartBot = async () => {
    if (!apiBase || !availablePaymentMethods.includes(paymentMethod)) return;
    if (["starting", "running", "awaiting_otp", "awaiting_upi_qr", "awaiting_bank", "awaiting_confirmation"].includes(botStatus)) return;
    // 16 Dec 2026 (owner, showcase): every Buy goes profile by profile (all signed-in profiles), no confirm step
    handleFillStart();
    return;
    if (CARD_METHODS.includes(paymentMethod) && !cards.length) {
      setConfigurationError("Import a card or configure AUTOMATION_CARDS_FILE before selecting card payment.");
      return;
    }
    if (paymentMethod === "netbanking" && !bankName.trim()) {
      setConfigurationError("Choose the bank for Net Banking.");
      return;
    }
    setConfigurationError("");
    setCurrentStep(1);
    setNotification(null);

    addLog(`[START] Starting the ${brandName} checkout flow...`, "START");

    try {
      const res = await fetch(`${apiBase}/start`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          account: selectedAccount,
          product_name: product?.name || `${brandName} Smartphone`,
          product_url: productUrl,
          auto_approve_max_total: autoCapNum,
          auto_approve_cod: paymentMethod === "cod" && autoCod && !approveEach,
          auto_approve_pay: !bulkRehearsal && !approveEach,
          expected_price: unitPriceNum || undefined,
          quantity,
          confirm_auto_place: confirmAutoPlace,
          rehearsal: bulkRehearsal || undefined,
          address_id: deliverTo || undefined,
          card_index: selectedCardIndex,
          card_last4: selectedCardLast4 || undefined,  // 27 Dec (review R2): server re-checks it, a shifted card list never charges another card
          // Dummy test card: "card check" only (the bot opens the store's card form and stops; nothing typed)
          card_form_check: CARD_METHODS.includes(paymentMethod) && Boolean(cards[selectedCardIndex]?.test),
          card_cvv: CARD_METHODS.includes(paymentMethod) && !cards[selectedCardIndex]?.test ? cardCvv : "",
          payment_method: paymentMethod,
          upi_id: paymentMethod === "upi" ? upiId.trim() : "",
          bank_name: paymentMethod === "netbanking" ? bankName.trim() : "",
          gst_number: gstNumber,
          gst_business_name: gstBusinessName,
        }),
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.error || `Server returned ${res.status}`);
      }
      setBotStatus("starting");
      startPolling();

    } catch (err) {
      setBotStatus("error");
      addLog(`Failed to start automation bot: ${err.message}`, "ERROR");
    }
  };

  // ---------------- Bulk purchase: many separate orders, one after another (PRD 3.3) ----------------
  const [bulkTotal, setBulkTotal] = useState("");
  const [bulkPerOrder, setBulkPerOrder] = useState(1);
  // the smart plan fills Units per order / profiles until the person changes them by hand
  const [bulkTouched, setBulkTouched] = useState({ perOrder: false, accounts: false });
  const [bulkAccounts, setBulkAccounts] = useState([1]);
  const [bulkCheck, setBulkCheck] = useState(null);
  const [bulkConfirm, setBulkConfirm] = useState(false);
  // Rehearsal: every order runs to its final step on its profile and is stopped there; nothing is ordered.
  // 24 Dec 2026 (Payment tests page): "Run Test (to last click)" opens this window with Test only already ticked
  const [bulkRehearsal, setBulkRehearsal] = useState(() => product?.testOnly === true);
  // 18 Dec 2026 (Phase 2, owner decision): "Approve each order" = every order (COD included) waits at its final step
  // for the person's Approve; off = today's "approve the batch once" (the confirmed Buy pre-approves each order)
  // 27 Dec 2026 (owner, public app): settings.json "approve_each_order" (GET /api/settings/light-mode; ON by default for
  // an installed app) opens this window with the box TICKED; unticking it applies to this window's runs only. Developer /
  // owner checkout (setting off): the last choice remembered on this computer, as before. Until the setting is known
  // (or if it cannot be read) the box counts as ticked, so a quick Buy never skips the approval by accident.
  const [approveEachSaved, setApproveEachState] = useState(() => {
    try { return localStorage.getItem("salefox.approveEach") === "1"; } catch { return false; }
  });
  const [approveEachDefault, setApproveEachDefault] = useState(null);  // null = not read yet
  const [approveEachTouched, setApproveEachTouched] = useState(false);
  const approveEach = approveEachTouched ? approveEachSaved
    : approveEachDefault === null ? true : (approveEachDefault || approveEachSaved);
  const setApproveEach = (on) => {
    setApproveEachTouched(true);
    setApproveEachState(on);
    try { localStorage.setItem("salefox.approveEach", on ? "1" : "0"); } catch { /* private mode */ }
  };
  useEffect(() => {
    let active = true;
    fetch("/api/settings/light-mode").then((r) => (r.ok ? r.json() : null)).then((d) => {
      if (active && d && typeof d.approve_each_order === "boolean") setApproveEachDefault(d.approve_each_order);
    }).catch(() => { /* unknown: stays ticked */ });
    return () => { active = false; };
  }, []);
  // 12 Dec 2026: orders whose final total is at or under this cap place by themselves (backend review_guard;
  // a price jump vs the searched price still waits for a person). Empty = every order waits for Approve.
  const [autoCap, setAutoCap] = useState("");
  // 15 Dec 2026 (client): fill each profile to the most the store allows, then switch to the next by itself.
  const [fillMode, setFillMode] = useState(true);
  const [ordersPerProfile, setOrdersPerProfile] = useState(5);
  const [methodFallback, setMethodFallback] = useState(true);
  const autoCapNum = Number(autoCap) > 0 ? Math.min(Number(autoCap), 200000) : undefined;
  const [bulkConfirmText, setBulkConfirmText] = useState("");
  const [bulkBatch, setBulkBatch] = useState(null);
  const [bulkError, setBulkError] = useState("");

  const bulkTotalNum = parseInt(bulkTotal, 10) || 0;
  const bulkPerOrderNum = Math.min(MAX_BULK_QUANTITY, Math.max(1, parseInt(bulkPerOrder, 10) || 1));
  const bulkOrderCount = bulkTotalNum > 0 ? Math.ceil(bulkTotalNum / bulkPerOrderNum) : 0;
  const bulkRunning = bulkBatch?.status === "running";
  // 17 Dec 2026: tell the build watcher a run is active here, so a new version waits instead of reloading mid-order
  const runActiveHere = ["starting", "running", "awaiting_otp", "awaiting_upi_qr", "awaiting_bank", "awaiting_confirmation"].includes(botStatus) || bulkRunning;
  useEffect(() => {
    // the bank step (card OTP or net-banking login) holds off an app reload either way
    setRunActivity("bulk-bot-modal", { active: runActiveHere, bankOtp: bankStepOpen });
  }, [runActiveHere, bankStepOpen]);
  useEffect(() => () => clearRunActivity("bulk-bot-modal"), []);
  // the server lists profiles 1–10 for every store; only those with a login ID are set up (others say "Profile N")
  const configuredProfiles = new Set((profileAccounts || []).filter((a) => a.email).map((a) => Number(a.account)));
  const configuredKey = [...configuredProfiles].sort().join(",");
  // 10 Dec 2026: every set-up profile is ticked by default (was profile 1 only)
  useEffect(() => {
    if (!bulkTouched.accounts && configuredKey) setBulkAccounts(configuredKey.split(",").map(Number));
  }, [configuredKey, bulkTouched.accounts]);
  // The same store rules as the backend (store_rules.py via /bulk/check), checked while the person types.
  useEffect(() => {
    if (!apiBase || bulkTotalNum < 1 || !paymentMethod) {
      setBulkCheck(null);
      return undefined;
    }
    let active = true;
    const timer = setTimeout(async () => {
      try {
        const res = await fetch(`${apiBase}/bulk/check`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ payment_method: paymentMethod, total_units: bulkTotalNum, units_per_order: bulkPerOrderNum,
            accounts: bulkAccounts, expected_price: unitPriceNum || undefined, rehearsal: bulkRehearsal,
            product_url: productUrl || undefined, product_name: product?.name || undefined }),
        });
        const data = await res.json();
        if (!active || !res.ok) return;
        setBulkCheck(data);
        const smart = data.smart;
        if (smart && smart.units_per_order > 0 && !bulkTouched.perOrder && smart.units_per_order !== bulkPerOrderNum) setBulkPerOrder(smart.units_per_order);
      } catch {
        /* the check is advisory; the backend refuses the same things on Start */
      }
    }, 300);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [apiBase, paymentMethod, bulkTotalNum, bulkPerOrderNum, bulkAccounts, unitPriceNum, bulkRehearsal, bulkTouched.perOrder]);
  // 18 Dec 2026 (client sets, CLIENT_FLOWS #21 / #5): the plan the Buy will follow ("20 units = 4 orders x 5 on
  // profiles 1-4"), the item's learned store limit, and a card the bank refused for its balance today - before Buy.
  const setSizeNum = orderIn === "single" ? 1 : Math.min(MAX_BULK_QUANTITY, Math.max(1, parseInt(setSize, 10) || 1));
  const [setsCheck, setSetsCheck] = useState(null);
  // 18 Dec 2026 (owner, CF#19): the profiles this Buy may use, for 1 unit too. null = untouched = as before: the
  // chosen profile first, then every set-up profile (the backend skips signed-out / skip-listed ones itself).
  const [buyProfiles, setBuyProfiles] = useState(null);
  const [profilesOpen, setProfilesOpen] = useState(false);
  // 27 Dec 2026 (owner, Phase B): optional per-profile plan inside ONE Buy - a ticked profile may use its own delivery
  // address and its own saved card. Rows left on "same as above" use the choices above (a simple Buy needs no clicks).
  const [planOpen, setPlanOpen] = useState(false);
  const [profilePlan, setProfilePlan] = useState({}); // {account: {address_id: "" | id | "own", card_index: "" | n}}
  const { addresses: planAddresses } = useAddresses();
  const setPlan = (acc, key, value) => setProfilePlan((prev) => ({ ...prev, [acc]: { ...(prev[acc] || {}), [key]: value } }));
  const defaultBuyOrder = [Number(selectedAccount), ...[...configuredProfiles].filter((a) => a !== Number(selectedAccount)).sort((a, b) => a - b)];
  const buyOrder = buyProfiles && buyProfiles.length ? [...buyProfiles].sort((a, b) => a - b) : defaultBuyOrder;
  const buyOrderKey = buyOrder.join(",");
  // one row per profile: the pre-flight facts (signed in / skipped / extras) + the nickname from the checkout config
  const profileRows = (preflight?.profiles?.length ? preflight.profiles : defaultBuyOrder.map((a) => ({ account: a })))
    .map((p) => {
      const cfg = profileAccounts.find((x) => Number(x.account) === Number(p.account)) || {};
      const cell = readyCells[Number(p.account)];
      const extra = cell ? {
        address_ok: cell.address?.saved === false ? false : undefined,
        needs_email: Boolean(cell.email?.needed && !cell.email?.present),
        card_saved: cell.card?.saved_on_store === false ? false : undefined,
        address_note: cell.address?.text || "",
      } : {};
      return { ...extra, ...p, account: Number(p.account), name: cfg.name || p.name || "", label: p.label || cfg.label || "",
        profile_name: p.profile_name || cfg.profile_name || "" };
    })
    .sort((a, b) => a.account - b.account);
  const profileByAccount = (acc) => profileRows.find((p) => p.account === Number(acc)) || profileAccounts.find((x) => Number(x.account) === Number(acc)) || { account: acc };
  const chosenRows = profileRows.filter((p) => buyOrder.includes(p.account));
  const profileSummary = profilesSummary(profileRows, paymentMethod);
  const toggleBuyProfile = (acc) => setBuyProfiles((prev) => {
    const base = prev && prev.length ? prev : defaultBuyOrder;
    if (base.includes(acc)) return base.length > 1 ? base.filter((a) => a !== acc) : base;
    return [...base, acc];
  });
  const selectedCardLast4 = CARD_METHODS.includes(paymentMethod) && !cards[selectedCardIndex]?.test ? (cards[selectedCardIndex]?.last4 || "") : "";
  const cardPay = CARD_METHODS.includes(paymentMethod);
  const selectedCard = cards[selectedCardIndex];
  // the per-profile plan as the server takes it (only the profiles that differ from the choices above)
  const profileChoices = buyOrder.map((acc) => {
    const p = profilePlan[acc] || {};
    const entry = { account: acc };
    if (p.address_id && (p.address_id === "own" || planAddresses.some((a) => a.id === p.address_id))) entry.address_id = p.address_id;
    if (cardPay && p.card_index !== undefined && p.card_index !== "" && cards[Number(p.card_index)]) {
      entry.card_index = Number(p.card_index);
      entry.card_last4 = cards[Number(p.card_index)].last4 || "";
    }
    return entry;
  }).filter((e) => e.address_id || e.card_index !== undefined);
  // a profile's own card needs its CVV saved with the card (the CVV typed above belongs to the card chosen above)
  const planCvvProblem = cardPay ? profileChoices.find((e) => e.card_index !== undefined && e.card_index !== selectedCardIndex
    && cards[e.card_index]?.full_details && !cards[e.card_index]?.cvv_saved) : null;
  useEffect(() => {
    if (!apiBase || !(quantity >= 1) || !paymentMethod) {
      setSetsCheck(null);
      return undefined;
    }
    let active = true;
    const timer = setTimeout(async () => {
      try {
        const res = await fetch(`${apiBase}/bulk/check`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ payment_method: paymentMethod, total_units: quantity, units_per_order: setSizeNum,
            accounts: buyOrderKey.split(",").map(Number), fill_mode: true, max_orders_per_profile: 1,
            expected_price: unitPriceNum || undefined, product_url: productUrl || undefined,
            product_name: product?.name || undefined, card_last4: selectedCardLast4 || undefined }),
        });
        const data = await res.json();
        if (active && res.ok) setSetsCheck(data);
      } catch {
        /* advisory only: the run itself still learns and splits */
      }
    }, 300);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [apiBase, paymentMethod, quantity, setSizeNum, buyOrderKey, unitPriceNum, productUrl, product?.name, selectedCardLast4]);
  const setsPlan = setsCheck?.sets_plan || null;
  const cardWarning = setsCheck?.card_warning || "";
  const cartCleanup = setsCheck?.cart_cleanup || "";  // 18 Dec 2026 (Phase 2): shown before Buy; Buy approves it
  const bulkErrors = bulkCheck?.errors || [];
  // 24 Dec 2026 (owner): a store with no UPI QR (OPPO) needs the UPI ID; Buy / Test stay off until it is filled
  const storeWord = brandKey === "oppo" ? "OPPO" : brandName;
  const upiIdRequired = paymentMethod === "upi" && upiMode === "upi_id_required";
  const upiIdMissing = upiIdRequired && !UPI_ID_RE.test(upiId.trim());
  const upiIdRequiredMessage = `${storeWord} has no UPI QR - enter your UPI ID; ${storeWord} sends the payment request to that UPI app`;
  const bulkWarnings = bulkCheck?.warnings || [];
  const smartPlan = bulkCheck?.smart || null;
  const smartDiffers = smartPlan && smartPlan.units_per_order > 0 && (smartPlan.units_per_order !== bulkPerOrderNum
    || smartPlan.profiles.join(",") !== [...bulkAccounts].sort().join(","));
  const applySmartPlan = () => {
    if (!smartPlan) return;
    setBulkPerOrder(smartPlan.units_per_order);
    setBulkAccounts(smartPlan.profiles);
    setBulkTouched({ perOrder: false, accounts: false });
  };

  useEffect(() => {
    if (!apiBase) return undefined;
    let active = true;
    const poll = async () => {
      try {
        const res = await fetch(`${apiBase}/bulk/status`);
        const data = await res.json();
        if (active && res.ok && data.status !== "idle") setBulkBatch(data);
        // 9 Dec 2026: the single-run poll stops 25 s after an order finishes, so order 2's approval bar never
        // appeared during a bulk run. While a batch is running / paused, keep the live status poll alive.
        if (active && res.ok && ["running", "paused"].includes(data.status) && !pollTimerRef.current) startPolling();
      } catch {
        /* status is best-effort; errors show on the next action */
      }
    };
    poll();
    if (!bulkRunning) return () => { active = false; };
    const timer = setInterval(poll, 2000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [apiBase, bulkRunning]);

  // 18 Dec 2026 (owner): one plain outcome sentence + one next-step button when a run ends. The reason comes from the
  // run's newest order row (/api/orders: error_code, money_state, store_words, next_action, all optional).
  const buyBtnRef = useRef(null);
  const [outcomeData, setOutcomeData] = useState({ id: "", row: null });
  const [outcomeHidden, setOutcomeHidden] = useState("");
  const [outcomeNote, setOutcomeNote] = useState("");
  const batchFinal = Boolean(bulkBatch?.id) && !["idle", "running", "paused"].includes(bulkBatch?.status);
  useEffect(() => {
    if (!batchFinal) return undefined;
    let active = true;
    const id = bulkBatch.id;
    fetch("/api/orders").then((r) => (r.ok ? r.json() : null))
      .then((d) => { if (active) setOutcomeData({ id, row: outcomeRow(d?.orders || [], id) }); })
      .catch(() => { if (active) setOutcomeData({ id, row: null }); });
    return () => { active = false; };
  }, [batchFinal, bulkBatch?.id, bulkBatch?.status]); // eslint-disable-line react-hooks/exhaustive-deps
  const outcome = batchFinal && outcomeHidden !== bulkBatch.id
    ? runOutcome(bulkBatch, outcomeData.id === bulkBatch.id ? outcomeData.row : null,
      { cards, cardIndex: selectedCardIndex, storeName: brandName })
    : null;
  const storeNotes = pickNotes(STORE_NOTES[brandKey] || [], { method: paymentMethod, gst: Boolean(gstNumber.trim()), quantity });
  const runOutcomeAction = (action) => {
    setOutcomeNote("");
    if (action.kind === "next_card" && action.cardIndex >= 0) {
      if (!CARD_METHODS.includes(paymentMethod)) {
        const m = ["cards", "card", "credit_debit"].find((x) => availablePaymentMethods.includes(x));
        if (m) choosePaymentMethod(m);
      }
      setSelectedCardIndex(action.cardIndex);
      setCardCvv("");
      addLog(`Card changed to ••${cards[action.cardIndex]?.last4} after the bank refused the last one.`, "ACTION");
      setOutcomeHidden(bulkBatch?.id || "");
    } else if (action.kind === "use_upi" && availablePaymentMethods.includes("upi")) {
      choosePaymentMethod("upi");
      setOutcomeHidden(bulkBatch?.id || "");
    } else if (action.kind === "profiles") {
      setProfilesOpen(true);
    } else if (action.kind === "retry") {
      setOutcomeHidden(bulkBatch?.id || "");
      buyBtnRef.current?.focus();
    } else if (action.kind === "orders" || action.kind === "signin") {
      // the dashboard may switch tabs on this event (App listens, cancelable); otherwise say where to go
      const tab = action.kind === "orders" ? "Orders" : "Setup";
      const evt = new CustomEvent("salefox:open-tab", { detail: { tab }, cancelable: true });
      const handled = !window.dispatchEvent(evt);
      if (handled) onClose?.();
      else setOutcomeNote(`Close this window and open "${tab === "Orders" ? "Orders" : "Account Setup"}" in the left menu.`);
    }
  };

  const toggleBulkAccount = (id) =>
    setBulkAccounts((prev) =>
      prev.includes(id) ? (prev.length > 1 ? prev.filter((a) => a !== id) : prev) : [...prev, id].sort()
    );

  const handleBulkStart = async () => {
    setBulkError("");
    setNotification(null);
    if (upiIdMissing) {
      setBulkError(`${upiIdRequiredMessage}.`);
      return;
    }
    try {
      const res = await fetch(`${apiBase}/bulk/start`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          product_name: product?.name || `${brandName} Smartphone`,
          product_url: productUrl,
          auto_approve_max_total: autoCapNum,
          fill_mode: fillMode,
          fallback_methods: fillMode && methodFallback,
          max_orders_per_profile: Number(ordersPerProfile) || 5,
          auto_approve_cod: paymentMethod === "cod" && autoCod && !approveEach,
          auto_approve_pay: !bulkRehearsal && !approveEach,
          expected_price: unitPriceNum || undefined,
          payment_method: paymentMethod,
          upi_id: paymentMethod === "upi" ? upiId.trim() : "",
          bank_name: paymentMethod === "netbanking" ? bankName.trim() : "",
          card_index: selectedCardIndex,
          card_last4: selectedCardLast4 || undefined,  // 27 Dec (review R2): server re-checks it, a shifted card list never charges another card
          // Dummy test card: "card check" only (the bot opens the store's card form and stops; nothing typed)
          card_form_check: CARD_METHODS.includes(paymentMethod) && Boolean(cards[selectedCardIndex]?.test),
          card_cvv: CARD_METHODS.includes(paymentMethod) && !cards[selectedCardIndex]?.test ? cardCvv : "",
          gst_number: gstNumber,
          gst_business_name: gstBusinessName,
          total_units: bulkTotalNum,
          units_per_order: bulkPerOrderNum,
          accounts: bulkAccounts,
          confirm_bulk: bulkRehearsal || bulkConfirm,
          confirm_total_units: bulkRehearsal ? String(bulkTotalNum) : bulkConfirmText.trim(),
          rehearsal: bulkRehearsal,
          pause_seconds: 5,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `Server returned ${res.status}`);
      setBulkBatch(data);
      addLog(`[BULK] ${data.id}: ${data.total_units} units as ${data.orders_planned} orders started.`, "START");
      startPolling();
    } catch (err) {
      setBulkError(err.message);
    }
  };

  // 15 Dec 2026 (client: "type 20, it failed"): one Quantity box. The app goes profile by profile (the chosen one
  // first), finds the most each profile can buy per order with the chosen payment method (starts at the store's
  // maximum, steps down when the store refuses), keeps ordering there until the store refuses, then the next profile.
  const handleFillStart = async () => {
    setBulkError("");
    setConfigurationError("");
    setNotification(null);  // 28 Dec 2026 (live test H): no banner / badge from the previous run
    // 16 Dec 2026: these two checks lived in the old single-order path (unreachable since the showcase change)
    if (CARD_METHODS.includes(paymentMethod) && !cards[selectedCardIndex]) {
      setBulkError("Save a card in Account Setup → Cards (or choose another payment method) to buy with a card.");
      return;
    }
    if (paymentMethod === "netbanking" && !bankName.trim()) {
      setBulkError("Choose the bank for Net Banking.");
      return;
    }
    if (upiIdMissing) {
      setBulkError(`${upiIdRequiredMessage}.`);
      return;
    }
    if (CARD_METHODS.includes(paymentMethod) && cards[selectedCardIndex] && !cards[selectedCardIndex].test
        && cards[selectedCardIndex].full_details && !cards[selectedCardIndex].cvv_saved && cardCvv.length < 3) {
      // 27 Dec 2026: only a card WITHOUT a saved CVV needs it typed here
      setBulkError("No CVV saved for this card: add it in Account Setup → Cards (or type it in 'Pay with card' for this Buy).");
      return;
    }
    if (planCvvProblem) {
      setBulkError(`Profile ${planCvvProblem.account}: card •••• ${planCvvProblem.card_last4} has no saved CVV. Save its CVV in `
        + "Account Setup → Cards, or use the card chosen above for that profile.");
      return;
    }
    // 18 Dec 2026 (owner): the ticked profiles (Profiles row in the Buy card); untouched = the order used before
    const order = buyOrder;
    // remembered for the next order window on this store: payment method + delivery address actually used
    writeLast("method", brandKey, paymentMethod);
    if (deliverTo) writeLast("address", brandKey, deliverTo);
    try {
      const res = await fetch(`${apiBase}/bulk/start`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          product_name: product?.name || `${brandName} Smartphone`,
          product_url: productUrl,
          fill_mode: true,
          fallback_methods: false,
          // 15 Dec 2026 (owner after the demo): one order per profile; check the profile's maximum in at most 2 tries
          max_orders_per_profile: 1,
          tries_per_profile: 2,
          address_id: deliverTo || undefined,
          // 27 Dec 2026: "Each profile's own saved address" is an explicit choice (never just an empty field)
          address_mode: deliverTo === "" ? "own" : undefined,
          profile_choices: profileChoices.length ? profileChoices : undefined,
          auto_approve_cod: !bulkRehearsal && !approveEach,
          auto_approve_pay: !bulkRehearsal && !approveEach,
          expected_price: unitPriceNum || undefined,
          payment_method: paymentMethod,
          upi_id: paymentMethod === "upi" ? upiId.trim() : "",
          bank_name: paymentMethod === "netbanking" ? bankName.trim() : "",
          card_index: selectedCardIndex,
          card_last4: selectedCardLast4 || undefined,  // the server re-checks it: a removed card never shifts to another
          card_form_check: CARD_METHODS.includes(paymentMethod) && Boolean(cards[selectedCardIndex]?.test),
          card_cvv: CARD_METHODS.includes(paymentMethod) && !cards[selectedCardIndex]?.test && !cards[selectedCardIndex]?.cvv_saved ? cardCvv : "",
          gst_number: gstNumber,
          gst_business_name: gstBusinessName,
          total_units: quantity,
          units_per_order: setSizeNum,  // 16 Dec 2026 (client): one by one / in sets; 18 Dec: sets of N (bulk_fill caps each order)
          accounts: order,
          confirm_bulk: true,
          confirm_total_units: String(quantity),
          // 18 Dec 2026 10:48 (my live check): this was hard-coded false while the log line below said "TEST ONLY,
          // nothing is ordered" when the Rehearsal box was ticked; a ticked box placed a REAL order. It now follows the box.
          rehearsal: Boolean(bulkRehearsal),
          pause_seconds: 5,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `Server returned ${res.status}`);
      if (data.queued) {  // 19 Dec 2026 (multi-user): the store is busy with another person's run; this Buy waits its turn
        addLog(`[QUEUE] ${data.message}`, "SYSTEM");
        setConfigurationError(data.message);
        return;
      }
      setBulkBatch(data);
      addLog(`[BUY] ${data.id}: ${quantity} units, profile by profile (${(data.fill?.profiles || order).join(", ")})`
        + `${bulkRehearsal ? " - TEST ONLY, nothing is ordered" : ""}.`, "START");
      if (data.fill?.skipped?.length) addLog(`[BUY] Skipped: ${data.fill.skipped.join("; ")}`, "WARNING");
      startPolling();
    } catch (err) {
      setConfigurationError(err.message);
      addLog(`Could not start: ${err.message}`, "ERROR");
    }
  };

  const handleBulkStop = async () => {
    try {
      const res = await fetch(`${apiBase}/bulk/stop`, { method: "POST" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `Server returned ${res.status}`);
      setBulkBatch(data);
      addLog("[BULK] Stop requested. The current order is cancelled; no further orders will start.", "SYSTEM");
    } catch (err) {
      setBulkError(err.message);
    }
  };

  const bulkControl = async (action, body) => {
    try {
      const res = await fetch(`${apiBase}/bulk/${action}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body || {}),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `Server returned ${res.status}`);
      addLog(`[BULK] ${action}: ${data.status || data.message || "ok"}`, "SYSTEM");
      const st = await fetch(`${apiBase}/bulk/status`).then((r) => r.json()).catch(() => null);
      if (st && st.status !== "idle") setBulkBatch(st);
    } catch (err) {
      setBulkError(err.message);
    }
  };

  // The bot is paused at the final step; the user has checked the live view and approves this order.
  const isQrStep = Boolean(finalPending) && paymentMethod === "upi" &&
    /qr|pay now|place your order and pay|pay with upi/i.test(finalPending?.label || "");

  const isBankStep = Boolean(finalPending) && ["netbanking", "cards", "emi"].includes(paymentMethod);

  const handleApproveFinal = async () => {
    setApproving(true);
    try {
      const res = await fetch(`${apiBase}/approve-final`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        // one-time id of the pause on screen: a stale or replayed approval is refused by the server
        body: JSON.stringify({ approval_id: finalPending?.approval_id }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `Server returned ${res.status}`);
      addLog(`Approved: ${data.label}${data.total ? ` (total ${data.total})` : ""}. Placing the order…`, "SYSTEM");
      setFinalPending(null);
    } catch (error) {
      addLog(`Could not approve: ${error.message}`, "ERROR");
    } finally {
      setApproving(false);
    }
  };

  const handleResetBot = async () => {
    try {
      const response = await fetch(`${apiBase}/stop`, { method: "POST" });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || `Server returned ${response.status}`);
      setBotStatus("cancelled");
      addLog("Stop requested. Check the browser to confirm its current state.", "SYSTEM");
    } catch (error) {
      addLog(`Could not stop automation: ${error.message}`, "ERROR");
    }
  };

  return (
    <div className="samsung-bulk-modal-overlay" onClick={onClose}>
      <div
        className={`samsung-bulk-modal-container${["starting", "running", "awaiting_otp", "awaiting_confirmation", "awaiting_upi_qr", "awaiting_bank"].includes(botStatus) || bulkRunning ? " is-running" : ""}`}
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="samsung-bulk-header">
          <div className="samsung-bulk-header-left">
            <span
              className="samsung-logo-badge"
              style={
                isApple
                  ? { background: "#0071e3", boxShadow: "0 0 15px rgba(0, 113, 227, 0.5)" }
                  : brandKey === "croma"
                  ? { background: "#00b259", boxShadow: "0 0 15px rgba(0, 178, 89, 0.5)" }
                  : brandKey === "flipkart"
                  ? { background: "#2874f0", color: "#fff", boxShadow: "0 0 15px rgba(40, 116, 240, 0.5)" }
                  : brandKey === "amazon"
                  ? { background: "#ff9900", color: "#111", boxShadow: "0 0 15px rgba(255, 153, 0, 0.5)" }
                  : brandKey === "vivo"
                  ? { background: "#415fff", color: "#fff", boxShadow: "0 0 15px rgba(65, 95, 255, 0.5)" }
                  : brandKey === "reliance"
                  ? { background: "#e11b22", boxShadow: "0 0 15px rgba(225, 27, 34, 0.5)" }
                  : brandKey === "jiomart"
                  ? { background: "#008ecc", boxShadow: "0 0 15px rgba(0, 142, 204, 0.5)" }
                  : brandKey === "oppo"
                  ? { background: "#008b47", boxShadow: "0 0 15px rgba(0, 139, 71, 0.5)" }
                  : {}
              }
            >
              {brandLogo}
            </span>
            <div className="header-titles">
              <h2>{brandName} Checkout Automation</h2>
              <p>Store checkout automation • Connected to <code>{apiBase || "unavailable"}</code></p>
            </div>
          </div>
          <div className="samsung-bulk-header-right">
            <span className={`bot-status-pill status-${botStatus}`}>
              {botStatus === "idle" && "Bot Idle"}
              {botStatus === "starting" && "Starting"}
              {botStatus === "running" && "Bot Running"}
              {botStatus === "awaiting_otp" && "Verification Required"}
              {botStatus === "awaiting_confirmation" && (finalPending ? "Waiting for your approval" : "Store / bank action required")}
              {botStatus === "awaiting_upi_qr" && "Waiting for UPI payment"}
              {botStatus === "awaiting_bank" && "Waiting for bank payment"}
              {botStatus === "completed" && "Completed"}
              {botStatus === "cancelled" && (bulkRehearsal ? "Test finished (nothing ordered)" : "Purchase Cancelled (Alert Sent)")}
              {botStatus === "error" && (notification?.status === "COD not available" ? "COD not available" : "Error")}
            </span>
            <button type="button" className="bulk-modal-close-btn" onClick={onClose} aria-label="Close">
              ✕
            </button>
          </div>
        </div>

        {/* Modal Body */}
        <div className="samsung-bulk-body">
          {/* 17 Dec 2026 (client at the bank's OTP page): the bank OTP box sits at the very top, above the live view */}
          {bankOtpWaiting && (
            <div className="bank-otp-banner" role="alert" aria-live="assertive" data-testid="bank-otp-banner">
              <div className="bank-otp-banner-text">
                <strong>Your bank asks for an OTP</strong>
                <p>
                  {upi?.amount ? <>Paying <b>{upi.amount}</b> · </> : null}
                  The bank's page is open in the {brandName} window on the owner's computer.
                  {upi?.otp_needed
                    ? " Type (or paste) the OTP your bank sent by SMS / app here; the app enters it on the bank page and presses Confirm."
                    : " When the bank shows an OTP box, type or paste the code here and the app enters it for you. Net banking: click the live view below to log in."}
                </p>
                {/* 17 Dec 2026 13:04 (owner): show that the box was found, where the bank sent the code, and the bank's timer */}
                <p className="bank-otp-status" data-testid="bank-otp-status">
                  {upi?.otp_needed ? <b>✓ OTP box found on the bank page.</b> : <b>Looking for the bank's OTP box…</b>}
                  {upi?.otp_hint ? <> Bank says: <i>{upi.otp_hint}</i></> : null}
                </p>
              </div>
              <BankOtpForm upi={upi} apiBase={apiBase} large />
            </div>
          )}
          {netBankingStep && (
            <div className="bank-otp-banner is-netbanking" role="alert" aria-live="assertive" data-testid="bank-login-banner">
              <div className="bank-otp-banner-text">
                <strong>Log in at your bank in the live view</strong>
                <p>
                  {upi?.amount ? <>Paying <b>{upi.amount}</b> · </> : null}
                  Net banking: the bank's login page is open in the {brandName} window. Click and type in the live view
                  below to log in and approve the payment there (the app never types bank details).
                </p>
              </div>
            </div>
          )}
          {/* Left Column: Device & Order Specs */}
          <div className="bulk-col bulk-col-product">
            <div className="bulk-section-card">
              <h3 className="section-title">Product</h3>
              <div className="bulk-product-preview">
                <img src={product?.image} alt={product?.name} className="bulk-product-img" />
                <div className="bulk-product-meta">
                  <h4>{product?.name}</h4>
                  <p className="bulk-product-price">Unit Price: <strong>{product?.price}</strong></p>
                  <p className="bulk-product-seller">Store: {product?.seller || `${brandName} Official Store`}</p>
                </div>
              </div>

              <p className="section-hint">
                Type how many phones you want in total. The app goes through the ticked profiles (Profiles, under Buy): on each
                it buys the most the store allows in one order (one order per profile), then the next profile, until the total is done.
                The store's own total may differ from this estimate.
              </p>

              {/* Order Calculation */}
              <div className="bulk-pricing-summary">
                <div className="pricing-row">
                  <span>Unit Price:</span>
                  <span>₹{Math.round(unitPriceNum).toLocaleString("en-IN")}</span>
                </div>
                <div className="pricing-row">
                  <span>Quantity:</span>
                  <input
                    aria-label="Order quantity"
                    type="number"
                    min="1"
                    max={MAX_TOTAL_QUANTITY}
                    step="1"
                    value={quantity}
                    onChange={(event) => {
                      const nextQuantity = Math.min(
                        MAX_TOTAL_QUANTITY,
                        Math.max(1, Math.floor(Number(event.target.value) || 1)),
                      );
                      setQuantity(nextQuantity);
                      setConfirmAutoPlace(false);
                    }}
                  />
                  <select aria-label="Order in" value={orderIn} onChange={(e) => setOrderIn(e.target.value)}
                    title="One by one: every order has 1 unit. In sets: each order takes the units per order you set (less if the store's limit for this item is lower), then the next profile."
                    style={{ marginLeft: "8px", background: "rgba(255,255,255,0.06)", color: "#e2e8f0", border: "1px solid rgba(255,255,255,0.15)", borderRadius: "4px", padding: "2px 6px", fontSize: "11px" }}>
                    <option value="sets">in sets</option>
                    <option value="single">one by one (1 per order)</option>
                  </select>
                </div>
                {orderIn === "sets" && (
                  <div className="pricing-row">
                    <label htmlFor="buy-units-per-order">Units per order:</label>
                    <input id="buy-units-per-order" aria-label="Units per order" type="number" min="1" max={MAX_BULK_QUANTITY}
                      step="1" value={setSize} disabled={bulkRunning}
                      onChange={(e) => setSetSize(e.target.value)} style={{ width: "60px" }} />
                  </div>
                )}
                {(setsPlan?.text || setsPlan?.limit_text) && (
                  <div className="smart-plan" data-testid="sets-plan" style={{ fontSize: "12px" }}>
                    {setsPlan.text && <div><strong>Plan:</strong> {setsPlan.text}</div>}
                    {setsPlan.limit_text && <div className="smart-why" data-testid="store-limit">{setsPlan.limit_text}</div>}
                  </div>
                )}
                {cardWarning && (
                  <p role="status" className="bulk-msg bulk-msg-warn" data-testid="card-warning">
                    ⚠ {cardWarning}. Choose another card, or the bank may refuse it again after the OTP.
                  </p>
                )}
                {cartCleanup && !bulkRehearsal && (
                  <p role="status" className="bulk-msg" data-testid="cart-cleanup-note">🧹 {cartCleanup}</p>
                )}
                <div className="pricing-row total-row">
                  <span>Total Estimated:</span>
                  <span className="total-val">₹{Math.round(estimatedTotalPrice).toLocaleString("en-IN")}</span>
                </div>
              </div>

              {/* Delivery Address Card */}
              <div className="bulk-address-card">
                <div className="address-header">
                  <span>Shipping Details</span>
                </div>
                <DeliverToPicker value={deliverTo} onChange={setDeliverTo} disabled={bulkRunning} store={brandKey} />
                {autoPicked && <p className="auto-picked-note">{autoPicked}</p>}
                <div style={{ marginTop: "8px", display: "flex", alignItems: "center", gap: "8px", flexWrap: "wrap" }}>
                  <label htmlFor="checkout-gst-pick">GST invoice:</label>
                  <select
                    id="checkout-gst-pick"
                    value={gstRegistry.some((g) => g.gstin === gstNumber) ? gstNumber : gstNumber ? "custom" : ""}
                    onChange={(e) => {
                      const picked = gstRegistry.find((g) => g.gstin === e.target.value);
                      if (picked) {
                        setGstNumber(picked.gstin);
                        setGstBusinessName(picked.name);
                      } else if (e.target.value === "") {
                        setGstNumber("");
                        setGstBusinessName("");
                      } else {
                        setGstNumber(" ");
                      }
                    }}
                  >
                    <option value="">No GST invoice</option>
                    {gstRegistry.map((g) => (
                      <option key={g.gstin} value={g.gstin}>{g.name} · {g.gstin}</option>
                    ))}
                    <option value="custom">Other GSTIN…</option>
                  </select>
                </div>
                {gstNumber && (
                  <div style={{ marginTop: "6px", display: "flex", alignItems: "center", gap: "8px", flexWrap: "wrap" }}>
                    <input
                      id="croma-gst-number"
                      type="text"
                      value={gstNumber.trim()}
                      onChange={(e) => setGstNumber(e.target.value.toUpperCase())}
                      placeholder="15-character GSTIN"
                      maxLength={15}
                    />
                    <input
                      id="checkout-gst-business"
                      type="text"
                      value={gstBusinessName}
                      onChange={(e) => setGstBusinessName(e.target.value)}
                      placeholder="Legal business name"
                      maxLength={120}
                    />
                  </div>
                )}
                <p className="address-lines" style={{ fontSize: "11px", marginTop: "4px" }}>
                  {isCroma
                    ? "Entered on the Croma checkout page."
                    : brandName === "Flipkart"
                      ? "Applied with 'Use GST Invoice' on Flipkart's order summary; a profile where Flipkart shows no GST form is skipped (never ordered without GST)."
                      : brandName === "Amazon"
                        ? "Amazon gives a GST invoice only on an Amazon Business account with this GSTIN saved; with a GSTIN on normal accounts nothing is started."
                        : brandKey === "jiomart"
                          ? "The app adds the GSTIN in JioMart's cart; JioMart checks it against the GST register (business name + Active) before payment."
                          : brandKey === "reliance"
                            ? "The app enters the GSTIN at Reliance's checkout; if Reliance's own GST check refuses it, the app stops before payment."
                            : brandKey === "samsung"
                              ? "The app ticks Samsung's 'Need a GSTIN Invoice', types the GSTIN and checks Samsung's registered business name before payment."
                              : brandKey === "apple"
                                ? "The app chooses Apple's Business Invoice and confirms Apple's GSTIN check only when the business name matches; otherwise it stops."
                                : brandKey === "vivo"
                                  ? "The app ticks vivo's 'Use GSTIN' and types the GSTIN (vivo fixes the state code to 07 = Delhi; not yet tried on a real order)."
                                  : brandKey === "xiaomi"
                                    ? "GST invoices are not automated on Mi yet (Mi asks for a GSTIN plus a separate billing address)."
                                    : "GST invoices are not automated for this store."}{" "}
                  The GSTIN's state (07 = Delhi) should match the delivery address.
                </p>
              </div>
            </div>
          </div>

          {/* Middle Column: Multi-Account & Payment Rotation */}
          <div className="bulk-col bulk-col-config">
            {(STORE_NOTES[brandKey] || []).length > 0 && (
              // 18 Dec 2026 (owner): at most 2 lines that matter for this store + payment method (+ GST / several
              // units); every other store note one click away under "More"
              <div className="bulk-section-card store-notes-card" role="note" aria-label="Store limits and warnings" data-testid="store-notes">
                <h3 className="section-title">{brandName} limits & warnings</h3>
                {storeNotes.top.length ? (
                  <ul className="store-notes-list">
                    {storeNotes.top.map((note) => <li key={note}>{note}</li>)}
                  </ul>
                ) : (
                  <p className="section-hint" style={{ margin: 0 }}>Nothing special for this payment method on {brandName}.</p>
                )}
                {storeNotes.rest.length > 0 && (
                  <details className="store-notes-more">
                    <summary>More ({storeNotes.rest.length}) ▸</summary>
                    <ul className="store-notes-list">
                      {storeNotes.rest.map((note) => <li key={note}>{note}</li>)}
                    </ul>
                  </details>
                )}
              </div>
            )}
            {/* Account Selector: hidden 16 Dec 2026 (owner) - every Buy uses all signed-in profiles */}
            <div className="bulk-section-card" style={{ display: "none" }}>
              <h3 className="section-title">
                Browser Profile
                <span className="section-badge">Local</span>
              </h3>
              <p className="section-hint">Choose one of the local browser profiles configured for this store:</p>
              <div className="accounts-grid">
                {allAccounts.map((acc) => {
                  const configured = profileAccounts.find((p) => p.account === acc.id) || {};
                  return (
                    <button
                      key={acc.id}
                      type="button"
                      className={`account-card ${selectedAccount === acc.id ? "active" : ""}`}
                      onClick={() => {
                        setSelectedAccount(acc.id);
                        addLog(
                          `Switched active profile to Account ${acc.id} (${acc.profile})` +
                            (configured.email ? ` - login ID ${configured.email}.` : " - no login ID set.")
                        );
                      }}
                    >
                      <span className="account-avatar"></span>
                      <div className="account-details">
                        <span className="account-name">{configured.label || acc.name}</span>
                        <span className="account-desc">
                          {configured.email || "No ID set (uses browser session)"}
                          {configured.gst_number ? ` • GST ${configured.gst_number}` : ""}
                        </span>
                      </div>
                      {selectedAccount === acc.id && <span className="account-check">✓</span>}
                    </button>
                  );
                })}
              </div>
            </div>

            {/* Payment Method Selector */}
            <div className="bulk-section-card">
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <h3 className="section-title" style={{ margin: 0 }}>
                  Payment Method
                  <span className="section-badge" style={{ background: "#00b259" }}>{availablePaymentMethods.length} Available</span>
                </h3>
              </div>
              <p className="section-hint" style={{ marginTop: "4px" }}>Select payment option for {brandName} checkout:</p>
              <div style={{ display: "grid", gridTemplateColumns: "repeat(2, 1fr)", gap: "8px", marginTop: "10px" }}>
                {[
                  { id: "cards", label: "Credit / Debit Cards", icon: "", desc: "Use a locally configured card" },
                  { id: "emi", label: "EMI on Cards", icon: "", desc: "Use the configured card with EMI" },
                  { id: "upi", label: "UPI", icon: "", desc: upiMode === "upi_id_required"
                    ? "Your UPI ID (required: no QR here); you approve in your UPI app"
                    : "Your UPI ID (optional); you approve in your UPI app" },
                  { id: "cod", label: "Cash on Delivery", icon: "", desc: "Choose COD if the store offers it" },
                  { id: "netbanking", label: "Net Banking", icon: "", desc: "Pick your bank; you log in at the bank" },
                ].filter((option) => availablePaymentMethods.includes(option.id)).map((opt) => (
                  <button
                    key={opt.id}
                    type="button"
                    style={{
                      background: paymentMethod === opt.id ? "rgba(0, 178, 89, 0.22)" : "rgba(255, 255, 255, 0.04)",
                      border: paymentMethod === opt.id ? "1.5px solid #00b259" : "1px solid rgba(255, 255, 255, 0.1)",
                      borderRadius: "8px",
                      padding: "8px 10px",
                      textAlign: "left",
                      cursor: "pointer",
                      display: "flex",
                      flexDirection: "column",
                      gap: "2px",
                      transition: "all 0.15s ease"
                    }}
                    onClick={() => {
                      choosePaymentMethod(opt.id);
                      addLog(`Selected payment method: ${opt.label}`);
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", gap: "6px", flexWrap: "wrap" }}>
                      <span>{opt.icon}</span>
                      <strong style={{ color: "#fff", fontSize: "11px" }}>{opt.label}</strong>
                      {opt.id === "cod" && !approveEach && !bulkRehearsal && <span className="cod-now-badge" data-testid="cod-badge">places the order immediately</span>}
                    </div>
                    <span style={{ fontSize: "9.5px", color: "#94a3b8" }}>{opt.desc}</span>
                  </button>
                ))}
              </div>

              {paymentMethod === "upi" && (
                <div style={{ marginTop: "8px", padding: "8px 10px", background: "rgba(0,0,0,0.25)", borderRadius: "6px", display: "flex", alignItems: "center", gap: "8px" }}>
                  <span style={{ fontSize: "11px", color: "#cbd5e1" }}>UPI ID:</span>
                  <input
                    type="text"
                    value={upiId}
                    onChange={(e) => setUpiId(e.target.value)}
                    placeholder={upiIdRequired ? "name@bank (required)" : "name@bank (optional)"}
                    required={upiIdRequired}
                    aria-required={upiIdRequired}
                    aria-invalid={upiIdMissing}
                    data-testid="upi-id-input"
                    style={{ flex: 1, background: "rgba(255,255,255,0.06)", border: upiIdMissing ? "1px solid #f87171" : "1px solid rgba(255,255,255,0.15)", borderRadius: "4px", padding: "4px 8px", color: "#fff", fontSize: "11px" }}
                  />
                </div>
              )}
              {upiMode === "not_offered" && (
                // 24 Dec 2026 16:28 live: OPPO's payment page hides its UPI option (no QR, no UPI ID box on screen)
                <p className="card-check-note" data-testid="upi-not-offered-note">
                  {storeWord} does not offer UPI on its website: pay by card or Net Banking.
                </p>
              )}
              {paymentMethod === "upi" && (
                <p className="card-check-note" data-testid="upi-mode-note">
                  {upiMode === "upi_id_required"
                    ? <><b>{upiIdRequiredMessage}.</b>{upiIdMissing ? " Buy / Test stay off until a UPI ID (name@bank) is entered." : ""}</>
                    : upiMode === "not_seen"
                      ? `${storeWord}'s UPI payment page has not been seen yet; the UPI ID is optional.`
                      // 28 Dec 2026 (spec audit): on QR stores the app scans nothing and may never type the ID (Croma and
                      // Reliance Digital always show the QR), so say when a typed UPI ID is used
                      : `${storeWord} shows a UPI QR here (scan it with any UPI app); the UPI ID is optional and is typed only if ${storeWord} asks for one instead of the QR.`}
                </p>
              )}

              {(paymentMethod === "upi" || paymentMethod === "netbanking") && (
                <p className="card-check-note">
                  {bulkRehearsal
                    ? "Test only: the app stops at the store's \"Pay\" button; nothing is ordered."
                    : <>{approveEach
                      ? "The app stops at the store's \"Pay\" button and waits for your Approve (Approve each order myself)."
                      : "The app presses the store's \"Pay\" button by itself (it stops if the total is far above the searched price)."}
                      {" "}You then finish the payment yourself ({paymentMethod === "upi" ? "UPI PIN in your UPI app" : "login on your bank's page, by clicking and typing in the live view"});
                      the app never sees your PIN or bank password.</>}
                </p>
              )}
              {paymentMethod === "netbanking" && (
                <div style={{ marginTop: "8px", display: "flex", alignItems: "center", gap: "8px" }}>
                  <span style={{ fontSize: "11px", color: "#cbd5e1" }}>Bank:</span>
                  <select value={bankName} onChange={(e) => setBankName(e.target.value)}
                    style={{ flex: 1, background: "rgba(255,255,255,0.06)", border: "1px solid rgba(255,255,255,0.15)", borderRadius: "4px", padding: "4px 8px", color: "#fff", fontSize: "11px" }}>
                    <option value="">Choose your bank…</option>
                    {[...new Set(["HDFC Bank", "ICICI Bank", "State Bank of India", "Axis Bank", "Kotak Mahindra Bank", "Punjab National Bank", "Bank of Baroda", "Yes Bank", "IDFC FIRST Bank", "IndusInd Bank", ...(bankName ? [bankName] : [])])].map((b) => <option key={b} value={b}>{b}</option>)}
                  </select>
                </div>
              )}

              {paymentMethod === "cod" && (
                <div style={{ marginTop: "8px", padding: "8px 12px", background: "rgba(16, 185, 129, 0.12)", border: "1px solid rgba(16, 185, 129, 0.3)", borderRadius: "6px", display: "flex", alignItems: "center", gap: "8px" }}>
                  <span style={{ fontSize: "16px" }}></span>
                  <span style={{ fontSize: "11px", color: "#a7f3d0" }}>
                    <strong>Cash on Delivery:</strong>{" "}{approveEach
                      ? "each order stops at the store's final step and waits for your Approve (Approve each order myself). Untick that box next to Buy to place COD orders directly."
                      : "orders are placed directly (no approval). The bot stops only if the store's total cannot be read, the quantity is wrong, or the total is far above the searched price."}
                  </span>
                </div>
              )}

            </div>

            {["cards", "card", "credit_debit", "emi"].includes(paymentMethod) && (
            <div className="bulk-section-card" data-testid="card-pick">
              <h3 className="section-title" style={{ margin: 0 }}>Pay with card</h3>
              {cards.filter((c) => !c.test).length ? (
                <>
                  <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", marginTop: 8 }}>
                    <select aria-label="Card" value={selectedCardIndex}
                      onChange={(e) => { setSelectedCardIndex(Number(e.target.value)); setCardCvv(""); }}>
                      {cards.map((card, idx) => card.test ? null : (
                        <option key={card.id || idx} value={idx}>{card.label} · {card.brand}{card.kind ? ` ${card.kind === "debit" ? "Debit" : "Credit"}` : ""} •••• {card.last4}</option>
                      ))}
                    </select>
                    {selectedCard?.cvv_saved ? (
                      <small data-testid="cvv-saved" style={{ color: "#86efac" }}>CVV saved with this card</small>
                    ) : (
                      <input aria-label="CVV" type="password" inputMode="numeric" autoComplete="off"
                        placeholder="CVV"
                        maxLength={4} value={cardCvv}
                        style={{ width: 110, padding: "6px 8px", borderRadius: 6, border: "1px solid #334155", background: "#0f172a", color: "#e2e8f0" }}
                        onChange={(e) => setCardCvv(e.target.value.replace(/\D/g, "").slice(0, 4))} />
                    )}
                  </div>
                  {cards[selectedCardIndex] && !cards[selectedCardIndex].test && (
                    <div style={{ marginTop: 10 }}><CardImage card={cards[selectedCardIndex]} small /></div>
                  )}
                  <p className="section-hint" style={{ marginTop: 6 }}>
                    The app fills this card into the store's card form (or picks the store's saved card ending {cards[selectedCardIndex]?.last4}),
                    with {selectedCard?.cvv_saved ? "its saved CVV" : "this CVV"}, for every order of this buy (unless a profile has its own
                    card under Buy → Address and card per profile), and types the bank OTP you enter at the top of this window.
                    The card details are kept on this computer only, never sent anywhere else.
                  </p>
                  {cards[selectedCardIndex] && !cards[selectedCardIndex].test && !cards[selectedCardIndex].full_details && (
                    <div data-testid="complete-card" style={{ border: "1px solid #f87171", borderRadius: 8, padding: 10, marginTop: 8 }}>
                      <p className="section-hint" style={{ color: "#f87171", marginTop: 0 }}>
                        Only the last 4 digits of this card are saved, so the app cannot type it into the store. Complete it
                        once here (saved in Account Setup → Cards). The card details are kept on this computer only, never sent anywhere else.
                      </p>
                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                        <input aria-label="Name on card" placeholder="Name on card" autoComplete="off" value={fixCard.name}
                          onChange={(e) => setFixCard({ ...fixCard, name: e.target.value.toUpperCase() })} style={{ width: 160 }} />
                        <input aria-label="Full card number" placeholder={`Card number (ends ${cards[selectedCardIndex].last4})`} inputMode="numeric"
                          autoComplete="off" value={fixCard.number} style={{ width: 210 }}
                          onChange={(e) => setFixCard({ ...fixCard, number: e.target.value.replace(/\D/g, "").slice(0, 19).replace(/(\d{4})(?=\d)/g, "$1 ") })} />
                        <input aria-label="Expiry MM/YY" placeholder="MM/YY" inputMode="numeric" autoComplete="off" maxLength={5} style={{ width: 70 }}
                          value={fixCard.expiry} onChange={(e) => { const d = e.target.value.replace(/\D/g, "").slice(0, 4);
                            setFixCard({ ...fixCard, expiry: d.length > 2 ? `${d.slice(0, 2)}/${d.slice(2)}` : d }); }} />
                        <button type="button" className="btn" onClick={async () => {
                          setFixMsg("");
                          const digits = fixCard.number.replace(/\D/g, "");
                          const chosen = cards[selectedCardIndex];
                          if (!digits.endsWith(chosen.last4)) { setFixMsg(`That number does not end in ${chosen.last4}.`); return; }
                          try {
                            const ov = await (await fetch("/api/setup/overview")).json();
                            const list = (ov.cards || []).map((c) => (c.last4 === chosen.last4
                              ? { label: c.label, name: fixCard.name || c.name || c.label, number: digits, expiry: fixCard.expiry, bank: c.bank }
                              : (c.full_details ? { label: c.label, last4: c.last4, name: c.name, bank: c.bank }
                                 : { label: c.label, last4: c.last4, name: c.name, bank: c.bank, network: c.network })));
                            const res = await fetch("/api/setup/cards", { method: "PUT", headers: { "Content-Type": "application/json" },
                              body: JSON.stringify({ cards: list }) });
                            const data = await res.json();
                            if (!res.ok) throw new Error(data.error || `Server returned ${res.status}`);
                            const cfg = await (await fetch(`${apiBase}/config`)).json();
                            setCards((cfg.cards || []).map((card, index) => ({ ...card, id: `configured-${index}`,
                              color: CARD_GRADIENTS[index % CARD_GRADIENTS.length] })));
                            setFixCard({ number: "", expiry: "", name: "" });
                            setFixMsg("Saved: the app will now type this card into the store.");
                          } catch (err) { setFixMsg(err.message); }
                        }}>Save card</button>
                      </div>
                      {fixMsg && <p className="section-hint" style={{ marginBottom: 0 }}>{fixMsg}</p>}
                    </div>
                  )}
                  {selectedCard && !selectedCard.test && selectedCard.full_details && !selectedCard.cvv_saved && cardCvv.length < 3 && (
                    <p className="section-hint" style={{ color: "#f59e0b" }}>No CVV saved for this card: add it in Account Setup → Cards (or type it above for this Buy only).</p>
                  )}
                </>
              ) : (
                <p className="section-hint">No card saved yet. Add one in Account Setup → Cards (name, number, expiry).</p>
              )}
            </div>
            )}

            <div className="bulk-section-card" data-testid="simple-buy">
              <h3 className="section-title">
                Buy
                <span className="section-badge">{bulkRehearsal ? "Test only" : "Real order"}</span>
              </h3>
              <p className="section-hint">
                {quantity} {quantity === 1 ? "phone" : "phones"} with <strong>{paymentMethod === "cod" ? "Cash on Delivery" : (paymentMethod || "…").toUpperCase()}</strong>
                {bulkRehearsal ? <> · <strong>test only, nothing is ordered</strong></> : null}.
                {quantity === 1
                  ? " The first ticked profile that can take the order places it."
                  : ` On each ticked profile the app buys the most the store allows in one order, then the next profile, until all ${quantity} are done.`}
                {" "}{bulkRehearsal ? "Each order stops at the store's final step."
                  : approveEach ? "Each order stops at the store's final step and waits for your Approve."
                  : paymentMethod === "cod" ? "Orders are placed directly." : "Each order opens the payment page directly (UPI QR / bank page) for you to pay."}
              </p>
              {/* 18 Dec 2026 (owner, CF#19): which profiles this Buy uses, with each one's nickname and state; collapsed */}
              <div className="buy-profiles" data-testid="preflight">
                <button type="button" className="buy-profiles-toggle" aria-expanded={profilesOpen}
                  onClick={() => setProfilesOpen((o) => !o)} data-testid="profiles-toggle">
                  Profiles: <strong>{preflight ? `${profileSummary.ready} of ${profileSummary.total} ready` : `${profileRows.length} set up`}</strong>
                  {buyProfiles ? ` · using ${chosenRows.length || buyOrder.length}` : ""} {profilesOpen ? "▾" : "▸"}
                </button>
                {profilesOpen && (
                  <ul className="buy-profiles-list">
                    {profileRows.map((p) => {
                      const st = profileState(p, paymentMethod);
                      const nick = profileNick(p);
                      return (
                        <li key={p.account} className={st.ready ? "is-ready" : "is-not-ready"}>
                          <label>
                            <input type="checkbox" checked={buyOrder.includes(p.account)} disabled={bulkRunning}
                              onChange={() => toggleBuyProfile(p.account)} aria-label={`Use profile ${p.account}`} />
                            <span className="buy-profile-name">{nick || `Profile ${p.account}`}<small> #{p.account}</small></span>
                            <span className={`buy-profile-state state-${st.key}`} title={st.why || ""}>{st.text}</span>
                          </label>
                          {st.why && !st.ready && <small className="buy-profile-why">{st.why}</small>}
                        </li>
                      );
                    })}
                    <li className="buy-profiles-foot">
                      {buyProfiles
                        ? <button type="button" className="bulk-btn small" onClick={() => setBuyProfiles(null)} disabled={bulkRunning}>Use all set-up profiles</button>
                        : <small>All set-up profiles are used; the app skips signed-out and skipped ones by itself.</small>}
                    </li>
                  </ul>
                )}
              </div>
              {/* 27 Dec 2026 (owner, Phase B): address and card per profile, inside this one Buy (optional) */}
              <div className="buy-profiles" data-testid="profile-plan">
                <button type="button" className="buy-profiles-toggle" aria-expanded={planOpen}
                  onClick={() => setPlanOpen((o) => !o)} data-testid="profile-plan-toggle">
                  Address{cardPay ? " and card" : ""} per profile: <strong>{profileChoices.length
                    ? `${profileChoices.length} profile${profileChoices.length === 1 ? "" : "s"} with their own choice`
                    : "same for all"}</strong> {planOpen ? "▾" : "▸"}
                </button>
                {planOpen && (
                  <div style={{ marginTop: 6 }}>
                    <table className="bulk-units" style={{ width: "100%", tableLayout: "fixed" }}>
                      <thead><tr><th style={{ width: "22%" }}>Profile</th><th>Deliver to</th>{cardPay && <th>Card</th>}</tr></thead>
                      <tbody>
                        {buyOrder.map((acc) => {
                          const p = profilePlan[acc] || {};
                          const cardNo = p.card_index === undefined || p.card_index === "" ? null : Number(p.card_index);
                          const ownCard = cardNo !== null ? cards[cardNo] : null;
                          return (
                            <tr key={acc} data-testid={`plan-row-${acc}`}>
                              <td>{profileTitle(profileByAccount(acc), acc)}</td>
                              <td>
                                <select aria-label={`Deliver to for profile ${acc}`} value={p.address_id || ""} disabled={bulkRunning}
                                  style={{ width: "100%", minWidth: 0 }}
                                  onChange={(e) => setPlan(acc, "address_id", e.target.value)}>
                                  <option value="">Same as above</option>
                                  {planAddresses.map((a) => (
                                    <option key={a.id} value={a.id}>{String(a.label || "").includes(a.pincode) ? a.label : `${a.label} (${a.pincode})`}</option>
                                  ))}
                                  <option value="own">This profile's own saved address</option>
                                </select>
                              </td>
                              {cardPay && (
                                <td>
                                  <select aria-label={`Card for profile ${acc}`} value={cardNo === null ? "" : String(cardNo)} disabled={bulkRunning}
                                    style={{ width: "100%", minWidth: 0 }}
                                    onChange={(e) => setPlan(acc, "card_index", e.target.value)}>
                                    <option value="">Same as above</option>
                                    {cards.map((card, idx) => card.test ? null : (
                                      <option key={card.id || idx} value={String(idx)}>{card.label} •••• {card.last4}</option>
                                    ))}
                                  </select>
                                  {ownCard && ownCard.full_details && !ownCard.cvv_saved && cardNo !== selectedCardIndex && (
                                    <small style={{ display: "block", color: "#f59e0b" }}>No CVV saved for this card</small>
                                  )}
                                </td>
                              )}
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                    <p className="section-hint" style={{ marginTop: 6 }}>
                      An address the store account does not have yet is added on the store at checkout. A card not saved on the
                      store is typed at its payment step (the store's offer to save the card is declined).
                      {profileChoices.length ? <> <button type="button" className="bulk-btn small" disabled={bulkRunning}
                        onClick={() => setProfilePlan({})}>Same for all</button></> : null}
                    </p>
                  </div>
                )}
              </div>
              {outcome && (
                <div className={`run-outcome is-${outcome.tone}`} role="status" data-testid="run-outcome">
                  <p>
                    {outcome.sentence}
                    {outcome.action.kind === "none" && outcome.action.label ? <> Next: {outcome.action.label}</> : null}
                  </p>
                  {outcome.action.kind !== "none" && outcome.action.label && (
                    <button type="button" className="run-outcome-btn" onClick={() => runOutcomeAction(outcome.action)}
                      disabled={bulkRunning}>
                      {outcome.action.label} →
                    </button>
                  )}
                  {outcomeNote && <small className="run-outcome-note">{outcomeNote}</small>}
                </div>
              )}
            </div>

            {/* Bulk purchase: many separate orders */}
            <div className="bulk-section-card">
              <h3 className="section-title">
                Progress
                {bulkBatch && bulkBatch.status !== "idle" && <span className="section-badge">{bulkBatch.status}</span>}
              </h3>
              {!(bulkBatch && bulkBatch.status !== "idle") && <p className="section-hint">Nothing running.</p>}
              <details style={{ marginTop: "6px", display: "none" }}>
              <summary style={{ cursor: "pointer", fontSize: "12px", color: "#94a3b8" }}>Advanced: plan the orders yourself</summary>
              <p className="section-hint">
                Buys the total as separate orders, one after another, using the payment method and GST above.
                Each order stops for your approval and the batch stops at the first order that is not confirmed.
                With UPI / net banking the batch goes on by itself once the store shows the payment as done.
              </p>
              <div style={{ display: "flex", gap: "10px", flexWrap: "wrap", alignItems: "center", fontSize: "13px" }}>
                <label>
                  Total units{" "}
                  <input type="number" min="1" max="500" value={bulkTotal} disabled={bulkRunning}
                    onChange={(e) => setBulkTotal(e.target.value)} style={{ width: "80px" }} aria-label="Total units" />
                </label>
                <label>
                  Units per order{" "}
                  <input type="number" min="1" max={MAX_BULK_QUANTITY} value={bulkPerOrder} disabled={bulkRunning}
                    onChange={(e) => { setBulkPerOrder(e.target.value); setBulkTouched((t) => ({ ...t, perOrder: true })); }}
                    style={{ width: "60px" }} aria-label="Units per order" />
                </label>
              </div>
              <div style={{ marginTop: "8px", fontSize: "12px" }}>
                Profiles to rotate:{" "}
                {allAccounts.filter((acc) => !configuredProfiles.size || configuredProfiles.has(acc.id) || bulkAccounts.includes(acc.id)).map((acc) => (
                  <label key={acc.id} style={{ marginRight: "8px" }}>
                    <input type="checkbox" checked={bulkAccounts.includes(acc.id)} disabled={bulkRunning}
                      onChange={() => { toggleBulkAccount(acc.id); setBulkTouched((t) => ({ ...t, accounts: true })); }} /> {acc.id}
                  </label>
                ))}
              </div>
              {bulkTotalNum > 0 && (
                <p className="section-hint" style={{ marginTop: "6px" }}>
                  Plan: <strong>{bulkOrderCount} {bulkOrderCount === 1 ? "order" : "orders"}</strong> ({bulkPerOrderNum} per order
                  {bulkTotalNum % bulkPerOrderNum ? `, last one ${bulkTotalNum % bulkPerOrderNum}` : ""}), rotating
                  profiles {bulkAccounts.join(", ")}. Estimated ₹{(unitPriceNum * bulkTotalNum).toLocaleString("en-IN")}.
                </p>
              )}
              {smartPlan && (
                <div className="smart-plan" data-testid="smart-plan">
                  <div><strong>Smart plan:</strong> {smartPlan.orders} {smartPlan.orders === 1 ? "order" : "orders"} ·{" "}
                    {smartPlan.plan.map((o) => `${o.quantity} on profile ${o.account}`).join(", ")}
                    {smartPlan.shortfall ? <> · <strong>{smartPlan.shortfall} not covered</strong></> : null}
                  </div>
                  {smartPlan.why.map((w) => <div key={w} className="smart-why">{w}</div>)}
                  {smartDiffers && !bulkRunning && (
                    <button type="button" className="smart-apply" onClick={applySmartPlan}>Use smart plan</button>
                  )}
                </div>
              )}
              {bulkErrors.map((w) => (
                <p key={w} role="alert" className="bulk-msg bulk-msg-error">✕ {w}</p>
              ))}
              {bulkWarnings.map((w) => (
                <p key={w} role="status" className="bulk-msg bulk-msg-warn">⚠ {w}</p>
              ))}
              <label style={{ display: "flex", gap: "8px", alignItems: "center", marginTop: "8px", color: "#fbbf24", fontSize: "12px" }}>
                <span>Auto-approve orders up to ₹</span>
                <input type="number" min="0" max="200000" value={autoCap} disabled={bulkRunning} placeholder="off"
                  onChange={(e) => setAutoCap(e.target.value)} aria-label="Auto-approve up to"
                  style={{ width: "100px" }} />
                <span>(empty = approve each order yourself; a price jump always waits)</span>
              </label>
              <label style={{ display: "flex", gap: "8px", alignItems: "flex-start", marginTop: "8px", color: "#a7f3d0", fontSize: "12px" }}>
                <input type="checkbox" checked={fillMode} disabled={bulkRunning}
                  onChange={(e) => setFillMode(e.target.checked)} aria-label="Fill each profile then switch" />
                <span>Fill each profile to the most the store allows, then switch to the next profile by itself until the
                  total is done (store limits are learned as it goes). Up to{" "}
                  <input type="number" min="1" max="20" value={ordersPerProfile} disabled={bulkRunning || !fillMode}
                    onChange={(e) => setOrdersPerProfile(e.target.value)} aria-label="Orders per profile" style={{ width: "50px" }} />
                  {" "}orders per profile.</span>
              </label>
              {fillMode && (
                <label style={{ display: "flex", gap: "8px", alignItems: "flex-start", marginTop: "6px", color: "#a7f3d0", fontSize: "12px" }}>
                  <input type="checkbox" checked={methodFallback} disabled={bulkRunning}
                    onChange={(e) => setMethodFallback(e.target.checked)} aria-label="Try other payment methods" />
                  <span>If a profile refuses this payment method (e.g. "Cash on Delivery unavailable"), try its other methods
                    (UPI, net banking) before the next profile. UPI / net banking still wait for you to pay.</span>
                </label>
              )}
              <label style={{ display: "flex", gap: "8px", alignItems: "flex-start", marginTop: "8px", color: "#93c5fd", fontSize: "12px" }}>
                <input type="checkbox" checked={bulkRehearsal} disabled={bulkRunning}
                  onChange={(e) => setBulkRehearsal(e.target.checked)} aria-label="Rehearsal" />
                <span>Rehearsal: run every order to its final step on its profile, then stop it there. Nothing is ordered.</span>
              </label>
              <label style={{ display: "flex", gap: "8px", alignItems: "flex-start", marginTop: "8px", color: "#fbbf24", fontSize: "12px" }}>
                <input type="checkbox" checked={bulkConfirm} disabled={bulkRunning}
                  onChange={(e) => setBulkConfirm(e.target.checked)} />
                <span>I confirm {bulkOrderCount || "these"} real {bulkOrderCount === 1 ? "order" : "orders"} will be placed automatically.</span>
              </label>
              <label style={{ display: "block", marginTop: "6px", fontSize: "12px" }}>
                Type the total units ({bulkTotalNum || "?"}) to confirm:{" "}
                <input type="text" value={bulkConfirmText} disabled={bulkRunning}
                  onChange={(e) => setBulkConfirmText(e.target.value)} style={{ width: "70px" }} aria-label="Confirm total units" />
              </label>
              <div style={{ display: "flex", gap: "8px", marginTop: "10px" }}>
                <button type="button" className="bulk-btn" onClick={handleBulkStart}
                  disabled={!apiBase || bulkRunning || bulkTotalNum < 1 || bulkErrors.length > 0 || upiIdMissing || (!bulkRehearsal && (!bulkConfirm || bulkConfirmText.trim() !== String(bulkTotalNum)))}>
                  {bulkRehearsal ? "Start rehearsal" : "Start bulk purchase"}
                </button>
                <button type="button" className="bulk-btn" onClick={() => bulkControl("pause")}
                  disabled={!bulkBatch || bulkBatch.status !== "running"}>
                  Pause
                </button>
                <button type="button" className="bulk-btn" onClick={() => bulkControl("resume", { job_id: bulkBatch?.id })}
                  disabled={!bulkBatch || !["paused", "failed", "stopped"].includes(bulkBatch.status)}>
                  Resume
                </button>
                <button type="button" className="bulk-btn" onClick={handleBulkStop}
                  disabled={!bulkBatch || !["running", "paused"].includes(bulkBatch.status)}>
                  Cancel bulk
                </button>
              </div>
              </details>
              {bulkError && <p style={{ color: "#f87171", fontSize: "12px", marginTop: "6px" }}>{bulkError}</p>}
              {bulkBatch && ["running", "paused"].includes(bulkBatch.status) && (
                <button type="button" className="bulk-btn" style={{ marginTop: "8px" }} onClick={handleBulkStop}>Stop all</button>
              )}
              {bulkBatch && bulkBatch.status !== "idle" && (
                <div style={{ marginTop: "10px", fontSize: "12px" }} data-testid="buy-progress">
                  {bulkBatch.fill ? (
                    <>
                      <strong data-testid="buy-progress-headline">{fillProgressHeadline(bulkBatch)}</strong> · {bulkBatch.status.toUpperCase()}. {bulkBatch.message}
                      {(bulkBatch.fill.log || []).length > 0 && (
                        <ul style={{ margin: "6px 0 0 16px", padding: 0 }}>
                          {bulkBatch.fill.log.slice(-8).map((line, i) => <li key={i}>{line}</li>)}
                        </ul>
                      )}
                    </>
                  ) : (
                    <>
                      <strong>{bulkBatch.id}</strong>: {bulkBatch.status.toUpperCase()}, {bulkBatch.orders_done}/{bulkBatch.orders_planned} orders,{" "}
                      {bulkBatch.units_done}/{bulkBatch.total_units} units. {bulkBatch.message}
                    </>
                  )}
                  {(bulkBatch.items || []).length > 0 && (
                    <table className="bulk-units">
                      <thead><tr><th>#</th><th>Profile</th><th>Qty</th><th>Address · card</th><th>State</th><th>Detail</th><th></th></tr></thead>
                      <tbody>
                        {bulkBatch.items.map((u) => (
                          <tr key={u.idx} className={`unit-${u.status.toLowerCase()}`}>
                            <td>{u.idx}</td><td title={`Profile ${u.account}`}>{profileTitle(profileByAccount(u.account), u.account)}</td><td>{u.quantity}</td>
                            <td data-testid={`unit-choice-${u.idx}`}>{u.address || "—"}{u.card_last4 ? <><br /><small>card •••• {u.card_last4}</small></> : null}</td>
                            <td><strong>{u.status.replace("_", " ")}</strong>{u.attempts > 1 ? ` (try ${u.attempts})` : ""}</td>
                            <td>{u.order_id || (u.detail || "").slice(0, 70)}</td>
                            <td>
                              {u.status === "REQUIRES_REVIEW" && (
                                <>
                                  <button type="button" className="bulk-btn small" title="Open this profile's My Orders on the store and decide from it"
                                    onClick={() => bulkControl("review", { job_id: bulkBatch.id, index: u.idx, resolution: "check" })}>Check store</button>
                                  <button type="button" className="bulk-btn small" title="I checked My Orders: this order exists"
                                    onClick={() => bulkControl("review", { job_id: bulkBatch.id, index: u.idx, resolution: "confirmed" })}>Placed</button>
                                  <button type="button" className="bulk-btn small" title="I checked My Orders: no order was placed"
                                    onClick={() => bulkControl("review", { job_id: bulkBatch.id, index: u.idx, resolution: "not_placed" })}>Not placed</button>
                                </>
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  )}
                  {!(bulkBatch.items || []).length && (bulkBatch.results || []).length > 0 && (
                    <ol style={{ margin: "6px 0 0 16px", padding: 0 }}>
                      {bulkBatch.results.map((r) => (
                        <li key={r.index}>
                          Order {r.index}: profile {r.account}, qty {r.quantity}{r.address ? `, to ${r.address}` : ""}
                          {r.card_last4 ? `, card •••• ${r.card_last4}` : ""}, <strong>{r.status}</strong>
                          {r.detail ? `: ${r.detail}` : ""}
                        </li>
                      ))}
                    </ol>
                  )}
                </div>
              )}
            </div>
          </div>

          {/* Right Column: Execution Stepper & Terminal Console */}
          <div className="bulk-col bulk-col-terminal">
            {/* Pipeline Stepper */}
            <div className="bulk-section-card">
              <h3 className="section-title">Checkout steps</h3>
              <div className="pipeline-steps">
                {pipelineSteps.map((st) => {
                  let stepState = "pending";
                  if (currentStep > st.id || botStatus === "completed") stepState = "done";
                  else if (currentStep === st.id) stepState = "active";

                  return (
                    <div key={st.id} className={`pipeline-step step-${stepState}`}>
                      <div className="step-circle">
                        {stepState === "done" ? "✓" : st.id}
                      </div>
                      <div className="step-info">
                        <span className="step-title">{st.name}</span>
                        <span className="step-desc">{st.desc}</span>
                      </div>
                      {stepState === "active" && <span className="step-pulse" />}
                    </div>
                  );
                })}
              </div>
            </div>

            {/* Payment Gateway Alert / UPI QR Code / COD Confirmation Banner */}
            {notification && (botStatus === "completed" || botStatus === "cancelled" || botStatus === "awaiting_upi_qr" || botStatus === "awaiting_bank" || botStatus === "awaiting_confirmation") && (() => {
              // 28 Dec 2026 (live test H): "COD not available" was read as COD CONFIRMED (any status with "COD")
              const kind = notificationKind(notification);
              const isCodConfirmed = kind === "cod_confirmed";
              const isUpiActive = kind === "upi";
              const isSuccessBanner = isCodConfirmed || isUpiActive;

              return (
                <div style={{
                  background: isSuccessBanner
                    ? "linear-gradient(90deg, rgba(16, 185, 129, 0.25), rgba(6, 182, 212, 0.2))"
                    : "linear-gradient(90deg, rgba(239, 68, 68, 0.25), rgba(245, 158, 11, 0.2))",
                  border: isSuccessBanner
                    ? "1px solid rgba(16, 185, 129, 0.6)"
                    : "1px solid rgba(239, 68, 68, 0.6)",
                  borderRadius: "10px",
                  padding: "14px 18px",
                  marginBottom: "14px",
                  display: "flex",
                  alignItems: "flex-start",
                  gap: "14px",
                  boxShadow: isSuccessBanner
                    ? "0 4px 20px rgba(16, 185, 129, 0.25)"
                    : "0 4px 20px rgba(239, 68, 68, 0.25)"
                }}>
                  <span style={{ fontSize: "30px", marginTop: "2px" }}>
                    {isCodConfirmed ? "" : isUpiActive ? "" : "⚠"}
                  </span>
                  <div style={{ flex: 1 }}>
                    <div style={{ display: "flex", alignItems: "center", gap: "8px", flexWrap: "wrap" }}>
                      <strong style={{
                        color: isSuccessBanner ? "#34d399" : "#f87171",
                        fontSize: "14px",
                        letterSpacing: "0.5px"
                      }}>
                        {notification.status ? notification.status.toUpperCase() : "ALERT"}
                      </strong>
                      <span style={{
                        background: isSuccessBanner ? "#10b981" : "#ef4444",
                        color: "#fff",
                        fontSize: "10px",
                        padding: "2px 8px",
                        borderRadius: "4px",
                        fontWeight: "700"
                      }}>
                        {isCodConfirmed ? "COD CONFIRMED" : isUpiActive ? "UPI FLOW ACTIVE" : "ACTION REQUIRED"}
                      </span>
                    </div>

                    {isCodConfirmed ? (
                      <>
                        <p style={{ margin: "6px 0 0", color: "#f1f5f9", fontSize: "13px", lineHeight: "1.5" }}>
                          <strong>Cash on Delivery:</strong> {notification.reason || "Review the order status in the store browser."}
                        </p>
                      </>
                    ) : isUpiActive ? (
                      <>
                        <p style={{ margin: "6px 0 0", color: "#f1f5f9", fontSize: "13px", lineHeight: "1.5" }}>
                          <strong>UPI flow active:</strong> Continue and verify the payment in the visible store browser.
                        </p>
                        <div style={{ marginTop: "8px", display: "flex", gap: "10px", alignItems: "center" }}>
                          <a
                            href={`${apiBase}/live-view`}
                            target="_blank"
                            rel="noreferrer"
                            style={{
                              display: "inline-flex",
                              alignItems: "center",
                              gap: "6px",
                              background: "#10b981",
                              color: "#fff",
                              padding: "6px 14px",
                              borderRadius: "6px",
                              fontSize: "12px",
                              fontWeight: "700",
                              textDecoration: "none"
                            }}
                          >
                            ↗ Open Live View
                          </a>
                          <span style={{ fontSize: "11px", color: "#94a3b8" }}>
                            Or scan from the Live view below
                          </span>
                        </div>
                      </>
                    ) : (
                      <>
                        <p style={{ margin: "6px 0 0", color: "#f1f5f9", fontSize: "13px", lineHeight: "1.5" }}>
                          <strong>Reason:</strong> {notification.reason || "Action required on payment portal."}
                        </p>
                        <div style={{ marginTop: "6px", padding: "6px 10px", background: "rgba(0,0,0,0.35)", borderRadius: "6px", fontSize: "11px", color: "#94a3b8" }}>
                          <strong>Notice:</strong> Check the live view to complete or verify your checkout.
                        </div>
                      </>
                    )}
                  </div>
                </div>
              );
            })()}

            {/* Live Streaming Terminal & Desktop Screen Mirror */}
            <div className="bulk-section-card terminal-card">
              <div className="terminal-header">
                <div className="screen-view-tabs">
                  <button
                    type="button"
                    className={`screen-tab-btn ${screenTab === "screen" ? "active" : ""}`}
                    onClick={() => setScreenTab("screen")}
                  >
                    Live view
                  </button>
                  <button
                    type="button"
                    className={`screen-tab-btn ${screenTab === "terminal" ? "active" : ""}`}
                    onClick={() => setScreenTab("terminal")}
                  >
                    Activity log
                  </button>
                </div>
                <span className={`terminal-badge ${screenTab === "screen" ? "badge-screen" : ""}`}>
                  {screenTab === "screen" ? "Live" : "LIVE STREAM"}
                </span>
              </div>

              {botStatus === "error" && notification?.status === "COD not available" && (
                <div className="final-approval-panel" role="status" style={{ background: "#fffbeb", borderColor: "#f59e0b", color: "#78350f" }}>
                  <div>
                    <strong>Cash on Delivery is not available on {brandName} for this item right now.</strong>
                    <p>{notification.reason} The store only offers online payment (UPI / cards / netbanking) here.</p>
                  </div>
                </div>
              )}

              {upi && <UpiPayPanel upi={upi} clock={clock} brandName={brandName} netBanking={netBankingStep} />}

              {finalPending && (
                <div className="final-approval-panel" role="alert">
                  <div>
                    <strong>Final step reached. Nothing has been submitted yet.</strong>
                    <p>
                      The bot stopped before <b>“{finalPending.label}”</b>
                      {finalPending.total ? <> · page shows total <b>{finalPending.total}</b></> : null}.
                      Check the product, address, quantity and payment in the live view below.
                      {isQrStep && " Approving opens the store's UPI QR here; the order is placed only when you pay it."}
                      {isBankStep && (paymentMethod === "netbanking"
                        ? " Approving opens your bank's page in the store window; log in at your bank in the live view (the app never types bank details). The order is placed only when that payment succeeds."
                        : " Approving opens the bank / card payment page in the store window; log in or enter the OTP in the live view. The order is placed only when that payment succeeds.")}
                    </p>
                    {finalPending.price_warning && (
                      <p className="final-price-warning">⚠ {finalPending.price_warning}</p>
                    )}
                  </div>
                  <div className="final-approval-actions">
                    <button type="button" className="final-approve-btn" onClick={handleApproveFinal} disabled={approving}>
                      {approving ? "Approving…" : (isQrStep ? "Approve & show UPI QR" : isBankStep ? "Approve & open the payment page" : "Approve and place order")}
                    </button>
                    <button type="button" className="final-cancel-btn" onClick={handleResetBot} disabled={approving}>
                      Stop, do not order
                    </button>
                  </div>
                </div>
              )}

              {screenTab === "screen" ? (
                <div className="desktop-screen-viewport">
                  <div className="screen-browser-bar">
                    <div className="screen-url-bar">
                      <span className="lock-icon"></span>
                      <span className="url-text">{liveUrl || "https://www.samsung.com/in/"}</span>
                    </div>
                    <span className="browser-profile-tag">account_{selectedAccount}</span>
                    <a
                      href={`${apiBase}/live-view`}
                      target="_blank"
                      rel="noreferrer"
                      className="btn-popout-screen"
                      title="Open full live Chrome screen stream in a separate tab or window"
                    >
                      ↗ Open in new tab
                    </a>
                  </div>
                  <div className="screen-display-area">
                    {liveScreenshot ? (
                      <div className="screen-img-wrapper">
                        <img
                          src={liveScreenshot}
                          alt="Live store window; click to click there"
                          className={`screen-live-img is-clickable${liveBusy ? " is-busy" : ""}`}
                          title="Click here to click the same spot in the store window"
                          onClick={handleLiveClick}
                        />
                        {clickMark && (
                          <span key={clickMark.at} className="live-click-mark" style={{ left: `${clickMark.left}%`, top: `${clickMark.top}%` }} aria-hidden="true" />
                        )}
                        <span className="screen-live-tag">Live · clickable</span>
                      </div>
                    ) : (
                      <div className="screen-idle-placeholder">
                        <div className="placeholder-icon"></div>
                        <h4>Live view will appear here</h4>
                        <p>Active Profile: <code>account_{selectedAccount}</code></p>
                        <p className="placeholder-sub">
                          Press <strong>"Buy"</strong> to see the store page live here.
                        </p>
                        <div className="os-hint-box">
                          The store page is shown here while the run is active.
                        </div>
                      </div>
                    )}
                  </div>
                  {liveScreenshot && (
                    <div className="live-type-row" data-testid="live-type">
                      <label className="live-type-label" htmlFor={`live-type-${brandKey}`}>Type into the store window</label>
                      <div className="live-type-controls">
                        <input
                          id={`live-type-${brandKey}`}
                          type="text"
                          value={liveText}
                          autoComplete="off"
                          placeholder="Click a box in the live view first, then type or paste here"
                          onChange={(e) => setLiveText(e.target.value.slice(0, 500))}
                          onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); handleLiveType(); } }}
                          disabled={liveBusy}
                        />
                        <label className="live-type-enter">
                          <input type="checkbox" checked={liveEnter} onChange={(e) => setLiveEnter(e.target.checked)} /> Enter
                        </label>
                        <button type="button" className="btn-start-bot live-type-send" onClick={handleLiveType} disabled={liveBusy || (!liveText && !liveEnter)}>
                          {liveBusy ? "Sending…" : "Send"}
                        </button>
                      </div>
                      <p className="live-type-note">
                        Clicks and typing go to the store window on the owner's computer.
                        {liveNote ? <> <span className="live-type-result">{liveNote}</span></> : null}
                      </p>
                    </div>
                  )}
                </div>
              ) : (
                <div className="terminal-output">
                  {logs.map((log, index) => (
                    <div key={index} className={`terminal-line ${log.includes("SUCCESS") ? "line-success" : log.includes("START") ? "line-start" : log.includes("ACTION") ? "line-action" : log.includes("HANDOFF") ? "line-handoff" : ""}`}>
                      {log}
                    </div>
                  ))}
                  <div ref={logsEndRef} />
                </div>
              )}
            </div>

            {/* Controls */}
            <div className="bulk-actions-footer">
              <button
                type="button"
                className="btn-launch-browser"
                style={{ display: "none" }}
                onClick={handleLaunchBrowser}
                disabled={!apiBase || browserLaunching || ["starting", "running", "awaiting_otp", "awaiting_upi_qr", "awaiting_bank", "awaiting_confirmation"].includes(botStatus)}
              >
                {browserLaunching ? "Launching..." : "Launch Browser Profile"}
              </button>
              {["running", "awaiting_otp", "awaiting_upi_qr", "awaiting_bank", "awaiting_confirmation"].includes(botStatus) ? (
                <button
                  type="button"
                  className="btn-stop-bot"
                  onClick={handleResetBot}
                >
                  Stop Automation
                </button>
              ) : (
                <>
                  {/* 18 Dec 2026 (owner): Test only next to Buy; drives the same rehearsal flag as the Advanced box */}
                  <label className="test-only-toggle" data-testid="test-only-toggle"
                    title="Runs every order to the store's final step on its profile and stops there. Nothing is ordered or paid.">
                    <input type="checkbox" checked={bulkRehearsal} disabled={bulkRunning}
                      onChange={(e) => setBulkRehearsal(e.target.checked)} aria-label="Test only (nothing ordered)" />
                    Test only (nothing ordered)
                  </label>
                  {!bulkRehearsal && (
                    <label className="test-only-toggle approve-each-toggle" data-testid="approve-each-toggle"
                      title="On: every order stops at the store's final step and waits for you to press Approve (Cash on Delivery too). Off (this window only): pressing Buy approves each order of this run, Cash on Delivery is placed directly and card / UPI / net banking go straight to the payment page (you still pay there). Wrong total, price jump or wrong quantity always waits.">
                      <input type="checkbox" checked={approveEach} disabled={bulkRunning}
                        onChange={(e) => setApproveEach(e.target.checked)} aria-label="Approve each order myself" />
                      Approve each order myself
                    </label>
                  )}
                  <button
                    ref={buyBtnRef}
                    type="button"
                    className={`btn-start-bot${bulkRehearsal ? " is-test" : ""}`}
                    onClick={handleStartBot}
                    disabled={!apiBase || bulkRunning || !availablePaymentMethods.includes(paymentMethod) || upiIdMissing}
                    title={upiIdMissing ? upiIdRequiredMessage : undefined}
                  >
                    {bulkRehearsal ? `▶ Test ${quantity} (nothing ordered)` : `▶ Buy ${quantity}`}
                  </button>
                </>
              )}
            </div>
          </div>
        </div>

        {/* Floating Interactive OTP Pop-Out Window (store login OTP). Never while the bank's OTP banner is up:
            17 Dec 2026 a stale otp_required greyed the whole modal over the bank OTP box. */}
        {(botStatus === "awaiting_otp" || (otpRequired && !bankStepOpen)) && (
          <div
            style={{
              position: "absolute",
              top: 0,
              left: 0,
              right: 0,
              bottom: 0,
              background: "rgba(5, 10, 20, 0.88)",
              backdropFilter: "blur(8px)",
              zIndex: 9999,
              display: "flex",
              justifyContent: "center",
              alignItems: "center",
              animation: "fadeIn 0.25s ease-out",
            }}
          >
            <div
              style={{
                width: "480px",
                maxWidth: "92%",
                background: "linear-gradient(145deg, #111827 0%, #1f2937 100%)",
                border: "2px solid #00b259",
                borderRadius: "16px",
                padding: "26px",
                boxShadow: "0 20px 50px rgba(0, 178, 89, 0.35)",
                textAlign: "center",
                color: "#fff",
              }}
            >
              <div style={{ fontSize: "42px", marginBottom: "8px" }}></div>
              <h3 style={{ margin: "0 0 6px", fontSize: "20px", fontWeight: "700", color: "#f9fafb" }}>
                {brandName} Login OTP Verification
              </h3>
              <p style={{ margin: "0 0 16px", fontSize: "13px", color: "#9ca3af", lineHeight: "1.5" }}>
                Enter the verification code sent to the account signed in to the visible browser.
              </p>

              {/* Digital OTP Input Box */}
              <div style={{ margin: "18px 0" }}>
                <input
                  type="text"
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  maxLength={8}
                  value={otpCode}
                  onChange={(e) => setOtpCode(e.target.value.replace(/\D/g, "").slice(0, 8))}
                  onPaste={(e) => {
                    e.preventDefault();
                    setOtpCode(String(e.clipboardData.getData("text") || "").replace(/\D/g, "").slice(0, 8));
                  }}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && otpCode.length >= 4) handleSubmitOtp();
                  }}
                  autoFocus
                  placeholder="• • • • • •"
                  style={{
                    width: "220px",
                    padding: "12px",
                    fontSize: "24px",
                    fontWeight: "700",
                    letterSpacing: "8px",
                    textAlign: "center",
                    background: "#030712",
                    border: "2px solid #10b981",
                    borderRadius: "10px",
                    color: "#34d399",
                    outline: "none",
                    boxShadow: "0 0 15px rgba(16, 185, 129, 0.3)",
                  }}
                />
              </div>

              {/* Action Buttons */}
              <div style={{ display: "flex", flexDirection: "column", gap: "10px", marginTop: "20px" }}>
                {otpCode.length > 0 && otpCode.length < 4 && (
                  <p style={{ margin: "-8px 0 8px", fontSize: "12px", color: "#fbbf24" }}>Enter 4 to 8 digits (paste works too).</p>
                )}
                {otpError && (
                  <p role="alert" style={{ margin: "-8px 0 8px", fontSize: "12px", color: "#fca5a5" }}>{otpError}</p>
                )}
                <button
                  type="button"
                  disabled={otpSubmitting || otpCode.length < 4}
                  onClick={handleSubmitOtp}
                  style={{
                    background: "linear-gradient(135deg, #10b981 0%, #059669 100%)",
                    color: "#fff",
                    border: "none",
                    padding: "12px",
                    borderRadius: "8px",
                    fontSize: "14px",
                    fontWeight: "700",
                    opacity: otpSubmitting || otpCode.length < 4 ? 0.55 : 1,
                    cursor: otpSubmitting || otpCode.length < 4 ? "not-allowed" : "pointer",
                    boxShadow: "0 4px 15px rgba(16, 185, 129, 0.4)",
                    transition: "transform 0.1s ease",
                  }}
                >
                  {otpSubmitting ? `Submitting OTP to ${brandName}...` : "✓ Submit OTP & Continue Checkout"}
                </button>

                <div style={{ display: "flex", gap: "10px" }}>
                  <button
                    type="button"
                    onClick={() => {
                      window.open(`${apiBase}/live-view`, `${brandName}OTPStream`, "width=540,height=700,resizable=yes,scrollbars=yes");
                    }}
                    style={{
                      flex: 1,
                      background: "rgba(255, 255, 255, 0.08)",
                      border: "1px solid rgba(255, 255, 255, 0.18)",
                      color: "#e2e8f0",
                      padding: "8px",
                      borderRadius: "6px",
                      fontSize: "12px",
                      cursor: "pointer",
                    }}
                  >
                    ↗ Open in new tab Floating Window
                  </button>
                  <button
                    type="button"
                    onClick={() => setOtpRequired(false)}
                    style={{
                      background: "transparent",
                      border: "none",
                      color: "#9ca3af",
                      padding: "8px",
                      fontSize: "12px",
                      cursor: "pointer",
                      textDecoration: "underline",
                    }}
                  >
                    Dismiss
                  </button>
                </div>
              </div>

              <div style={{ marginTop: "14px", fontSize: "11px", color: "#6b7280" }}>
                <strong>Tip:</strong> You can also open the live view in a new tab and enter the OTP there there or right here in this floating window.
              </div>
            </div>
          </div>
        )}
        {configurationError && (
          <div className="bulk-config-error" role="alert">
            {configurationError}
          </div>
        )}
      </div>
    </div>
  );
}



// 16 Dec 2026 (owner): the bank's card OTP is typed HERE; the bot types it into the bank page and submits it.
// 17 Dec 2026 (client): one form only, rendered in the banner at the top of the modal (large). Paste strips
// non-digits, Enter submits from 4 digits, a Paste button reads the clipboard where the browser allows it.
const onlyDigits = (value) => String(value || "").replace(/\D/g, "").slice(0, 8);

function BankOtpForm({ upi, apiBase, large = false }) {
  const [otp, setOtp] = useState("");
  const [problem, setProblem] = useState(""); // a refused request or a paste hint; shown in red, wins over the rest
  const [sent, setSent] = useState(false);
  const [busy, setBusy] = useState(false);
  const inputRef = useRef(null);
  const send = async () => {
    if (busy || otp.length < 4) return;
    setBusy(true); setProblem("");
    try {
      const res = await fetch(`${apiBase}/bank-otp`, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ otp }) });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.error || `Server returned ${res.status}`);
      setOtp(""); setSent(true);
    } catch (err) { setProblem(err.message); } finally { setBusy(false); }
  };
  const pasteFromClipboard = async () => {
    try {
      const text = await navigator.clipboard.readText();
      const digits = onlyDigits(text);
      if (digits) { setOtp(digits); setProblem(""); } else { setProblem("The clipboard has no digits; copy the OTP first."); }
    } catch {
      setProblem("Paste with Ctrl+V / Cmd+V in the box (this browser does not let the page read the clipboard).");
    }
    inputRef.current?.focus();
  };
  const otpState = upi?.otp_state;
  // the watcher's own words (sending -> sent / error) are the freshest result; the local note only bridges the gap
  const line = problem
    || (["error", "sending", "sent"].includes(otpState) ? upi?.detail || "" : "")
    || (sent ? "Sent: the app is typing it into the bank page." : "");
  const lineClass = problem || (otpState === "error") ? "is-error" : "";
  return (
    <div className={`bank-otp-box${large ? " is-large" : ""}`} data-testid="bank-otp">
      <div className="bank-otp-controls">
        <input
          ref={inputRef}
          aria-label="Bank OTP"
          type="text"
          inputMode="numeric"
          autoComplete="one-time-code"
          autoFocus={large}
          placeholder={large ? "Bank OTP" : "OTP"}
          maxLength={8}
          value={otp}
          disabled={busy}
          onChange={(e) => setOtp(onlyDigits(e.target.value))}
          onPaste={(e) => { e.preventDefault(); setOtp(onlyDigits(e.clipboardData.getData("text"))); }}
          onKeyDown={(e) => { if (e.key === "Enter" && otp.length >= 4) { e.preventDefault(); send(); } }}
        />
        <button type="button" className="bank-otp-paste" onClick={pasteFromClipboard} disabled={busy} title="Paste the OTP from the clipboard">
          Paste
        </button>
        <button type="button" className="btn-start-bot bank-otp-submit" disabled={busy || otp.length < 4} onClick={send}>
          {busy ? "Sending…" : "Submit OTP"}
        </button>
      </div>
      <p className={`bank-otp-line ${lineClass}`} aria-live="polite">
        {line || (otp.length > 0 && otp.length < 4 ? "Enter 4 to 8 digits." : "Type or paste the 4 to 8 digit OTP, then press Enter or Submit OTP.")}
      </p>
    </div>
  );
}

function UpiPayPanel({ upi, clock, brandName, netBanking = false }) {
  const left = upi.deadline ? Math.max(0, Math.round(upi.deadline - clock / 1000)) : null;
  const mmss = left === null ? "" : `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
  if (upi.state === "paid") {
    return (
      <div className="upi-pay-panel is-paid" role="status">
        <strong>Payment received · order placed on {brandName}</strong>
        <p>{upi.order_id ? <>Order ID <b>{upi.order_id}</b> · </> : null}Paid {upi.kind === "bank" ? "at the bank" : "by UPI"}; {brandName} confirmed the order. It is on the Orders page.</p>
      </div>
    );
  }
  if (upi.state === "failed" || upi.state === "expired") {
    return (
      <div className="upi-pay-panel is-failed" role="alert">
        <strong>Payment not completed · no order was placed</strong>
        <p>{upi.detail}</p>
      </div>
    );
  }
  if (upi.state !== "waiting") return null;
  if (upi.kind === "bank") {
    return (
      <div className="upi-pay-panel is-waiting is-bank" role="status" aria-live="polite">
        <div className="upi-pay-text">
          <strong>Finish the payment at your bank{upi.amount ? <> · {upi.amount}</> : null}</strong>
          {netBanking || upi.method === "netbanking"
            ? <p>Log in at your bank in the live view below (the app never types bank details). The bank's page is open
                in the {brandName} window.</p>
            : <p>The bank's page is open in the {brandName} window. Type the bank OTP in the green
                <b> Your bank asks for an OTP</b> box at the top of this window and the app enters it.</p>}
          <p className="upi-wait"><span className="upi-dot" /> Waiting for the payment… the order is confirmed here as soon as {brandName} shows it.</p>
          <p className="upi-timer">{mmss ? <>Watching for {mmss} more</> : null}</p>
        </div>
      </div>
    );
  }
  return (
    <div className="upi-pay-panel is-waiting" role="status" aria-live="polite">
      <div className="upi-qr-box">
        {upi.qr ? <img src={upi.qr} alt={`${brandName} UPI QR code`} /> : <div className="upi-qr-loading">Opening the store's QR…</div>}
      </div>
      <div className="upi-pay-text">
        <strong>Pay by UPI{upi.amount ? <> · {upi.amount}</> : null}</strong>
        <p>Scan this QR with any UPI app (Google Pay, PhonePe, Paytm, BHIM) and approve the payment there.
          It is {brandName}'s own QR, read live from the store page.</p>
        <p className="upi-wait"><span className="upi-dot" /> Waiting for the payment… the order is confirmed here as soon as {brandName} shows it.</p>
        <p className="upi-timer">{upi.expiry ? <>Store QR timer: {upi.expiry} · </> : null}{mmss ? <>Watching for {mmss} more</> : null}</p>
      </div>
    </div>
  );
}
