# Phone test in 30 minutes

**Status: NOT RUN.** You need a Moto G34, an iQOO, a Samsung, one laptop and a way to join them. Use
made-up reports only and write "TEST" in every title. Never fill in a result you did not see.

**Use the Samsung's hotspot, not the college Wi-Fi.** Many college and guest networks keep devices apart
from each other or ask for a login page. Then the phones cannot see the laptop, and nothing in NEXUS
can change that. A router of your own is fine too. Mobile data can stay off; if the Samsung refuses to
open a hotspot without it, leave it on. NEXUS itself needs no internet.

## Before (allow an hour, one day earlier)

### 1. Get the app file (APK)

GitHub builds it. It exists only after the version you want to test was pushed and its **android-app** job is green.

1. On the laptop, sign in to github.com. Without an account the file cannot be downloaded.
2. Open the repository, then **Actions**, then the newest **CI** run of the branch you test. Write down the
   commit (7 characters) for the results table.
3. If **android-app** is still yellow, wait. If it is red, there is no file: send the team the red lines.
4. On the run's summary page scroll down to **Artifacts** and click **nexus-debug-apk**. It is kept for 90 days by default.
5. You get a **zip**. Unpack it. The file inside that ends in `.apk` is the app. A phone cannot install the zip.

### 2. Put it on each phone

1. Copy the `.apk` to the phone with a USB cable (choose *File transfer* on the phone) into **Downloads**.
2. Remove an older NEXUS first. An APK from another CI run may otherwise be refused with "App not installed".
   Removing it deletes the test reports on that phone, and it has to join again.
3. Open the file in the phone's file manager. Android may ask you to allow this file manager to install apps. Allow it.

If the phone refuses, the names below may differ a little between versions:

- **Google Play Protect** may warn, because it does not know the app. Tap *More details*, then *Install anyway*, if
  it is offered. It may ask for a scan, which needs internet, or for your PIN. Leave Play Protect itself switched on.
- **Samsung Auto Blocker** may stop every app that is not from a store. Settings > *Security and privacy* > *Auto
  Blocker* > off. Install NEXUS, then switch it **on** again.
- Do this only for the file you downloaded yourself in part 1, never for one that arrived in a chat.
- Still refused: try another phone, write down the exact message and go on with the phones that work.

### 3. Prepare the laptop

`nexus` is installed (README). A firewall may have to let in TCP 47800 (reports) and UDP 47700 (finding each other).
These commands were written from the manuals and not tried on every system:

| System | Before the test | After the test |
| --- | --- | --- |
| Fedora | `sudo firewall-cmd --add-port=47800/tcp --add-port=47700/udp` | gone after a restart, or `sudo firewall-cmd --reload` |
| Ubuntu | `sudo ufw status`; if it says *active*: `sudo ufw allow 47800/tcp` and `sudo ufw allow 47700/udp` | `sudo ufw delete allow 47800/tcp` and `sudo ufw delete allow 47700/udp` |
| Arch | Has no firewall unless you set one up. With firewalld use the Fedora line, with ufw the Ubuntu line | as there |
| Windows | PowerShell **as administrator**: `New-NetFirewallRule -DisplayName "NEXUS TCP" -Direction Inbound -Protocol TCP -LocalPort 47800 -Action Allow` and `New-NetFirewallRule -DisplayName "NEXUS UDP" -Direction Inbound -Protocol UDP -LocalPort 47700 -Action Allow` | `Remove-NetFirewallRule -DisplayName "NEXUS TCP"` and the same with `"NEXUS UDP"` |

NEXUS was developed and tested on Linux. If you can choose, use a Linux laptop.

### 4. Prepare the phones

- Pair **Moto with iQOO** and **Moto with Samsung** in Android's Bluetooth settings. Do not pair iQOO with Samsung.
- Charge all phones. Set NEXUS to "Unrestricted" (or similar) under Settings > Apps > NEXUS > Battery.

## Steps

**Part 1: join (8 min).** Samsung: hotspot on. Laptop, Moto and iQOO: join it.

1. Laptop: `nexus up --name "Laptop TEST" --group "Phone test"`, open http://127.0.0.1:8080, page **Devices**.
2. Each phone: open NEXUS, type a name, *Scan join QR code*. Laptop: compare the fingerprint, choose *rescue volunteer*, **Approve**.
   If the laptop does not see the phone within 2 minutes: are both on the hotspot? Did you open the firewall? The QR code holds the
   laptop's address, so reload the laptop's **Devices** page after it joined the hotspot and scan again. Still nothing: write FAIL and the message.

**Part 2: Wi-Fi (6 min).**

3. Moto: **Map** > **Report**, tap the map, title "TEST 1", *Sign & send report*. Look at the laptop and the other phones.
4. iQOO: Wi-Fi off, Bluetooth in NEXUS still off. Send "TEST 2". Wait 1 minute, Wi-Fi on. Time until the laptop shows it.

**Part 3: Bluetooth only (13 min).** Wait until every phone shows the same reports. Then switch
Wi-Fi and the hotspot off on **all three phones**. The top right of NEXUS must say "No devices".

5. iQOO: **Devices** > *Turn on Bluetooth*, and tap **Don't allow**. Read the message. Then allow "Nearby devices" in the app's
   permissions and go back to NEXUS. (Android 11 or older does not ask: write "no question".)
6. Moto and Samsung: *Turn on Bluetooth*, **Allow**.
7. Moto: tap **Connect** at the iQOO and at the Samsung. Time until each says "connected over Bluetooth".
8. Samsung: send "TEST 3". Time until the Moto shows it, then the iQOO (it can only come through the Moto).
9. Carry the Samsung away until the Moto no longer shows it as connected. Count your steps. Send "TEST 4" on the Samsung. Walk back. Time until the Moto shows it.
10. Moto: Bluetooth off in Android's quick settings. Read the message in NEXUS. Bluetooth on again. Time until both are connected.

**Part 4: both together (3 min).**

11. Samsung: hotspot on. Moto, iQOO and laptop: join it again. Wait 1 minute. The number at the top right counts each device once, and the laptop has all four reports once.

**Reading "not confirmed yet"** (pages **Map** and **Devices**): it counts your own reports that no other device has confirmed. If a link
breaks just after a report arrived, the confirmation is lost and the number stays up, although the report did arrive. So
do not judge by this number: look at the other device. A number that stays up after steps 4 or 9 is not a FAIL.

**Do not use *Leave group* and then join the same group again** with a phone. Its new reports may then never reach the others, without
an error. If a phone has to start over: uninstall NEXUS, install it again, and approve it as a new device.

## Results

Date: ____ Commit: ____ Android versions: Moto ____ iQOO ____ Samsung ____

| Step | Expected | Moto G34 | iQOO | Samsung | Time / note |
| --- | --- | --- | --- | --- | --- |
| 2 | Approved, main screen opens | | | | |
| 3 | TEST 1 on all devices | | | | |
| 4 | TEST 2 arrives after Wi-Fi is back | — | | — | |
| 5 | Clear message, app goes on; works once allowed | — | | — | |
| 7 | "connected over Bluetooth" | | | | |
| 8 | TEST 3 on the Moto, then on the iQOO | | | — | |
| 9 | Link drops, comes back by itself (can take 90 s), TEST 4 arrives | | — | | steps: |
| 10 | Says Bluetooth is off; both phones come back | | | | |
| 11 | No device counted twice, no report twice | | | | |
| all | No crash, no freeze, not hot | | | | |

Write PASS, FAIL or "not done". For a FAIL, take a screenshot of **Devices** and, with the phone on USB,
save `adb logcat -d > phone.txt`. A log can contain names and addresses: look through it before sharing.

**After the test:** change "not yet tested between real phones" only for the steps that passed, and name the phones,
the date and the commit. A pass here says nothing about battery, long distances or more than three phones.
