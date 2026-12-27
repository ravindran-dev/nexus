# Android build guide

Two Gradle projects live under `apps/android`:

| Module | What it is | Needs |
| --- | --- | --- |
| `:nexus-core-kt` | Pure-Kotlin node: protocol, crypto, sync, event log, reducer, authority checks. Runs on any JVM. | JDK 17-21, Maven Central |
| `:app` | Android app (Compose) that hosts the node. | JDK 17-21, Android SDK 36, the Android Gradle plugin from Google's Maven (`dl.google.com`) |

Toolchain pinned in the repository: Gradle 8.14.3 (wrapper), Android Gradle plugin 8.13.0,
Kotlin 2.1.21, `compileSdk`/`targetSdk` 36, `minSdk` 26.

## Status in this environment (Phase 3)

| Step | Result | Detail |
| --- | --- | --- |
| `:nexus-core-kt:test` | PASS | 23 tests: AuthorityTest 7, InteropTest 4, LiveInteropTest 2 (real Python node over localhost TCP), MobileEfficiencyTest 5, RegisterTest 1, TransportTest 3, MemoryProfileTest 1 (measures only when `NEXUS_MEM_PROFILE` is set) |
| `:app:testDebugUnitTest` | PASS | 5 workflow tests under Robolectric (onboarding, damaged join code, rotation, approval, offline report survives restart). Robolectric's Android jar was fetched through the same Maven Central mirror, using a local init script that sets `robolectric.dependency.repo.url` |
| `:app:lintDebug` | PASS (0 errors, 8 warnings) | Was 15 in Phase 2.1. The remaining 8: 6 GradleDependency and 1 NewerVersionAvailable (version bumps, left for a dependency update), 1 DiscouragedApi (the QR scanner's `fullSensor` orientation, kept on purpose) |
| `:app:assembleDebug` | PASS | 20,604,255 bytes, SHA-256 `8a4443d6dedbdd0c7a9a8a232db61f0e388fe09f756ac7f56162a4d25d171203` (unsigned debug build, not distributed) |
| `:app:assembleDebugAndroidTest` | PASS | Instrumented test APK (same workflow tests; they erase app data) |
| APK on an emulator | NOT RUN | No KVM on this machine |
| APK on a device | NOT RUN | No device. See ANDROID_DEVICE_TEST_GUIDE.md |

Earlier on 2026-12-20 the build was blocked: Gradle reported `Plugin [id:
'com.android.application', version: '8.13.0'] was not found`, because the network policy
refused `dl.google.com` (`maven.google.com` redirects there, so it is no alternative).
Installing the SDK accepted Google's Android SDK license inside this build container only.

The app compiles, links and passes lint. That is all: nothing here shows that it starts,
looks right, keeps its permissions or networks correctly on a phone. The Kotlin core
results apply to the JVM only.

## Building on a normal developer machine

Requirements: JDK 17-21, Android Studio or the command-line SDK with platform 36, and
normal internet access (Maven Central, `dl.google.com`, `services.gradle.org`).

```bash
cd apps/android
./gradlew -PcoreOnly :nexus-core-kt:test      # JVM core and interop tests, no SDK needed
./gradlew :app:assembleDebug                  # APK: app/build/outputs/apk/debug/app-debug.apk
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

`-PcoreOnly` leaves out `:app`, so the core can be built where the Android Gradle plugin is
not reachable (for example a CI runner without an SDK). The CI workflow
(`.github/workflows/ci.yml`) has a `kotlin-core` job (`-PcoreOnly`) and a separate
`android-app` job (`:app:assembleDebug`). Neither has run yet, because nothing was pushed.

`LiveInteropTest` starts a Python node with the repository's `.venv/bin/nexus`. If that file
is missing it prints `SKIP` and returns, and Gradle still reports it as passed. Check the
test output for `SKIP` before counting it.

## Restricted networks

If Maven Central is rate-limited or blocked but Google Cloud Storage is reachable, Google
runs an official HTTPS mirror of Maven Central at
`https://maven-central.storage-download.googleapis.com/maven2`. Use it through a **local**
Gradle init script; do not commit it:

```kotlin
// ~/mirror.init.gradle.kts  (local only)
beforeSettings {
    pluginManagement.repositories { maven("https://maven-central.storage-download.googleapis.com/maven2"); gradlePluginPortal() }
    dependencyResolutionManagement.repositories { maven("https://maven-central.storage-download.googleapis.com/maven2") }
}
```

```bash
./gradlew --init-script ~/mirror.init.gradle.kts -PcoreOnly :nexus-core-kt:test
```

Robolectric (the app's unit tests) downloads its Android jar from Maven Central at test time,
outside Gradle's repositories. Point it at the same mirror in a second local init script:

```kotlin
// ~/robolectric-mirror.init.gradle.kts  (local only)
allprojects { tasks.withType<Test>().configureEach {
    systemProperty("robolectric.dependency.repo.url", "https://maven-central.storage-download.googleapis.com/maven2") } }
```

This is how the core and app test results above were produced. TLS verification stays on,
and Gradle checks the same artifacts and the same checksums Maven Central publishes. There
is no equivalent official mirror for `dl.google.com`, so the app cannot be built that way.

Do not:

- add unofficial or third-party mirrors to the build;
- disable TLS verification, or set `systemProp.javax.net.ssl.*` to trust everything;
- commit init scripts, credentials or local proxy settings.

## If `dl.google.com` is not reachable

Any one of these is enough:

1. Build on a machine with normal internet access (commands above).
2. Push the branch and let the `android-app` CI job build it (needs the repository owner's
   go-ahead to push).
3. Allow `dl.google.com` in the environment's network settings, then install the SDK with
   `sdkmanager "platforms;android-36" "build-tools;36.0.0"` and run `:app:assembleDebug`
   with `ANDROID_HOME` set (no `local.properties` needs to be committed).

After a build, follow PHYSICAL_DEVICE_TEST_PLAN.md. Record the commit, the APK's SHA-256
and the device list with every result.
