plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

val keystorePath = System.getenv("BILIDROP_KEYSTORE_PATH")?.trim().orEmpty()
    .ifEmpty { (project.findProperty("BILIDROP_KEYSTORE_PATH") as String?)?.trim().orEmpty() }
val keystorePassword = System.getenv("BILIDROP_KEYSTORE_PASSWORD")?.trim().orEmpty()
    .ifEmpty { (project.findProperty("BILIDROP_KEYSTORE_PASSWORD") as String?)?.trim().orEmpty() }
val keyAliasValue = System.getenv("BILIDROP_KEY_ALIAS")?.trim().orEmpty()
    .ifEmpty { (project.findProperty("BILIDROP_KEY_ALIAS") as String?)?.trim().orEmpty() }
val keyPasswordValue = System.getenv("BILIDROP_KEY_PASSWORD")?.trim().orEmpty()
    .ifEmpty { (project.findProperty("BILIDROP_KEY_PASSWORD") as String?)?.trim().orEmpty() }
val requireReleaseSigning = System.getenv("BILIDROP_REQUIRE_RELEASE_SIGNING")
    ?.equals("true", ignoreCase = true) == true
val hasReleaseSigning = keystorePath.isNotEmpty() &&
    keystorePassword.isNotEmpty() &&
    keyAliasValue.isNotEmpty() &&
    keyPasswordValue.isNotEmpty()

if (requireReleaseSigning && !hasReleaseSigning) {
    throw GradleException("BILIDROP_REQUIRE_RELEASE_SIGNING=true but release keystore credentials are incomplete.")
}

android {
    namespace = "org.bilidrop.companion"
    compileSdk = 34

    defaultConfig {
        applicationId = "org.bilidrop.companion"
        minSdk = 26
        targetSdk = 34
        versionCode = 4
        versionName = "1.0.3"
        val defaultServer = (project.findProperty("BILIDROP_DEFAULT_SERVER") as String?)?.trim().orEmpty()
        buildConfigField("String", "DEFAULT_SERVER_URL", "\"$defaultServer\"")
    }

    buildFeatures {
        buildConfig = true
    }

    signingConfigs {
        if (hasReleaseSigning) {
            create("release") {
                storeFile = file(keystorePath)
                storePassword = keystorePassword
                keyAlias = keyAliasValue
                keyPassword = keyPasswordValue
                enableV1Signing = true
                enableV2Signing = true
                enableV3Signing = true
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
            signingConfig = if (hasReleaseSigning) {
                signingConfigs.getByName("release")
            } else {
                // Local dev fallback only; official CI release builds enforce BILIDROP_REQUIRE_RELEASE_SIGNING=true.
                signingConfigs.getByName("debug")
            }
        }
        debug {
            isMinifyEnabled = false
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.appcompat:appcompat:1.7.0")
}
