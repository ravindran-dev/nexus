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
if (file("app").exists()) include(":app")   // Android app (Compose) hosting the node
