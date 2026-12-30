SCALEFOX FOR MAC - READ ME (5 minutes)
======================================

Scalefox runs on your own Mac and opens in your browser at http://127.0.0.1:5077
It needs macOS 12 or newer, about 2 GB of free space and an internet connection for the
first install. You do NOT need admin rights, Python or any technical knowledge.


1. FIRST INSTALL
----------------
 1. Download the Scalefox ZIP file. Double-click it: Finder unzips it into a folder.
 2. Move that folder somewhere normal, for example Documents (not the Trash, not a
    temporary folder).
 3. Open the folder. RIGHT-click "Install (Mac).command" and choose "Open", then "Open"
    again. (Only the first time: macOS asks because the file comes from the internet.)
 4. A Terminal window shows the steps [1/7] ... [7/7]. It installs only what is missing
    (Google Chrome, a private Python just for Scalefox if the Mac has none), sets
    everything up, checks that Scalefox works and opens it in your browser.
 5. If macOS asks whether Terminal may use the Desktop, click "Allow" (for the link).
 6. When it says DONE, press a key and close the window.

The desktop now has a "Scalefox" link, and Scalefox starts by itself when you log in.
Sign in to your store accounts yourself in Account Setup. Scalefox never asks you to
type passwords into these setup windows.


2. DAILY USE
------------
 - Double-click the "Scalefox" link on the desktop (or open http://127.0.0.1:5077).
 - The version number is shown in the dashboard menu, next to the "Update" button.
 - You can close the browser; Scalefox keeps running in the background.


3. UPDATING
-----------
Way A - the Update button (easiest, needs internet):
   In the dashboard press "Update". It waits until no order is running, backs up your
   data, installs the new version, tests it and switches. Any problem: the old version
   comes back by itself.

Way B - from a downloaded ZIP (no internet needed during the update):
 1. Download the NEW Scalefox ZIP and double-click it to unzip it.
 2. In the new folder right-click "Update (Mac).command" > "Open" > "Open".
 3. It finds your installed Scalefox by itself and shows: old version -> new version.
 4. If an order is running it WAITS (up to 30 minutes) and never interrupts it.
 5. It backs up your data, installs and tests the new version, and switches.
    ANY problem: it puts the old version back automatically and starts it again.
 6. When it says DONE you can delete the downloaded folder.

Your data (sign-ins, cards, addresses, orders, settings) is never replaced by an update.


4. WHERE THINGS ARE
-------------------
 Program files : ~/Scalefox        (replaced by updates)
 Your data     : ~/ScalefoxData    (never touched by updates)
 Backups       : ~/ScalefoxData/backups   (the last 5 are kept)
 Logs          : ~/ScalefoxData/logs      (setup.log, update.log, app.log)
 Location note : ~/Library/Application Support/Scalefox/install_path.txt
 Start at login: ~/Library/LaunchAgents/in.scalefox.user.plist


5. TROUBLESHOOTING
------------------
 "cannot be opened because it is from an unidentified developer"
     Right-click the file, choose "Open", then "Open" again.

 "This folder is a temporary folder" / "protected copy"
     Move the unzipped Scalefox folder to Documents with Finder and try again.

 Scalefox does not open / the page does not load
     Wait one minute, try again. Still nothing: run "Install (Mac).command" again.
     It REPAIRS the install and keeps all your data.

 Google Chrome could not be installed
     Install it from https://www.google.com/chrome/ and run "Install (Mac).command" again.

 The update said "failed and was undone"
     Nothing is lost: the old version is running again with your data. Send the logs
     (dashboard: "Send logs to developer") and try again later.

 The update said "an order is in progress"
     Finish or stop the order, then run "Update (Mac).command" again.


6. UNINSTALL
------------
 In Terminal, in the unzipped Scalefox folder:
     python3 installer/install.py --uninstall
 This removes the program, the desktop link and the start at login. Your data folder
 ~/ScalefoxData stays (delete it yourself only if you really want to).
