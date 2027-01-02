// Voice Notes 안드로이드 앱(시험판). release가 올리는 앱이고, ci는 에뮬레이터 시험에만 쓴다:
// 시험용 인증서를 믿고, 에뮬레이터의 0뿐인 마이크 대신 정해진 잡음을 넣는다. 그 코드는 release에 들어가지 않는다
plugins { id("com.android.application") }

android {
    namespace = "app.voicenotes.rectest"
    compileSdk = 37      // okhttp가 요구한다. 휴대폰에서의 동작을 정하는 targetSdk는 36 그대로
    testBuildType = "ci"
    defaultConfig {
        applicationId = "app.voicenotes.phone"
        minSdk = 29
        targetSdk = 36
        versionCode = (findProperty("vc") as String?)?.toInt() ?: 12      // 릴리스 이름 android-test-N의 N. vc는 업데이트 시험에만 쓴다
        versionName = "test-$versionCode"
    }
    buildTypes {
        // 올릴 때는 빌드한 뒤 정해진 열쇠로 다시 서명한다 (android.yml의 Sign). 저장한 로그인을 USB로 꺼내 볼 수 없게 debuggable은 끈다
        getByName("release") { signingConfig = signingConfigs.getByName("debug") }
        create("ci") { initWith(getByName("debug")) ; matchingFallbacks += "release" }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    packaging { resources.excludes += setOf("META-INF/*.version", "META-INF/versions/9/OSGI-INF/**", "okhttp3/internal/publicsuffix/NOTICE") }
    lint {
        abortOnError = true
        checkReleaseBuilds = false      // lintRelease를 따로 부른다
        disable += setOf("GradleDependency", "NewerVersionAvailable", "AndroidGradlePluginVersion", "OldTargetApi", "HardcodedText", "SetTextI18n")  // 한국어로만 쓴다
    }
}
androidComponents { beforeVariants(selector().withBuildType("debug")) { it.enable = false } }

dependencies {
    implementation("com.squareup.okhttp3:okhttp:5.5.1")                                  // WebSocket (Android에는 없다)
    implementation("com.google.android.gms:play-services-code-scanner:16.1.0")          // 카메라 권한 없이 QR 찍기
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.json:json:20261213")
}
