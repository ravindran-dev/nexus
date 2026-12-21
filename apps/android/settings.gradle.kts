pluginManagement {
    repositories { google(); mavenCentral(); gradlePluginPortal() }
    plugins {
        id("com.android.application") version "8.13.0"
        id("org.jetbrains.kotlin.android") version "2.1.21"
        id("org.jetbrains.kotlin.plugin.compose") version "2.1.21"
        kotlin("jvm") version "2.1.21"
    }
}
dependencyResolutionManagement {
    repositories { google(); mavenCentral() }
}
rootProject.name = "nexus-android"
include(":nexus-core-kt")   // pure-Kotlin full node: protocol, crypto, sync, storage (JVM-testable)
// Android app (Compose) hosting the node. -PcoreOnly skips it, so the JVM core can be built and
// tested where the Android Gradle plugin (dl.google.com) is unavailable, e.g. in CI without an SDK.
if (file("app").exists() && !providers.gradleProperty("coreOnly").isPresent) include(":app")
