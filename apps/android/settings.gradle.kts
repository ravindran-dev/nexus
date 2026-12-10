pluginManagement {
    repositories { gradlePluginPortal(); mavenCentral() }
}
dependencyResolutionManagement {
    repositories { mavenCentral() }
}
rootProject.name = "nexus-android"
// Pure-Kotlin protocol core: builds and tests on any JVM (no Android SDK needed).
include(":nexus-core-kt")
// The Android application module needs the Android SDK + Google Maven (see docs/ANDROID_SETUP.md).
// Enable with: ./gradlew -PwithAndroidApp ...  once those are available.
if (providers.gradleProperty("withAndroidApp").isPresent) include(":app")
