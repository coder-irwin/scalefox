SCALEFOX FOR WINDOWS - READ ME (5 minutes)
==========================================

Scalefox runs on your own PC and opens in your browser at http://127.0.0.1:5077
It needs Windows 10 or 11 (64-bit), about 2 GB of free space and an internet connection
for the first install. You do NOT need admin rights, Python or any technical knowledge.


1. FIRST INSTALL
----------------
 1. Download the Scalefox ZIP file.
 2. Right-click the ZIP and choose "Extract All...". Pick a normal folder, for example
    Downloads, and click Extract. (Do not run anything from inside the ZIP.)
 3. Open the extracted folder and double-click "Setup (Windows).bat".
    If Windows says "Windows protected your PC": click "More info", then "Run anyway".
 4. A black window shows the steps [1/7] ... [7/7] in plain English. It installs only
    what is missing (Google Chrome, a private Python just for Scalefox), sets everything
    up, checks that Scalefox works and opens it in your browser.
 5. When it says DONE, press a key to close the window.

The desktop now has a "Scalefox" link, and Scalefox starts by itself when you log in.
Sign in to your store accounts yourself in Account Setup. Scalefox never asks you to
type passwords into these setup windows.


2. DAILY USE
------------
 - Double-click the "Scalefox" link on the desktop (or open http://127.0.0.1:5077).
 - The version number is shown in the dashboard menu, next to the "Update" button.
 - You can close the browser; Scalefox keeps running in the background.
 - Turning the PC off is fine. Scalefox starts again at the next login.


3. UPDATING
-----------
Way A - the Update button (easiest, needs internet):
   In the dashboard press "Update". It waits until no order is running, backs up your
   data, installs the new version, tests it and switches. If anything goes wrong, the
   old version comes back by itself.

Way B - from a downloaded ZIP (no internet needed during the update):
 1. Download the NEW Scalefox ZIP, right-click it, "Extract All...".
 2. In the new folder double-click "Update (Windows).bat".
 3. It finds your installed Scalefox by itself and shows: old version -> new version.
 4. If an order is running it WAITS (up to 30 minutes) and never interrupts it.
 5. It backs up your data, installs and tests the new version, and switches.
    ANY problem: it puts the old version back automatically and starts it again.
 6. When it says DONE you can delete the downloaded folder.

Your data (sign-ins, cards, addresses, orders, settings) is never replaced by an update.


4. WHERE THINGS ARE
-------------------
 Program files : %LOCALAPPDATA%\Scalefox        (replaced by updates)
 Your data     : %LOCALAPPDATA%\ScalefoxData    (never touched by updates)
 Backups       : %LOCALAPPDATA%\ScalefoxData\backups   (the last 5 are kept)
 Logs          : %LOCALAPPDATA%\ScalefoxData\logs      (setup.log, update.log, app.log)
 Location note : %LOCALAPPDATA%\Scalefox\install_path.txt (helps the updater find Scalefox)

 (Type %LOCALAPPDATA% in the File Explorer address bar to open that folder.)


5. TROUBLESHOOTING
------------------
 "These files are still inside the ZIP" / "temporary folder"
     You opened the file from inside the ZIP. Right-click the ZIP, "Extract All...",
     then run the file from the extracted folder.

 Scalefox does not open / the page does not load
     Wait one minute after logging in, then try again. Still nothing: double-click
     "Setup (Windows).bat" again. It REPAIRS the install and keeps all your data.

 "Port 5077 is used by another program"
     Setup picks the next free port by itself and tells you the new address.

 Smart App Control / "This app has been blocked"
     Setup and the updater handle this by themselves (they use a different way to
     start Python). You do not need to change any security setting.

 Google Chrome could not be installed
     Install it from https://www.google.com/chrome/ and run "Setup (Windows).bat" again.

 The update said "failed and was undone"
     Nothing is lost: the old version is running again with your data. Send the logs
     (dashboard: "Send logs to developer") and try again later.

 The update said "an order is in progress"
     Finish or stop the order, then run "Update (Windows).bat" again.

 Something else
     In the dashboard press "Send logs to developer". The logs never contain your
     passwords, card numbers or the admin key.


6. UNINSTALL
------------
 Open a Command Prompt in the extracted Scalefox folder and run:
     installer\install_windows.bat --uninstall
 This removes the program, the desktop link and the start at login. Your data folder
 stays (delete %LOCALAPPDATA%\ScalefoxData yourself only if you really want to).
