import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins { kotlin("jvm") version "2.0.21" }

// Bytecode level 17 so the same sources can be used from an Android module (AGP 8.x).
java { sourceCompatibility = JavaVersion.VERSION_17; targetCompatibility = JavaVersion.VERSION_17 }
kotlin { compilerOptions { jvmTarget.set(JvmTarget.JVM_17) } }

dependencies {
    testImplementation(kotlin("test"))
}

tasks.test {
    useJUnitPlatform()
    systemProperty("nexus.interopOut", layout.buildDirectory.file("kotlin_envelope.json").get().asFile.absolutePath)
    testLogging { events("passed", "failed") }
}
