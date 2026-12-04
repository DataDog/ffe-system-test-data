// A JVM build of the android-native Kotlin verifier with a JSON-lines adapter.
// The verifier sources come from ANDROID_NATIVE_DIR (the android-native folder
// of libdd-rc-mobile-spike). This build does not change them.
pluginManagement {
    repositories {
        mavenCentral()
        gradlePluginPortal()
    }
}

dependencyResolutionManagement {
    repositories { mavenCentral() }
}

rootProject.name = "android-native-jvm-adapter"
