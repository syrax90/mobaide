import java.util.Properties

plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.android)
    alias(libs.plugins.kotlin.serialization)
    alias(libs.plugins.kotlin.compose)
    alias(libs.plugins.hilt.android)
    alias(libs.plugins.ksp)
}

// Firebase Analytics is configured by the git-ignored app/google-services.json.
// Debug and unit-test builds run without it (analytics inert, see
// AnalyticsSink); a release build without it would silently ship with no
// conversion measurement, so it is refused before anything compiles.
val googleServicesJson = file("google-services.json")
if (googleServicesJson.exists()) {
    apply(plugin = "com.google.gms.google-services")
}
gradle.taskGraph.whenReady {
    val releaseTaskPaths = setOf("${project.path}:bundleRelease", "${project.path}:assembleRelease")
    if (allTasks.any { it.path in releaseTaskPaths } && !googleServicesJson.exists()) {
        throw GradleException(
            "android/app/google-services.json is missing: release builds must ship Firebase " +
                "Analytics. Put it in android/app (deploy/prod/release_android.py copies it from the local key folder)."
        )
    }
}

// Google OAuth 2.0 Web Client ID is resolved at build time from (in priority order):
//   1. GOOGLE_WEB_CLIENT_ID environment variable (release script / CI)
//   2. android/local.properties key `GOOGLE_WEB_CLIENT_ID` (developer machines)
//   3. Empty string (runtime code detects this and surfaces a clear config error)
// It is intentionally never committed to VCS.
val googleWebClientId: String = run {
    val fromEnv = System.getenv("GOOGLE_WEB_CLIENT_ID")
    if (!fromEnv.isNullOrBlank()) return@run fromEnv
    val localPropsFile = rootProject.file("local.properties")
    if (localPropsFile.exists()) {
        val props = Properties().apply { localPropsFile.inputStream().use { load(it) } }
        props.getProperty("GOOGLE_WEB_CLIENT_ID", "").orEmpty()
    } else {
        ""
    }
}

// Central Server base URL is resolved at build time from (in priority order):
//   1. CENTRAL_SERVER_URL environment variable (release script / CI)
//   2. android/local.properties key `CENTRAL_SERVER_URL` (developer machines)
//   3. Production default.
val centralServerUrl: String = run {
    val fromEnv = System.getenv("CENTRAL_SERVER_URL")
    if (!fromEnv.isNullOrBlank()) return@run fromEnv
    val localPropsFile = rootProject.file("local.properties")
    if (localPropsFile.exists()) {
        val props = Properties().apply { localPropsFile.inputStream().use { load(it) } }
        val fromProps = props.getProperty("CENTRAL_SERVER_URL", "").orEmpty()
        if (fromProps.isNotBlank()) return@run fromProps
    }
    "https://api.mobaide.com"
}

// Privacy policy URL surfaced from RegisterScreen / LoginScreen / SettingsScreen
// via Custom Tabs. Resolved at build time in the same priority order as
// CENTRAL_SERVER_URL. Defaults to the canonical public URL declared in
// central_server/legal/privacy.md §13.
val privacyPolicyUrl: String = run {
    val fromEnv = System.getenv("PRIVACY_POLICY_URL")
    if (!fromEnv.isNullOrBlank()) return@run fromEnv
    val localPropsFile = rootProject.file("local.properties")
    if (localPropsFile.exists()) {
        val props = Properties().apply { localPropsFile.inputStream().use { load(it) } }
        val fromProps = props.getProperty("PRIVACY_POLICY_URL", "").orEmpty()
        if (fromProps.isNotBlank()) return@run fromProps
    }
    "https://mobaide.com/privacy.html"
}

// Help & Support destinations surfaced from the Support screen (reachable
// from Settings and Login). Resolved at build time in the same priority order
// as PRIVACY_POLICY_URL. SUPPORT_GITHUB_URL must point at a PUBLIC community
// repo — GitHub Discussions inherit repo visibility, so it must never be the
// source repo (`syrax90/mobaide`).
val supportGithubUrl: String = run {
    val fromEnv = System.getenv("SUPPORT_GITHUB_URL")
    if (!fromEnv.isNullOrBlank()) return@run fromEnv
    val localPropsFile = rootProject.file("local.properties")
    if (localPropsFile.exists()) {
        val props = Properties().apply { localPropsFile.inputStream().use { load(it) } }
        val fromProps = props.getProperty("SUPPORT_GITHUB_URL", "").orEmpty()
        if (fromProps.isNotBlank()) return@run fromProps
    }
    "https://github.com/syrax90/mobaide-community/discussions"
}

val supportEmail: String = run {
    val fromEnv = System.getenv("SUPPORT_EMAIL")
    if (!fromEnv.isNullOrBlank()) return@run fromEnv
    val localPropsFile = rootProject.file("local.properties")
    if (localPropsFile.exists()) {
        val props = Properties().apply { localPropsFile.inputStream().use { load(it) } }
        val fromProps = props.getProperty("SUPPORT_EMAIL", "").orEmpty()
        if (fromProps.isNotBlank()) return@run fromProps
    }
    "support@mobaide.com"
}

// Release signing config is resolved at build time from (in priority order):
//   1. Environment variables (release script / CI)
//   2. android/signing.properties (developer machines; git-ignored)
//   3. null — release variant falls back to debug signing for local-only builds
val releaseSigningProps: Properties? = run {
    val f = rootProject.file("signing.properties")
    if (f.exists()) {
        Properties().apply { f.inputStream().use { load(it) } }
    } else {
        null
    }
}

fun signingValue(envName: String, propName: String): String? {
    val fromEnv = System.getenv(envName)
    if (!fromEnv.isNullOrBlank()) return fromEnv
    val fromProps = releaseSigningProps?.getProperty(propName)
    return if (fromProps.isNullOrBlank()) null else fromProps
}

android {
    namespace = "com.mobaide.app"
    compileSdk = 36

    defaultConfig {
        applicationId = "com.mobaide.app"
        minSdk = 26
        targetSdk = 36

        // versionName is the single source of truth for the app version and
        // is bumped automatically by release-please via the `extra-files`
        // entry in release-please-config.json (the generic updater scans
        // for `x-release-please-version` on the same line and rewrites the
        // semver string in-place). versionCode is derived from versionName
        // so Play Store's monotonic-versionCode requirement is satisfied
        // without a second manual bump. Formula
        // `major*10000 + minor*100 + patch` gives 1.0.3 → 10003 — strictly
        // greater than the previously-shipped versionCode (3), so existing
        // Play uploads keep ascending.
        // A minor or major bump needs a `Release-As:` commit footer; see
        // docs/versioning-and-updates.md ("Cutting an Android minor or major").
        val appVersionName = "3.7.28" // x-release-please-version
        val appVersionParts = appVersionName.split(".").map { it.toInt() }
        versionCode = appVersionParts[0] * 10000 + appVersionParts[1] * 100 + appVersionParts[2]
        versionName = appVersionName

        buildConfigField("String", "CENTRAL_SERVER_URL", "\"$centralServerUrl\"")
        buildConfigField("String", "GOOGLE_WEB_CLIENT_ID", "\"$googleWebClientId\"")
        buildConfigField("String", "PRIVACY_POLICY_URL", "\"$privacyPolicyUrl\"")
        buildConfigField("String", "SUPPORT_GITHUB_URL", "\"$supportGithubUrl\"")
        buildConfigField("String", "SUPPORT_EMAIL", "\"$supportEmail\"")
        buildConfigField("int", "APP_PROTOCOL_VERSION", "9")
        buildConfigField("int", "MIN_SERVER_PROTOCOL_VERSION", "6")
    }

    signingConfigs {
        create("release") {
            val storeFilePath = signingValue("ANDROID_KEYSTORE_PATH", "storeFile")
            val storePassword = signingValue("ANDROID_KEYSTORE_PASSWORD", "storePassword")
            val keyAlias = signingValue("ANDROID_KEY_ALIAS", "keyAlias")
            val keyPassword = signingValue("ANDROID_KEY_PASSWORD", "keyPassword")
            if (storeFilePath != null && storePassword != null && keyAlias != null && keyPassword != null) {
                this.storeFile = rootProject.file(storeFilePath)
                this.storePassword = storePassword
                this.keyAlias = keyAlias
                this.keyPassword = keyPassword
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
            // Use the release config when fully configured; otherwise fall back
            // to debug so `assembleRelease` keeps working for local-only smoke
            // tests. deploy/prod/release_android.py always exports the env vars
            // and checks that the bundle carries the upload-key signature.
            val releaseConfig = signingConfigs.getByName("release")
            signingConfig = if (releaseConfig.storeFile != null) {
                releaseConfig
            } else {
                signingConfigs.getByName("debug")
            }
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    buildFeatures {
        compose = true
        buildConfig = true
    }

    testOptions {
        unitTests.isReturnDefaultValues = true
        unitTests.isIncludeAndroidResources = true
    }
}

dependencies {
    // Core
    implementation(libs.androidx.core.ktx)
    implementation(libs.kotlinx.coroutines.android)

    // Lifecycle
    implementation(libs.androidx.lifecycle.runtime.compose)
    implementation(libs.androidx.lifecycle.viewmodel.compose)
    implementation(libs.androidx.lifecycle.process)

    // Compose
    implementation(platform(libs.androidx.compose.bom))
    implementation(libs.androidx.compose.ui)
    implementation(libs.androidx.compose.ui.graphics)
    implementation(libs.androidx.compose.ui.tooling.preview)
    implementation(libs.androidx.compose.material3)
    implementation(libs.androidx.compose.material.icons.extended)
    implementation(libs.androidx.activity.compose)
    debugImplementation(libs.androidx.compose.ui.tooling)

    // Navigation
    implementation(libs.androidx.navigation.compose)

    // Hilt
    implementation(libs.hilt.android)
    ksp(libs.hilt.compiler)
    implementation(libs.hilt.navigation.compose)

    // Networking
    implementation(libs.okhttp)
    implementation(libs.kotlinx.serialization.json)

    // Security
    implementation(libs.androidx.security.crypto)
    // X25519 for the secure channel: the platform has it only from Android 13.
    implementation(libs.tink.android)

    // DataStore (last-used workspace / session persistence)
    implementation(libs.androidx.datastore.preferences)

    // Google Credential Manager (Sign-In with Google)
    implementation(libs.androidx.credentials)
    implementation(libs.androidx.credentials.play.services)
    implementation(libs.google.googleid)

    // Vendored Termux terminal renderer (Apache-2.0)
    implementation(project(":terminal-view"))

    // Drag-and-drop reordering in Compose LazyColumn (MIT, Calvin-LL/Reorderable)
    implementation(libs.reorderable)

    // Google Play in-app updates (flexible + immediate flows)
    implementation(libs.play.app.update.ktx)

    // Google Play in-app review card (the store rating prompt)
    implementation(libs.play.review.ktx)

    // Google Code Scanner. GMS-rendered scanner UI; no CAMERA
    // permission required — the GMS module hosts the camera in a
    // separate process and only returns the scanned barcode value.
    implementation(libs.play.services.code.scanner)

    // QR encoder (pure Java, no Android code): draws the device approval code.
    implementation(libs.zxing.core)

    // Chrome Custom Tabs — used to open the privacy policy from the
    // login/register/settings screens with a native in-app browser tab.
    implementation(libs.androidx.browser)

    // Firebase Analytics — the app-install conversion lane for Google Ads.
    implementation(platform(libs.firebase.bom))
    implementation(libs.firebase.analytics)

    // Unit testing
    testImplementation(libs.junit)
    testImplementation(libs.mockk)
    testImplementation(libs.kotlinx.coroutines.test)
    testImplementation(libs.turbine)

    // Compose UI testing in JVM via Robolectric. The Compose test artefacts
    // resolve via the existing Compose BOM declared in the main sourceSet.
    testImplementation(platform(libs.androidx.compose.bom))
    testImplementation(libs.androidx.compose.ui.test.junit4)
    testImplementation(libs.robolectric)
    debugImplementation(libs.androidx.compose.ui.test.manifest)
}
