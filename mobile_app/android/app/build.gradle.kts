plugins {
    id("com.android.application")
    // The Flutter Gradle Plugin must be applied after the Android and Kotlin Gradle plugins.
    id("dev.flutter.flutter-gradle-plugin")
}

android {
    namespace = "com.huitong.edge"
    compileSdk = flutter.compileSdkVersion
    ndkVersion = flutter.ndkVersion

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    defaultConfig {
        // TODO: Specify your own unique Application ID (https://developer.android.com/studio/build/application-id.html).
        applicationId = "com.huitong.edge"
        // You can update the following values to match your application needs.
        // For more information, see: https://flutter.dev/to/review-gradle-config.
        minSdk = 26
        targetSdk = flutter.targetSdkVersion
        // Uses the version code from pubspec.yaml. When using split APKs, 1000 * ABI_VERSION
        // is added automatically by Flutter. (https://developer.android.com/studio/build/configure-apk-splits#configure-APK-versions)
        // You can force using the value of versionCode by specifying the `-P force-version-code-ignoring-abi=true`
        // flag during build.
        versionCode = flutter.versionCode
        versionName = flutter.versionName

    }

    // AGP 9 起 `ndk.abiFilters` 不再影响依赖 AAR 里的 .so 打包，改用 packaging 过滤。
    // ONNX Runtime 的 AAR 带 arm64-v8a / armeabi-v7a / x86_64 三份，光这一个库就 107 MB；
    // 真机演示只要 arm64，排除另外两份可以把安装包砍掉一半以上。
    packaging {
        jniLibs {
            excludes += listOf("lib/armeabi-v7a/**", "lib/x86_64/**")
        }
    }

    buildTypes {
        release {
            // 内部分发沿用 debug 签名：可以让 `flutter run --release` 直接跑，
            // 也免去每次构建都要输 keystore 口令。上架前必须换成自有密钥。
            signingConfig = signingConfigs.getByName("debug")

            // AGP 9 默认给 release 打开 R8，而 onnxruntime 的 JNI 层在
            // session.run() 里用 GetMethodID 反射取 OnnxTensor 的方法，
            // 混淆后 java_class 为 null，直接 SIGABRT（JNI DETECTED ERROR）。
            // 端侧推理是性能与体积的主要矛盾，不靠混淆省那几个 MB。
            isMinifyEnabled = false
            isShrinkResources = false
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
    // 1.32.0 的 Java API：SessionOptions.addXnnpack(Map) 存在，
    // 但 addNnapi 只有无参/EnumSet 两个重载，Result.get(int) 直接返回 OnnxValue。
    implementation("com.microsoft.onnxruntime:onnxruntime-android:1.32.0")
}
