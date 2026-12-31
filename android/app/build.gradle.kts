// 화면을 끄고 녹음이 되는지만 보는 시험용 앱. 앱에 들어가는 외부 라이브러리는 없다 (junit은 시험에만)
plugins { id("com.android.application") }

android {
    namespace = "app.voicenotes.rectest"
    compileSdk = 36
    defaultConfig {
        applicationId = "app.voicenotes.rectest"
        minSdk = 29
        targetSdk = 36
        versionCode = 1
        versionName = "test-1"
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    lint {
        abortOnError = true
        disable += setOf("GradleDependency", "AndroidGradlePluginVersion", "OldTargetApi", "HardcodedText", "SetTextI18n")  // 한국어로만 쓴다
    }
}

dependencies { testImplementation("junit:junit:4.13.2") }
