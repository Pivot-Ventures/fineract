import java.util.Base64

plugins {
    id("com.android.application")
    // The Flutter Gradle Plugin must be applied after the Android and Kotlin Gradle plugins.
    id("dev.flutter.flutter-gradle-plugin")
}

// White-label brand from `--dart-define=BRAND=zera|pivot` (Flutter passes dart-defines to Gradle
// base64-encoded in the "dart-defines" property). Default: pivot, the existing Pivosacc app.
val dartDefines: Map<String, String> =
    (project.findProperty("dart-defines") as String?)
        ?.split(",")
        ?.mapNotNull {
            val kv = String(Base64.getDecoder().decode(it)).split("=", limit = 2)
            if (kv.size == 2) kv[0] to kv[1] else null
        }?.toMap() ?: emptyMap()
val brand = (dartDefines["BRAND"] ?: "pivot").lowercase()
val brandAppId = if (brand == "zera") "ug.zera.member" else "tech.pivotventures.pivosacc"
val brandLabel = if (brand == "zera") "Zera" else "Pivosacc"

android {
    namespace = "tech.pivotventures.pivosacc"
    compileSdk = flutter.compileSdkVersion
    ndkVersion = flutter.ndkVersion

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    defaultConfig {
        // Placeholder Zera id until the Scheme confirms its Play Store package name.
        applicationId = brandAppId
        manifestPlaceholders["appLabel"] = brandLabel
        manifestPlaceholders["appIcon"] = if (brand == "zera") "@mipmap/ic_launcher_zera" else "@mipmap/ic_launcher"
        // You can update the following values to match your application needs.
        // For more information, see: https://flutter.dev/to/review-gradle-config.
        minSdk = flutter.minSdkVersion
        targetSdk = flutter.targetSdkVersion
        // Uses the version code from pubspec.yaml. When using split APKs, 1000 * ABI_VERSION
        // is added automatically by Flutter. (https://developer.android.com/studio/build/configure-apk-splits#configure-APK-versions)
        // You can force using the value of versionCode by specifying the `-P force-version-code-ignoring-abi=true`
        // flag during build.
        versionCode = flutter.versionCode
        versionName = flutter.versionName
    }

    buildTypes {
        release {
            // TODO: Add your own signing config for the release build.
            // Signing with the debug keys for now, so `flutter run --release` works.
            signingConfig = signingConfigs.getByName("debug")
        }
    }
}

kotlin {
    compilerOptions {
        jvmTarget = org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17
    }
}

flutter {
    source = "../.."
}

dependencies {
    // AppCompat launch theme: local_auth's biometric prompt crashes on Android 8 and below without it.
    implementation("androidx.appcompat:appcompat:1.7.0")
}
