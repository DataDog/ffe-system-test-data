plugins {
    kotlin("jvm") version "2.0.21"
    application
}

val nativeDir = System.getenv("ANDROID_NATIVE_DIR")
    ?: error("set ANDROID_NATIVE_DIR to the android-native folder")

sourceSets {
    main {
        kotlin.srcDir("$nativeDir/verifier/src/main/kotlin")
    }
}

dependencies {
    implementation("org.json:json:20240303")
}

kotlin { jvmToolchain(17) }

application {
    mainClass.set("com.datadog.ffeverifier.adapter.MainKt")
}
