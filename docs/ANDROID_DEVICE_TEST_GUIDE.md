# Android device test guide (Phase 3)

**The app has never been launched on a phone or an emulator.** It builds, passes lint, and
passes its workflow tests under Robolectric (a simulated Android runtime on the JVM). Nothing
else is known about how it behaves on a device. Use this guide to find out, and record the
results with `scripts/device_harness.py`.

Short of time? PHONE-TEST-30-MIN.md is a one-page first test with three phones and a laptop, and
the only one that covers Bluetooth.

All data in a test must be synthetic. Use a throwaway group and never real people or locations.

## 1. The build to test

| File | Size | SHA-256 |
| --- | --- | --- |
| `apps/android/app/build/outputs/apk/debug/app-debug.apk` | 20,604,255 bytes | `8a4443d6dedbdd0c7a9a8a232db61f0e388fe09f756ac7f56162a4d25d171203` |
| `apps/android/app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk` (instrumented tests) | 1,066,647 bytes | `47809ef9b5876017722fe15c57a2b893d6a71d8ad18c8933bb8f9bef0274fe30` |

These are debug builds signed with the Android debug key: package `org.nexus.app`, minSdk 26
(Android 8.0), targetSdk 36. They are for testing only and must not be distributed. The `build/`
directory is not in git, so rebuild from the commit under test (ANDROID_BUILD_GUIDE.md) and
record its hash. A rebuild produces a different hash.

```bash
sha256sum apps/android/app/build/outputs/apk/debug/app-debug.apk
git rev-parse HEAD
```

## 2. Prepare each phone

1. Settings > About phone > tap *Build number* 7 times > Developer options > **USB debugging** on.
2. Connect by USB and accept the computer's key on the phone.
3. On the laptop: `adb devices -l` must list the phone as `device` (not `unauthorized`).
4. Install: `adb install -r apps/android/app/build/outputs/apk/debug/app-debug.apk`,
   or for every attached phone at once:
   `python scripts/device_harness.py install --apk apps/android/app/build/outputs/apk/debug/app-debug.apk`
5. Turn off mobile data on test phones so that "no internet" is real.
6. Record the model, Android version, RAM and security patch. `device_harness.py devices` prints them.

To remove the app afterwards: `adb uninstall org.nexus.app`. This deletes its identity and log.

## 3. Start the laptop node

```bash
python -m venv .venv && .venv/bin/pip install -e ".[all]"   # once, from the repository root
.venv/bin/nexus up --name "Laptop A (SYNTHETIC)" --group "Drill (SYNTHETIC)"
```

It prints the mesh port (TCP 47800) and the dashboard (`http://127.0.0.1:8080`). The dashboard
stays on loopback. Open it on the laptop and take the **join code** (QR) from it. Allow TCP 47800
and UDP 47700 through the laptop firewall, otherwise phones cannot reach it.

## 4. First launch checklist (record PASS/FAIL for each)

| # | Check | Expected |
| --- | --- | --- |
| L1 | App opens | Onboarding: name, join code (scan or paste). No crash |
| L2 | Notification permission (Android 13+) | Asked at start. Refusing does not stop the app |
| L3 | Camera and location permissions | Camera asked only when you tap *Scan*; location only when you ask for your position (denying it offers tap-the-map) |
| L4 | Damaged code | Paste half a code: a clear message, "This join code is damaged ..." |
| L5 | Valid code | "Waiting for approval". The laptop dashboard lists a join request with platform android |
| L6 | Approve on laptop | Phone opens the main screen with the approved role |
| L7 | Rotate during onboarding | Typed name and code are kept |
| L8 | Report offline | Wi-Fi off, submit an SOS: "Report saved on this phone · not sent yet" |
| L9 | Reconnect | Wi-Fi on: the report appears on the laptop. The phone's "not confirmed yet" count drops |
| L10 | Background 10 min | Notification visible. A laptop report arrives meanwhile and is shown on return |
| L11 | Force-stop and reopen | `adb shell am force-stop org.nexus.app`, reopen: same identity, all reports kept, no new onboarding |
| L12 | Battery saver on | Repeat L9 and L10 and note any difference |
| L13 | Half-written report survives rotation | Rotate while typing an SOS: the text is kept |

## 5. Useful adb commands

```bash
adb logcat --pid=$(adb shell pidof org.nexus.app)              # app log only
adb shell run-as org.nexus.app ls files files/data             # debug build only
adb shell run-as org.nexus.app cat files/data/events.jsonl | wc -l
adb shell dumpsys meminfo org.nexus.app | grep TOTAL           # memory (PSS)
adb shell dumpsys battery                                      # level, temperature (tenths °C)
adb shell dumpsys activity services org.nexus.app              # is NodeService running?
adb shell am force-stop org.nexus.app                          # simulate a kill
adb shell svc wifi disable ; adb shell svc wifi enable         # partition (some phones need: cmd wifi set-wifi-enabled disabled)
adb shell dumpsys deviceidle force-idle                        # enter Doze (screen off, unplugged); 'unforce' to leave
adb exec-out screencap -p > shot.png
```

`run-as` works only with the debug build. The harness reads the event log that way.

## 6. The harness

`scripts/device_harness.py` drives the phones over adb and the laptop over its API. It
**writes only what it measured** (`benchmarks/results/physical/*.json`, kind
`measured-physical`), and refuses to write anything when no phone is attached.

```bash
python scripts/device_harness.py devices
python scripts/device_harness.py snapshot --config B --notes "2 phones, laptop hotspot, 3 m apart"
python scripts/device_harness.py deliver --config A --laptop http://127.0.0.1:8080 --count 20
python scripts/device_harness.py partition --config A --laptop http://127.0.0.1:8080 --device SERIAL --count 10 --offline-s 30
python scripts/device_harness.py connect-time --config A --laptop http://127.0.0.1:8080 --device SERIAL --name "Phone 1" --repeat 5
```

| Command | Measures |
| --- | --- |
| `snapshot` | Per phone: battery, temperature, voltage, charging, PSS memory, stored event count, clock offset from the laptop |
| `deliver` | Laptop creates N synthetic reports, and the harness times until each phone stores all of them (delivery ratio, per-device time) |
| `partition` | Wi-Fi off on one phone, reports created meanwhile, Wi-Fi on, and the catch-up time |
| `connect-time` | Force-stop, start, and the time until the laptop has a session with that phone (by display name) |

Times are upper bounds set by the 0.5 s poll interval. `svc wifi` may be refused on some
Android versions. If `partition` fails there, toggle Wi-Fi by hand and time it with
`snapshot` before and after.

## 7. Instrumented tests (optional)

The workflow tests in `app/src/sharedTest` also run on a device. **They erase the app's data**
(identity and log), so use only a dedicated test phone:

```bash
cd apps/android && ./gradlew :app:connectedDebugAndroidTest
# or with the prebuilt APKs:
adb install -r app/build/outputs/apk/debug/app-debug.apk
adb install -r app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk
adb shell am instrument -w org.nexus.app.test/androidx.test.runner.AndroidJUnitRunner
```

## 8. What to send back

For every run: the harness JSON files, the checklist in section 4 with PASS/FAIL, `adb logcat`
of any crash, screenshots of anything confusing, the phone models, and the APK hash. The
configurations and cases are in PHYSICAL_DEVICE_TEST_PLAN.md.
