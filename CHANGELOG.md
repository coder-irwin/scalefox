# Changelog

## Unreleased
- Windows: Scalefox now comes back by itself after a shutdown or restart even when Windows Smart App Control
  blocks it for a moment at sign-in. Seen on a client laptop on 1 Jan 2027: at the first sign-in of the day Smart
  App Control blocked Scalefox's Python for about 40 seconds, the start-at-login task tried once and gave up, and
  localhost:5077 stayed down. The start-at-login task now tries again every 5 minutes while you are signed in (it
  does nothing while Scalefox is running). Existing installs get this with the Update button.
- The same retry also brings Scalefox back within 5 minutes after a crash, after the launcher was closed or stopped,
  and after an update or repair that died half way. While an update or repair is working it writes a hold, so the
  retry never starts Scalefox half way; the hold of an update or repair that died is ignored.
- A start-at-login task that went missing (clean-up tools) is registered again the next time Scalefox starts.
- "Send logs to developer" now names the file Windows blocked in every Code Integrity event (3033 events had no
  file name).

## v1.0.14
v1.0.13 was tagged but not published: a Windows release check found that Chrome can replace the sign-in window's
first tab while it opens the store page, so the app could lose track of the window. Fixed: the sign-in window and
"Check sign-in" follow the window's live tab. Everything listed under v1.0.12 is included.

## v1.0.13
v1.0.12 was tagged but not published: two release checks failed on the tests themselves (a test stand-in for the offer
comparison did not take its new input; a Windows test read the launcher's log a moment too early). The app is the same
as v1.0.12: this version contains everything listed under v1.0.12.

## v1.0.12
- Bank offers on every store (PRD: "Get the available bank offers"): the offer comparison reads each store's own offers
  live, including the brand stores (Samsung, vivo, OPPO; Xiaomi and Apple say their pages show none). Croma and
  Reliance Digital offers no longer need the store window to be open first, Croma shows all its offers (it showed 2 of
  8) with their minimum cart value, JioMart's offers come straight from JioMart (flat offers and card-EMI offers
  included), and a minimum order amount is never counted as the saving. Offers whose amount the store's own terms decide
  (first purchase only, card limits, no cap shown) are listed but not counted in the best price. The fixed list of
  Amazon offers that was saved in the app is removed: Amazon's offers are always read live.
- GST on Xiaomi (mi.com): "Use GSTIN for this order" is filled, with mi.com's billing address form when the account has
  none yet; mi.com's own answer is shown when it refuses a GSTIN. Amazon gives a GST invoice only on an Amazon Business
  account (checked again on an ordinary account: its checkout has no GST box).
- Cards can be marked Credit or Debit (Account Setup, the import sheet's card_type column, the order window), so
  Samsung and vivo, which take them in separate sections, get the right one straight away.
- Amazon: a checkout that opens directly on "Select a delivery address" is handled (it stopped with "no 'Change' for
  the delivery address").

## v1.0.11
v1.0.10 was tagged but not published: one release check (the Windows update from v1.0.9) looked for the old download
address, although the update itself worked. This version contains everything listed under v1.0.10 plus:
- Search: a "Deliver to PIN" box next to the search (filled in with the first saved address, remembered on this
  computer). During the search each store's own delivery check is asked for that PIN, and every result says so:
  green "Delivers to <PIN>" (with the store's date when it gives one), red "Doesn't deliver to <PIN>" or "Out of
  stock for <PIN>" in the store's own words (no Order button, never shown as the lowest price), or grey "not checked"
  with the reason. Checked live on 31 Dec with a PIN each store serves and PINs it does not (for example Flipkart lists
  an iPhone 16 Plus in stock but its page says "Not deliverable at your location"; vivo refuses some Delhi PINs).
  Amazon, Flipkart, JioMart, Reliance Digital, Croma, Samsung, vivo and OPPO are checked; Xiaomi (mi.com) and Apple
  show delivery only at checkout, so their results say "not checked".
- Release check: the Windows update test accepts the download way the v1.0.9 updater uses (the release file and its
  checksum list).

## v1.0.10
Fixes from the client's Windows laptop after the v1.0.9 update (30 Dec) and a live walk through every store
(31 Dec, test profiles, nothing ordered):
- JioMart, an out-of-stock item in the cart: v1.0.9 said "Could not remove ... (JioMart shows no remove control on
  it)". JioMart's red "1 item is out of stock" box has one control, its header button "Remove all" (the red X); the
  clean-up now presses it, waits while JioMart removes the items and checks they are gone.
- Account Setup, Croma "Something went wrong please try again after sometime" when signing in: the sign-in window
  is now a plain Chrome window (the app only watches it), not a window driven by the automation, which Croma's
  sign-in refused. The same plain window is used for every store's sign-in. Checked with a real Croma sign-in
  (number + OTP typed by hand) on a test profile.
- JioMart, a new delivery address: JioMart's new "Add address details" form (city and area pickers, house / street /
  landmark, Myself or Someone else, then a map review) is now filled and saved; before, the order stopped with
  "JioMart's address search box did not open". City names are matched to JioMart's list (for example "New Delhi" is
  "Delhi" there) and the delivery address is checked on JioMart's header before going on.
- Search: a phone that a store no longer sells is marked out of stock and offers no Buy. JioMart results are
  checked with JioMart's own stock answer (the iPhone 13 showed as available in the search but was "Currently
  unavailable" at checkout). An out-of-stock listing is never the lowest price; a model no store has in stock says
  "Out of stock on every store", and a red line says nothing can be ordered.
- Search: accessories (cases, covers, chargers, power banks, cables) are no longer shown as exact matches for a
  phone search ("iphone 13" showed a ₹229 case on JioMart and a charger on Amazon as the iPhone 13).
- Check sign-in: a slow store page no longer answers "Internal error." (and no longer leaves a hidden Chrome
  running); the check reads the page as far as it loaded, or says to press Check again.
- vivo: "vivo does not deliver this item to <PIN>" now adds that this is vivo's own pincode check and to choose an
  address with another PIN for vivo (checked by hand: vivo refuses some Delhi PINs for every phone).

## v1.0.9
v1.0.7 and v1.0.8 were tagged but not published (release checks failed on two tests of the new scripts running
on Windows, not on the app). v1.0.9 contains everything listed under v1.0.8 and v1.0.7.

## v1.0.8
v1.0.7 was tagged but not published (one release check failed on a test of the new Windows scripts); v1.0.8
contains everything listed under v1.0.7 plus:
- JioMart, an item that went out of stock in the cart: the order now stops within seconds with "Out of stock on
  JioMart for this delivery address", instead of "the cart page did not finish loading" after 90 s per profile.
  An out-of-stock product page ("Out of Stock" / "Notify Me") stops the same way, and an out-of-stock line left in
  the cart is removed before the next order.
- JioMart's new "Do you want this order at your current location?" question is answered: "Yes" only when it shows
  the chosen address, otherwise "No, at some other location".

## v1.0.7
Fixes from the client's Windows laptop (28-29 Dec) and the live store test (29 Dec), the Update button made able to
deliver every fix, and the release checks made to test the client's real Windows path:
- Store windows no longer pop up by themselves: the hourly order check (and the sign-in check) now reads the stores
  in a hidden window and never switches to, resizes or raises a Chrome window while you are not running anything.
  Before, an Amazon window could open maximised in front of you every hour. Orders you start still show the window.
- One download for Windows and Mac: unzip it, then double-click "Setup (Windows).bat" (or "Install (Mac).command")
  to install or repair, and "Update (Windows).bat" (or "Update (Mac).command") in a newer unzipped download to
  update without internet. The update finds the installed Scalefox by itself (any older version), waits while an
  order is running, backs up the data, tests the new version and switches; any problem puts the old version back.
  Each step is shown as [n/7] in plain English; running from inside the ZIP or a temporary folder is refused with
  the fix. README-WINDOWS.txt / README-MAC.txt explain install, daily use, update and troubleshooting.
- Update button, user names with a space (for example C:\Users\First Last): the update's safety check (self-test)
  failed with "None != '127.0.0.1:15777'" and refused the update v1.0.3 -> v1.0.6 (nothing was changed). It was the
  test's own command line, not the app. Fixed; the release checks now run the self-test from a folder with a space.
- Update button: the new version's own updater now installs it, so later fixes to the updater, the launcher and the
  start-at-login task arrive through the Update button too (the installed updater takes over if the new one cannot
  start). Every update ends with a clear result, also after an unexpected error (antivirus locking a file, disk
  full); if the switch had already happened it is rolled back. An update stopped half way (crash, power cut) is
  finished or undone by itself at the next start or the next Update press; data is restored from the update's backup
  when needed. Slow computers: after the switch the updater waits up to 4 minutes while the new version is still
  starting, instead of rolling back after 90 s. Downloads are checked against the release's published checksums
  (SHA256SUMS); a damaged or changed download is refused with nothing changed.
- When an update's safety check fails, the dashboard says plainly that the update was not installed, the running
  version is unchanged, and how to repair (Scalefox-Setup.bat) and send logs; the technical detail stays folded and in
  update.log. A slow update is no longer reported as "did not start".
- Windows setup: `Scalefox-Setup.bat v1.0.6` (or `SCALEFOX_VERSION=v1.0.6`) installs that published version instead of
  the newest. The download is checked against the release's SHA256SUMS before anything is installed. Each release now
  also has `Scalefox-vX.Y.Z.zip`, `.tar.gz` and `SHA256SUMS`.
- Order tracking and other store windows (client's laptop): when Chrome reopened its earlier tabs, the tab the app was
  using could be closed and every step failed ("no such window: target window already closed"; window size
  "'NoneType' object has no attribute 'get'"). The app now continues in an open tab.
- Send logs to developer: the zip now has environment.json (Windows edition and build, Smart App Control, recent
  CodeIntegrity blocks, Defender, the Scalefox start-at-login task and its last result, install folders and whether
  launcher.py / update.py match the release, free disk, Chrome, port; macOS / Linux: OS and start-at-login state) and
  the installer logs. It also hides the computer name, the account's full name, address labels and "Deliver to" page
  text; order numbers keep only the store prefix and last 4 digits; card last-4 digits are removed. Every app.log line
  now starts with a date and time.
- A damaged or half-written saved search file (seen with Samsung on the client's laptop) no longer breaks the store's
  status / results pages: it is ignored (a .bad copy is kept); the Samsung search saves its file in one step.
- Export my data / import: saved cards were left out of the data file, and re-importing a saved card added a
  duplicate, because the cards file is now encrypted. Both read it through the card vault now.
- Amazon: waits for "Loading your ... information" / "Setting your payment method..." before reading the payment
  options, the address list and the final button, and confirms "Use this payment method" once the section settles.
- Croma: the "Applied Offers" pop-up that can appear ~35 s after the payment page opens is closed whenever it shows
  (it hid the payment options: "Juspay did not load").
- Samsung: the add-to-cart button now called "Continue" is accepted.
- JioMart: a cart that holds only an out-of-stock item counts as loaded; JioMart's "Remove N unavailable item(s)" box
  after Proceed to pay is pressed once (its own Remove, owner OK) and the order goes on, else the app stops with
  JioMart's words.
- Release checks (GitHub): before publishing, each release is installed on Windows with the real Scalefox-Setup.bat
  and INSTALL_WINDOWS.bat as a user named "First Last", and updated from every earlier published version with that
  version's own updater, start-at-login task on. Releases are made only from main and need their changelog section;
  the duplicate test run on release commits is gone; an intermittently failing test is fixed.
- Price alerts:
  - Each price drop is e-mailed once, with the product name, the previous price, the current price and how much you
    save (₹ and %).
  - A failed e-mail is tried again on the next checks, up to 3 tries in all. An alert is never e-mailed twice, also
    after a restart.
  - The Price Alerts page says when e-mail alerts are not set up. The price-drop banner now shows the % saved too.
  - A watch with only a target price now alerts only at or below that target. Before, it alerted on every drop.
  - A price shown next to its MRP (for example "₹18,999₹24,999") is now read as ₹18,999.
  - Background checks no longer wait a full 30 minutes after the app starts. Watches that are due are checked about
    2 minutes after start, then each watch every interval. One failing watch no longer stops the others.
- E-mail (price alerts, order e-mails and the test e-mail):
  - Port 465 (SSL) now works. Port 587 checks the server's certificate.
  - The password is never sent unencrypted to another computer and never written to the log.
- Order window: on stores that pay UPI by QR, the note now says that a UPI ID is typed only if the store asks for one.
  Tests now show that the chosen profiles, delivery address, card and UPI ID reach the payment step on all 5
  marketplaces, and that orders still wait for Approve unless "Approve each order myself" was unticked for that run.
- Account Setup -> Import / move data (admin): import store profiles (email / phone, optional store password, UPI ID,
  GSTIN), cards (with CVV), delivery addresses and payment defaults from an Excel or CSV file (template to download),
  with a per-row check table before anything is saved; re-importing updates instead of duplicating. "Export my data"
  writes one passphrase-protected `.scalefox` file (profiles, saved passwords, cards, addresses, people, order history,
  payment defaults) that "Import a data file" opens on another computer. Store sign-ins do not move; the person signs
  in again there. See the user guide, 5.9 and 5.10.
- Saved cards are now encrypted on disk (number, expiry, name on card and CVV), and a store profile's sign-in password
  can be saved, also encrypted, from Account Setup (Store password: Save / Change / Remove). Windows: DPAPI, readable
  only by the same Windows user on the same computer; macOS: a key in the login Keychain; Linux: a key file outside the
  data folder. An existing cards file (and its backups) is encrypted the first time the new version reads it. The
  dashboard still shows only the last 4 digits, "CVV saved" and "Password saved"; passwords are never returned,
  logged or put in the Send-logs bundle. A data folder copied to another computer or Windows user cannot decrypt
  them: the app says "re-enter the card / password" instead of failing.

## v1.0.6
First published release with the client's Windows fixes (v1.0.4 and v1.0.5 were tagged but not published: v1.0.4's
release run found a test problem, v1.0.5 was replaced by this release). Everything listed under v1.0.5 and v1.0.4,
plus a one-click setup on a fresh Windows laptop:
- New `Scalefox-Setup.bat`, attached to every release: download one file
  (https://github.com/coder-irwin/scalefox/releases/latest/download/Scalefox-Setup.bat), double-click it. It downloads
  the newest published Scalefox and installs it (or repairs / updates an existing install, keeping all data).
- Google Chrome is installed automatically when it is missing: Google's own per-user installer (no admin rights),
  run only after Windows confirms it is validly signed by Google LLC (WinVerifyTrust + the signer's name). If that
  does not work, the installer says so with the download link, as before (`--no-chrome-install` turns this off).
- Port: when port 5077 is used by another program (or reserved by Windows) and no port was chosen by hand, the
  installer takes the next free port, saves it as Scalefox's port and points the desktop link to it.
- Release process: Windows first - a release is published when the Windows and Linux checks pass; the macOS checks
  still run on every release and show their result, but no longer hold up a release.

## v1.0.5
First published release with the fixes from the client's Windows test (v1.0.4 was tagged, but a test of its release
run failed - a test-isolation problem, not an app bug - so it was never published). Everything listed under v1.0.4,
plus:
- Windows with Smart App Control on: installing no longer shows the "Python Launcher is sorry to say ... Unable to
  create process using ...pythonw.exe" box and the Windows Security "Part of this app has been blocked" message. With
  Smart App Control on, Scalefox uses python.exe directly; otherwise it checks the base pythonw.exe first, which just
  fails quietly when it is blocked.
- User guide and README: Windows install from the ZIP with INSTALL_WINDOWS.bat, Smart App Control, store-side Cash on
  Delivery refusals and sign-in help.

## v1.0.4
Fixes from the first client test on a real Windows 11 laptop (28 Dec):
- JioMart takes the chosen delivery address: it is applied before the product page (JioMart judges stock for the
  address in its header; it stayed on its default 'MUMBAI, 400001' and said 'Currently unavailable'), also when the
  header reads 'Location' (no address chosen yet on the account). 'Use current location' is no longer taken as "this
  address is already chosen".
- Light mode: how many store windows may be open at once now follows the computer's memory (4 under 12 GB, 6 under
  20 GB, 8 under 28 GB, else 10; a number set in Settings still wins). With only 4, the Reliance Digital search could
  not open its window and a sign-in window could be closed.
- Account Setup sign-in windows (found with Croma): the app keeps watching the window when a store page is slow to
  load; it used to stop watching silently, so a sign-in could go unnoticed and light mode could close the window as
  idle. Pressing Sign in again no longer lets the earlier watch stop the new one. When the watch ends without a
  sign-in (window closed, or 15 minutes up) the app now says so. When Croma answers "Something went wrong please try
  again after sometime" (its own sign-in error), the app adds what to do: wait a minute and try again in the same
  window.
- Flipkart Net Banking on the new payment page: only 8 banks are listed at first; the others (for example Punjab
  National Bank) appear after "Show all banks". The app stopped with "Flipkart's Net Banking list has no 'Punjab
  National Bank'"; it now opens that list. The first bank on that page is already ticked, so the app also checks that
  the chosen bank is the ticked one before Pay, and stops (nothing paid) when it is not.
- Flipkart orders of 2+ units: when the cart button had not put the item in the cart, the app first moved the other
  items of the cart to "Save for later" and then said "0 other item(s) left, 0 of this product". It now leaves the
  cart alone and says that Flipkart's cart did not take the item (the bulk run tries it once more, as before). It also
  waits for Flipkart's cart page to draw its rows (it can stay blank for several seconds) and names the moved items by
  their title instead of the picture label "Zoom".
- Flipkart order summary without a Continue button: the app now says what Flipkart says there (for example "not
  deliverable to <PIN>" or "out of stock") and which PIN the summary delivers to. When the summary has switched to
  another saved address than the chosen one, the app chooses the chosen address again once before it stops.

## v1.0.3
First published release with the Windows Smart App Control fixes (v1.0.2 was tagged, but its release run found the
repair problem below, so it was never published). Everything listed under v1.0.2, plus:
- Running the installer again (repair) after an in-app update keeps the version that is running. It used to go back
  to the version the installer had installed first (for example v1.0.1 after an update to v1.0.2).
- Flipkart Cash on Delivery on Flipkart's new payment page: the chosen method now opens in a separate panel on the
  right, and with the COD handling fee that panel has only the fee text and Flipkart's own COD "Place Order" button.
  The app stopped with "Flipkart did not select Cash on Delivery after it was clicked"; it now recognises that button
  (a Place Order of another method, such as a gift card, is still never pressed for COD).

## v1.0.2
Windows 11 laptops with **Smart App Control** turned on (the default on many new laptops) can now install and update
Scalefox. Found on a real Windows 11 laptop:
- Install and update no longer fail with "An Application Control policy has blocked this file (os error 4551)":
  when Windows blocks the Python environment made by `uv`, the installer and the updater build it with Python's own
  `venv` instead. Smart App Control stays on; no security setting needs changing.
- Start at login works when Windows blocks `pythonw.exe`: the launcher then runs with `python.exe` and hides its own
  console window.
- A test install in another folder no longer removes the real install's start-at-login task.
- New one-click `INSTALL_WINDOWS.bat` (installs the code of its own folder, from a git clone or the GitHub ZIP) and
  `WINDOWS_SETUP.md` (requirements, Smart App Control, troubleshooting, logs).
- `install_windows.bat`: `SCALEFOX_NO_PAUSE=1` skips the final "Press any key" for scripts.

Already installed on a laptop with Smart App Control (v1.0.0 / v1.0.1)? (applies to v1.0.3, the first published release with this fix) The installed updater there is the old one,
so run the installer once more (double-click `INSTALL_WINDOWS.bat` from the newest code); it keeps all data. After
that, the dashboard's Update button works.

## v1.0.1
First published release (v1.0.0 was tagged but its release checks did not pass, so it was never published).
Everything listed under v1.0.0, plus:
- Windows: updates, restarts and rollbacks now work through the "Scalefox" start-at-login task (the task now knows the
  install and data folders); an old app left running is stopped safely (only this install's own app, never another
  program, never the Chrome windows it opened); the port is checked before starting; no crash on consoles without
  UTF-8 (non-English folder names work).
- Linux (tested on Ubuntu 24.04): one-script install (`installer/install_linux.sh`), start at login with a systemd user
  service (or a desktop autostart entry), updates and rollback.
- Mac: if start-at-login cannot be restarted during an update, the app is started directly instead of staying off;
  backups keep file permissions.
- Amazon: choosing a saved address from your Address Book works on Amazon's new Secure checkout page.
- Test only runs on Amazon and Flipkart remove the one item they put in the cart (your other cart items are never
  touched); the order window says exactly what happens to other cart items for each store.
- "Check all sign-ins now" checks every profile (also right after a fresh setup); the sign-in check no longer shows a
  timeout while the store is still loading.
- Croma product details are read again; Reliance search uses any of your Reliance profiles when the plain search is
  refused.
- Laptop screens (1366x768 and smaller): Orders, Store Health, Price Alerts, Settings and Sellers open at the top of
  the page; Cancel and Invoice stay visible in the Orders table; the sidebar highlights the page you are on; no
  outside image service; honest "no search yet" and "no published release found yet" messages.

## v1.0.0
- First public release.
- One-script install on Windows and macOS (own Python 3.12, nothing changed on the system), starts at login and
  restarts itself if it stops.
- Guided first-run setup: store accounts, sign-in in the store's own page, delivery addresses, cards, GST, payment
  defaults.
- Pick any store profile, delivery address and card for each order, single or bulk ("Address and card per profile").
  An address the store account does not have yet is added with the store's own form at checkout.
- Cards are saved with their CVV on this laptop only and filled in at the store's payment step automatically; you only
  type the bank's OTP. The store's "save card" offer is always declined. CVVs and card numbers never appear in logs or
  in Send-logs files.
- Every order waits for your Approve at the store's final step by default (untick "Approve each order myself" per run).
- Store safety checks: the final page must show the chosen address, quantity and price before anything is pressed;
  Pay is never pressed twice; an order whose result is unclear is never placed again; Cash on Delivery is checked as
  really selected; unpaid orders left on vivo, OPPO and Mi are shown as "Unpaid on store" and never repeated.
- One-click updates from published releases only: data backed up first, new version tested before it is used,
  automatic switch back on any problem.
- Light mode for normal laptops; store checks off by default.
- Send logs: a zip with recent activity, personal details masked (no payment-step screenshots), saved for you to send.
