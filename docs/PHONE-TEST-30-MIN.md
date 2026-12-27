# Phone test in 30 minutes

**Status: NOT RUN.** You need a Moto G34, an iQOO, a Samsung, one laptop and a way to join them (a
router, or the Samsung's hotspot). Use made-up reports only and write "TEST" in every title. Never
fill in a result you did not see.

## Before (not part of the 30 minutes)

- Laptop: `nexus` installed (README). The firewall lets in TCP 47800 and UDP 47700.
- App: the `nexus-debug-apk` file from the GitHub Actions run of the commit you test. Put it on each phone,
  open it and allow the installation. Remove an older NEXUS first.
- Pair **Moto with iQOO** and **Moto with Samsung** in Android's Bluetooth settings. Do not pair iQOO with Samsung.
- Charge all phones. Set NEXUS to "Unrestricted" (or similar) under Settings > Apps > NEXUS > Battery.

## Steps

**Part 1: join (8 min).** All phones and the laptop on the same Wi-Fi or hotspot, mobile data off.

1. Laptop: `nexus up --name "Laptop TEST" --group "Phone test"`, open http://127.0.0.1:8080, page **Devices**.
2. Each phone: open NEXUS, type a name, *Scan join QR code*. Laptop: compare the fingerprint, choose *rescue volunteer*, **Approve**.

**Part 2: Wi-Fi (6 min).**

3. Moto: **Map** > **Report**, tap the map, title "TEST 1", *Sign & send report*. Look at the laptop and the other phones.
4. iQOO: Wi-Fi off. Send "TEST 2". Wait 1 minute, Wi-Fi on. Time until the laptop shows it.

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

11. Wi-Fi on for all phones. Wait 1 minute. The number at the top right counts each device once, and the laptop has all four reports once.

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
