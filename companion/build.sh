#!/bin/sh
# Compila la app acompanante sin Gradle, solo con las herramientas del SDK de Android.
#   ANDROID_HOME=~/Android/Sdk ./build.sh      -> build/xbox-bridge.apk
set -e
cd "$(dirname "$0")"
SDK=${ANDROID_HOME:-$HOME/Android/Sdk}
BT=$(ls -d "$SDK"/build-tools/* | sort -V | tail -1)
JAR=$(ls -d "$SDK"/platforms/android-* | sort -V | tail -1)/android.jar
KS=${KEYSTORE:-$HOME/.android/xbox-bridge.keystore}
rm -rf build && mkdir -p build/classes build/dex
if [ ! -f "$KS" ]; then
    mkdir -p "$(dirname "$KS")"
    keytool -genkeypair -keystore "$KS" -storepass android -keypass android -alias bridge \
        -keyalg RSA -keysize 2048 -validity 10000 -dname "CN=Xbox Bridge" >/dev/null
fi
"$BT/aapt2" compile --dir res -o build/res.zip
"$BT/aapt2" link -o build/base.apk -I "$JAR" --manifest AndroidManifest.xml \
    --min-sdk-version 31 --target-sdk-version 35 build/res.zip
javac --release 17 -Xlint:-options -classpath "$JAR" -d build/classes $(find src -name '*.java')
"$BT/d8" --release --min-api 31 --lib "$JAR" --output build/dex $(find build/classes -name '*.class')
(cd build/dex && zip -q ../base.apk classes.dex)
"$BT/zipalign" -f 4 build/base.apk build/aligned.apk
"$BT/apksigner" sign --ks "$KS" --ks-pass pass:android --out build/xbox-bridge.apk build/aligned.apk
echo "OK: $(pwd)/build/xbox-bridge.apk"
