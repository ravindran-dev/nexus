import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins { kotlin("jvm") }

// Bytecode level 17 so the same module is used by the Android app (AGP 8.x).
java { sourceCompatibility = JavaVersion.VERSION_17; targetCompatibility = JavaVersion.VERSION_17 }
kotlin { compilerOptions { jvmTarget.set(JvmTarget.JVM_17) } }

dependencies {
    implementation("org.bouncycastle:bcprov-jdk18on:1.79")
    testImplementation(kotlin("test"))
}

tasks.test {
    useJUnitPlatform()
    systemProperty("nexus.interopOut", layout.buildDirectory.file("kotlin_envelope.json").get().asFile.absolutePath)
    // Live interop against a real Python node (skipped when the repo venv is missing).
    systemProperty("nexus.repo", rootProject.projectDir.resolve("../..").canonicalPath)
    testLogging { events("passed", "failed", "skipped"); showStandardStreams = true; exceptionFormat = org.gradle.api.tasks.testing.logging.TestExceptionFormat.FULL }
}
