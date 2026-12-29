# Scalefox user guide

## 1. What Scalefox does

- Scalefox runs on your own laptop. You open it in your web browser at http://127.0.0.1:5077.
- It compares prices and offers for a product across Amazon, Flipkart, JioMart, Croma, Reliance Digital and the
  brand stores (Apple, Samsung, vivo, OPPO, Mi).
- It places single and bulk orders in your own store accounts. You always pay yourself: you scan the UPI QR, approve
  in your UPI app, or log in at your bank's page. Every order waits for your Approve at the store's final step,
  Cash on Delivery too, unless you untick **Approve each order myself** for that run. See section 6.
- It keeps your orders, tracking, invoices and price alerts in one place.
- Your accounts, addresses, cards and orders are saved only on your laptop. Only this laptop can open the app.

## 2. What you need

- A laptop with Windows 10, Windows 11, macOS or a desktop Linux (for example Ubuntu 22.04 or newer, x86_64 or
  arm64), and about 16 GB of memory.
- Google Chrome (https://www.google.com/chrome/). Scalefox uses Chrome to place orders. On Linux, Chromium works
  too.
- An internet connection.
- Your phone, for store OTPs and UPI payments.
- You do not need admin rights. Everything goes into your own user folder.

Windows note: tested on a real Windows 11 laptop (28 Dec 2026), also with Windows **Smart App Control** turned on.

## 3. Install

Usually the owner installs Scalefox for you once. If you install it yourself, follow these steps.

### Mac

1. Install Google Chrome if it is not already there.
2. Download the Scalefox installer folder you were given and open it.
3. Double-click `install_mac.command`.
4. The first time, macOS may block it. Right-click the file, choose **Open**, then **Open** again.
5. A Terminal window opens and prints each step. This can take several minutes the first time (it downloads
   Python and the app).
6. If macOS asks whether Terminal may access the Desktop, click **Allow**. This is for the desktop shortcut.
7. When the window says **Scalefox ... is installed and running**, your browser opens the dashboard.
8. Press any key to close the Terminal window.

### Windows

1. In Chrome (or Edge) open https://github.com/coder-irwin/scalefox/releases/latest/download/Scalefox-Setup.bat .
   It downloads one file, `Scalefox-Setup.bat`. If the browser asks whether to keep it, choose **Keep**.
2. Open **Downloads** and double-click **`Scalefox-Setup.bat`**.
3. If Windows shows "Windows protected your PC", click **More info**, then **Run anyway**.
4. A black window opens and prints each step. It downloads the newest Scalefox, installs Google Chrome if it is not
   there yet, and sets everything up. The first time this takes 1 to 10 minutes. It is not stuck; do not close it.
5. When the window says **Scalefox ... is installed and running**, your browser opens the dashboard.
6. Press any key to close the black window.

If another program already uses Scalefox's address (port 5077), the setup takes the next free one by itself and the
desktop shortcut opens it.

You do not need Python, admin rights or any command. Windows **Smart App Control** can stay on: Scalefox works around
it by itself (the log then says "falling back", which is fine). More detail and a troubleshooting table:
`WINDOWS_SETUP.md` in the same folder.

### Linux

1. Install Google Chrome (the .deb or .rpm from https://www.google.com/chrome/) or Chromium from your
   distribution, if neither is there yet.
2. Download the Scalefox installer folder you were given and unpack it.
3. Open a terminal in that folder and type `sh install_linux.sh`. Do not use `sudo`: everything goes into your home
   folder.
4. The terminal prints each step. This can take several minutes the first time (it downloads Python and the app).
5. When it says **Scalefox ... is installed and running**, your browser opens the dashboard.

Where things go on Linux: the app in `~/Scalefox`, your data in `~/ScalefoxData` (the same folders as on a Mac).
Scalefox starts at every login as a systemd user service called `scalefox.service`. On a system without systemd
user services it uses a login autostart entry instead (`~/.config/autostart/scalefox.desktop`).

### After install

- The desktop has a **Scalefox** shortcut. On Linux it is in the app menu (search for **Scalefox**).
- Scalefox starts by itself every time you log in to the laptop. You do not need to start it.
- If Chrome is missing, the installer says so and shows the download link. Install Chrome and run the installer
  again.

## 4. Open the dashboard

1. Double-click the **Scalefox** shortcut on the desktop.
2. Or type http://127.0.0.1:5077 in your browser's address bar.

Keep a bookmark of that address. It works only on this laptop.

## 5. First-time setup

### 5.1 The guided setup

The first time you open the dashboard, a guided setup called **Set up Scalefox** opens by itself. It has 8 steps.
The top shows which step you are on (for example "Step 2 of 8").

You can press **Skip this step** on any step except Welcome and Done. You can also press **Skip setup for now**
at the top. After **Skip setup for now** it does not open by itself again; start it from Account Setup (5.2).
If you close the dashboard in the middle of the setup, it opens again at the same step next time.

1. **Welcome.** Read what the setup does. Press **Start setup**.
2. **Stores.** Tick every store you order from. They are split into Marketplaces and Brand stores. Press **Next**.
3. **Profiles.** For each store, add every account you will order from:
   - **Short name**: a name you will recognise, for example "Amazon - My shop".
   - **Sign-in**: the mobile number or email you sign in to that store with. JioMart, Croma and Reliance Digital
     sign in with a mobile number only.
   - Press **Add (store) profile**. Each account is saved as a numbered profile (up to 40 per store).
   - A mobile number must have 10 digits and start with 6, 7, 8 or 9. Type it without +91 or 0 in front, for
     example 98xxxxxx10. An email must look like name@example.com. A red message tells you what to fix.
   - No account on a store yet? Add it anyway. The sign-in step opens the store's page, where you can create one.
4. **Sign in.** Sign in to each account once (see 5.3). Press **Sign in** for one account at a time. The step shows
   how many accounts are signed in (for example "2 of 3 signed in").
5. **Addresses.** Add the addresses your orders go to (see 5.4). You choose one of them in the order window for
   every order.
6. **Cards.** Optional. UPI and cash on delivery work without a card (see 5.5).
7. **GST.** Optional. Only if your business needs GST invoices (see 5.6).
8. **Done.** A list shows what is ready. Anything not ready has a **Do it now** button. Press **Go to the
   dashboard**, or **Open Account Setup**.

### 5.2 Account Setup, for later changes

After the guided setup, use **Account Setup** in the menu on the left to change anything. It has these steps:
**Store accounts**, **People**, **Delivery addresses**, **Cards**, **Payment defaults**, **Import / move data**
(admin only, see 5.9 and 5.10) and **Review**.

- To run the guided setup again, press **Run the guided setup again** at the top of Account Setup. This does not
  delete anything you saved.
- To add an account: open **Store accounts**, pick the store tab (for example Amazon), fill in **Nickname** and
  **Login** under **Add a (store) account**, and press **Save as Profile N**. Then press **Sign in now**.
- To change saved accounts: edit the rows and press **Save changes to (store) accounts**.

### 5.3 Sign in to each store

You type your own passwords and OTPs. Scalefox passes what you type to the store's page and does not save or
log it.

1. Press **Sign in** next to the profile.
2. The store's sign-in page opens in a Chrome window on the laptop. It is also shown in the dashboard as a live
   picture. This takes a few seconds.
3. Type in the Chrome window. Or click the store's login box inside the picture.
4. Type the mobile number or email in the box under the picture and press **Send**.
5. For the OTP or password, tick **Type secret** first. Then type it and press **Send**.
6. Wait for **Signed in ✓**. The store window closes by itself and the profile turns green.

If you wait more than 15 minutes, the sign-in window closes. Press **Open it again**.

### 5.4 Addresses

1. Press **+ Add address**.
2. Fill in the address and press **Save address**. Do this for each address you use.

### 5.5 Cards

1. Fill in **Name on card**, **Card number**, **Expiry** (MM/YY) and **CVV** (3 digits on the back of the card;
   4 digits on the front of an Amex card). **Short name** is optional.
2. Press **Save card**. Only the last 4 digits and **CVV saved ✓** are shown afterwards. The CVV is saved on this
   laptop only and filled in automatically at payment.
3. A card saved earlier without a CVV shows **No CVV saved**. Press **Add CVV** on that card, type the CVV and press
   **Save CVV**. **Change CVV** replaces a saved one.

A card number that is not valid, a card whose expiry month has passed, or a CVV with the wrong number of digits
shows a red message.

### 5.6 GST

In the guided setup (GST step):

1. Fill in **GSTIN** and **Business name**. The GSTIN is checked as you type (15 characters, with a check
   character at the end).
2. Tick the accounts that should get GST invoices.
3. For Amazon, also tick **The ticked Amazon accounts are Amazon Business accounts** if that is true.
4. Press **Save GST details**.

In Account Setup, the GSTIN and Business name are boxes on each profile row under **Store accounts**. Amazon rows
also have **Amazon Business account (GST invoices)**.

Amazon gives a GST invoice only on an Amazon Business account.

### 5.7 Payment defaults

This is in Account Setup only (not in the guided setup).

1. Open **Payment defaults**.
2. Pick your **Net-banking bank** if you use net banking.
3. Fill in a **UPI ID**, or leave it empty to pay by scanning a QR code.
4. Press **Save payment defaults**. These are filled in every order window. You can change them per order.

### 5.8 Check

The **Review** step in Account Setup shows green for each part that is ready. Anything not ready has a **Fix**
button. Press **Start ordering** when you are done.

### 5.9 Import from a spreadsheet

Use this to add many store profiles, cards, delivery addresses and payment defaults at once.

1. Open **Account Setup** -> **Import / move data**.
2. Press **Download template (Excel)** (or **(CSV)**). Fill it in. Examples are on the **Examples** sheet (in the CSV:
   the rows whose type starts with `#`); the import skips them.
3. Press **Choose file to import...** and pick your `.csv` or `.xlsx` file.
4. A table shows every row: **New**, **Update** (with what changes), **No change** or **Error** (with the reason).
   Nothing is saved yet.
5. Press **Confirm import**. Rows with errors are left out; the result is shown per row. Fix those rows in your file
   and import it again (rows already imported show **No change**).

Rules:

- Importing the same profile (same platform and profile number), card (same last 4 digits) or address (same PIN code,
  house line and receiver name) again **updates** it. It is never added twice.
- An empty cell keeps what is already saved. The import never deletes anything.
- Never put OTPs or PINs in the file. Columns named `otp`, `pin`, `upi_pin`, `mpin` and similar are skipped unread.
- Passwords, CVVs and card numbers are never shown back: the table says "password given (hidden)", "**** 1111" and
  "CVV given (hidden)". The uploaded file is read in memory and not kept.
- Store sign-ins are not part of the import. After it, sign in to each new profile (5.3).
- In Excel, keep `card_number`, `cvv`, `expiry`, `phone`, `mobile` and `pincode` formatted as **Text** (the template
  already is). Excel keeps only 15 digits of a number and drops leading zeros; the import says so when it sees this.

The file (schema version 1). An `.xlsx` file has one sheet per kind, named **Profiles**, **Cards**, **Addresses** and
**Payment defaults** (sheets named Read me / Examples are ignored). A `.csv` file has all columns in one table plus a
`type` column (`profile`, `card`, `address` or `payment`); a row only uses the columns of its type. Column names are
not case sensitive. Required columns are marked *.

| Kind | Column | What to put |
| --- | --- | --- |
| profile | `platform` * | Amazon, Flipkart, JioMart, Croma, Reliance Digital, Samsung, vivo, OPPO, Mi (or Xiaomi), Apple |
| profile | `profile` * | Profile number 1-40 |
| profile | `label` | Nickname of the profile |
| profile | `email` | Email address |
| profile | `phone` | 10-digit mobile number (+91 allowed) |
| profile | `password` | Store password (optional; saved encrypted where this app version supports it, else skipped with a note) |
| profile | `upi_id` | The profile's UPI ID, `name@bank` |
| profile | `gstin`, `business_name` | GSTIN (checked) and the registered business name |
| profile | `amazon_business` | `yes` / `no` (Amazon only) |
| card | `card_number` * | 12-19 digits (checked), or leave empty and fill `card_last4` for a card saved on the store only |
| card | `expiry` * | MM/YY, not passed |
| card | `card_name` * | Name as printed on the card |
| card | `cvv` | 3 digits (4 on Amex); optional, saved encrypted where this app version supports it |
| card | `card_label`, `bank`, `card_last4` | Short name, bank, last 4 digits |
| card | `main_card`, `fund` | Optional labels for the client-format order sheet (MAIN CARDS and Fund columns), e.g. `1111`, `ACME FUND` |
| address | `name` *, `mobile` *, `house` *, `area` *, `city` *, `state` *, `pincode` * | As on the Delivery addresses form; `pincode` has 6 digits, not starting with 0; `state` is the full state name |
| address | `address_label`, `landmark`, `floor`, `address_type` | Optional; `address_type` is Home or Work |
| payment | `upi_id`, `netbanking_bank` | The defaults filled in every order window |

Which login a profile gets: the **phone** when one is given, else the **email**. An email next to a phone is saved as
the profile's **contact email**. JioMart, Croma and Reliance Digital sign in with a mobile number only, so an email on
those rows is always the contact email. Cards are shared by all profiles (as on the Cards step). A profile's UPI ID is
saved with the profile; the order window still fills in the UPI ID from **Payment defaults**.

### 5.10 Move to another computer

Store sign-ins can **not** move to another computer: they are tied to the Chrome profiles on the computer where you
signed in. Everything else moves in one file:

1. On the old computer: **Account Setup** -> **Import / move data** -> **Move to another computer**. Type a
   passphrase (at least 8 characters, twice) and press **Export my data**. A `.scalefox` file is downloaded. It holds
   the store profiles (with contact emails, UPI IDs and saved store passwords), cards (with CVV), delivery addresses,
   people, order history and payment defaults, all locked with the passphrase.
2. Copy the file to the new computer (USB stick or your own cloud drive).
3. On the new computer: **Import / move data** -> choose the file under **Data file (.scalefox)**, type the passphrase
   and press **Import a data file**. The same check table as in 5.9 appears; press **Confirm import**.
4. Sign in to each store profile on the new computer (5.3). You type the OTPs yourself.
5. Delete the `.scalefox` file from the USB stick / downloads once the import is done.

A wrong passphrase says so. A file that was changed or damaged after the export is refused as a whole. Importing the
same file twice adds nothing twice (orders already there are skipped). Without the passphrase the file cannot be
opened, also not by Scalefox: keep it somewhere safe.

How the file is protected: the passphrase goes through PBKDF2-HMAC-SHA256 (600,000 rounds, random salt); the content
is compressed and encrypted with HMAC-SHA256 in counter mode, and the whole file (settings and content) is sealed with
HMAC-SHA256 (encrypt-then-MAC), checked before anything is decrypted. Only Python's standard library is used.

## 6. Place an order and pay

1. Find the product (search box, or a store page in the menu).
2. Press **Order with bot** on the product, or **Order** in a price comparison. The order window opens.
3. Choose the profile(s), the address, the quantity and the payment method.
4. For a card: under **Pay with card**, choose the saved card. Scalefox fills in the card's number, expiry, name
   and saved CVV on the store's payment page. You only type the bank's OTP on the bank's page.
5. **Approve each order myself** next to **Buy** is ticked when the order window opens. Leave it ticked to check
   every order yourself (recommended). Press **Buy**. Scalefox goes through the store's checkout in Chrome.
6. With the box ticked, every order stops at the store's final step and waits for you: single orders and bulk
   orders, every store, Cash on Delivery too. Check the total in the live view. Then press the approve button
   (**Approve & show UPI QR**, **Approve & open the payment page** or **Approve and place order**), or **Stop, do
   not order**. Nothing is ordered or paid until you press it.
7. If you untick the box before you press **Buy**, pressing **Buy** approves each order of that run:
   - **Cash on Delivery:** the order is placed directly.
   - **UPI, card or net banking:** Scalefox goes straight to the payment step. Nothing is paid until you pay.
   - The untick is for this order window only. The next order window opens with the box ticked again.
   - Even then, Scalefox waits for you if it cannot read the total, or if the total is far above the price you
     searched.
   - Either way, Scalefox stops the order, without ordering, if the store's page shows a different quantity or a
     different delivery address than you chose.
8. Pay:
   - **UPI QR:** a QR code appears in the order window. Scan it with your UPI app and pay.
   - **UPI ID:** approve the payment in your UPI app.
   - **Card:** when the bank sends an OTP, type it in the OTP box at the top of the order window and press
     **Submit OTP**.
   - **Net banking:** your bank's page opens in the live view. Click and type in it to log in and pay, as on the
     bank's own site.
9. The order window shows the order as placed once the payment succeeds. It is listed under **Orders**.

To try a store without ordering, tick **Test only (nothing ordered)**. Each order stops at the store's final step.

Only one order runs per store at a time on this laptop. Start the next one when the first is finished.

## 7. Updates

When a new version is ready, the bottom of the menu on the left shows **Update available** with the new version
number and an **Update** button. When there is no update, it shows the version and "up to date".

1. Finish or stop any running order first. While an order is running, waiting for an OTP or waiting for a
   payment, the **Update** button is greyed out and the panel says "Waits until no checkout runs".
2. Press **Update**.
3. The panel shows **Updating...** and the progress. Scalefox restarts by itself, usually in 1 to 3 minutes. The
   page reconnects by itself.
4. A short message shows the result, for example "Updated to v1.2.3" or "Update to v1.2.3 failed - your data was
   kept". Press **Details** to see more. Press **OK** to close the message.

What an update does:

- It keeps all your data: accounts, store sign-ins, addresses, cards, orders and settings.
- It backs up your data first.
- It tests the new version before switching to it.
- If anything goes wrong, it goes back to the old version by itself and puts your data back.

## 8. Light mode and store checks

At the bottom of the menu on the left:

- **Light mode on / off.** Light mode keeps Scalefox lighter on a laptop. It is on by default.
  - Only a few store Chrome windows are open at the same time: 4 on a laptop with less than 12 GB of memory, 6 below
    20 GB, 8 below 28 GB, otherwise 10 (from v1.0.4; before it was always 4). If a run needs another window,
    Scalefox closes a store window that is not in use. If all are busy, the run waits until one finishes. Nothing is
    ordered while it waits.
  - The live picture of a store window updates every 2 seconds. It goes fast again while you type in that window
    (sign-in, OTP, bank or UPI).
  - A store window nobody used for 10 minutes is closed, but only when no store is busy.
  - Closing a store window never signs you out. The store sign-in is kept.
- **Check stores every 6 hours.** When ticked, Scalefox runs a test search on every store in the background, to
  spot a store that changed or blocks searches. It is off by default. When you tick it, the first check runs after
  6 hours.
- **Approve each order myself (default).** When ticked (the default), every order window opens with **Approve each
  order myself** ticked, so every order waits for your Approve (section 6). Untick it here only if you want Buy to
  place Cash on Delivery orders directly and go straight to payment for every order window.

## 9. Laptop sleep

- Scalefox works whenever the laptop is awake.
- While the laptop is plugged in, Scalefox keeps it from going to sleep. The screen can still turn off.
- On battery, the laptop can sleep as usual. Nothing runs while it sleeps.
- An order that was running when the laptop went to sleep may stop. Check **Orders** and start it again.
- Closing the lid usually puts the laptop to sleep, even when plugged in.
- Linux: Scalefox asks the system not to sleep while plugged in (`systemd-inhibit`). If your system does not allow
  that, set the power settings to "never sleep when plugged in" yourself.

## 10. Send logs

If something goes wrong, send the owner a log file.

1. Press **Send logs to developer** at the bottom of the menu on the left.
2. Choose **Days to include** (today only, or the last 3, 7, 14 or 30 days). The default is the last 7 days.
3. **Include screenshots of failed pages** is ticked. Screenshots cannot be cleaned: they may show a store page as it
   was, for example a delivery address. Untick it if you do not want to send them.
4. The box **What is included** lists the files.
5. Press **Save logs**. Scalefox saves a zip file in your **Downloads** folder (or on the Desktop if there is no
   Downloads folder). The window shows where it was saved.
6. Send that file to the owner yourself, by email or chat.

If the owner has set up an upload, the button says **Send logs** and the file goes to the owner directly.

You can also press **Download zip instead** to download the file through the browser.

What is in the file: the app version, the laptop's system, Python and Chrome version, the settings without
secrets, the activity log, the checkout run records, the update, launcher, app and installer logs, and the
screenshots if ticked.

What is never in it, or is hidden:

- Removed: passwords, OTPs, full card numbers (the last 4 digits stay), CVVs, UPI and ATM PINs, tokens and cookies.
- Masked: phone numbers (for example 98\*\*\*\*\*\*10), emails (for example na\*\*\*@example.com), street lines
  (the PIN code stays), receiver names (initials only), and your home folder (shown as ~).

## 11. Uninstall

Ask the owner, or do this:

- **Mac:** open Terminal in the installer folder and type `bash install_mac.command --uninstall`.
- **Windows:** open Command Prompt in the installer folder and type `install_windows.bat --uninstall`.
- **Linux:** open a terminal in the installer folder and type `sh install_linux.sh --uninstall`.

This removes the app, the start at login and the desktop shortcut. **Your data folder is kept**:

- Mac and Linux: `ScalefoxData` in your home folder.
- Windows: `%LOCALAPPDATA%\ScalefoxData`.

If you install Scalefox again later, your data is still there.

To delete your data too, add `--delete-data` to the same command. You must type `DELETE` to confirm. This
cannot be undone. It deletes your accounts, cards, store sign-ins and order history.

## 12. Troubleshooting

### The dashboard does not open

1. Wait 2 minutes after logging in. Scalefox needs a moment to start.
2. Make sure the address is exactly http://127.0.0.1:5077.
3. Restart the laptop. Scalefox starts at login.
4. Still nothing: run the installer again, the same way as the first time. This repairs the app and keeps your
   data.
5. Still nothing: tell the owner.

Linux: `systemctl --user status scalefox.service` shows whether Scalefox runs, and
`systemctl --user restart scalefox.service` restarts it. Store windows need a desktop session: Scalefox started
on a machine without a screen (a server) can not open them.

### A store logged you out

1. Open **Account Setup**. The profile shows as needing sign-in.
2. Press **Sign in** and sign in again (section 5.3).

Stores sometimes log you out after a while or after many orders. This is normal.

### An update failed

1. Scalefox goes back to the old version by itself. Your data is put back.
2. Keep using the app as before.
3. Tell the owner what the message said. Press **Send logs to developer** and send the file (section 10).

### An order waits and says the store windows are busy

Light mode allows a few store windows at a time (section 8). The order starts when another run finishes. Nothing is ordered while
it waits. You can press **Stop Automation** in the order window.

### A store says "Cash on Delivery not available" or "Unavailable for this payment"

That is the store's own decision for this order, not a Scalefox problem. Amazon, for example, often refuses Cash on
Delivery for expensive orders (₹15,000 and more) or for some items and PIN codes. Flipkart sometimes asks for a small
online advance before Cash on Delivery. Nothing was ordered. Try UPI, a card, fewer units per order or another
profile.

### A store sign-in does not work

- **Croma says "Something went wrong please try again after sometime":** that is Croma's own server. Wait a minute
  and try again in the same Croma window (Scalefox keeps watching it). If it keeps happening, try again later.
- **Samsung, OPPO and Mi:** the window opens with your number already filled in. Paste or type your password there
  yourself, once. Scalefox never types passwords.
- **OPPO says "Device environment not secure":** OPPO blocks sign-ins in an automated window. Tell the owner.
- **The window closed before you finished:** the app says so. Press **Sign in** again.
- If you did sign in but the profile still shows as signed out, press **Check** in Account Setup.

### "Port 5077 is already used by another program"

Another program on the laptop is using the address Scalefox needs.

1. Restart the laptop and run the installer again.
2. If the message comes back, tell the owner. Do not change the port yourself.
