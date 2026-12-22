#!/bin/sh
# Builds the APK with the SDK tools directly, so there is no Gradle to match to a JDK.
set -eu

# The Google Play build leaves out the GitHub releases link; everything else is the same.
PLAY=false
TEST_ONLY=false
case "${1:-}" in
    "") ;;
    --play) PLAY=true ;;
    --test) TEST_ONLY=true ;;
    *) echo "usage: ./build.sh [--play|--test]" >&2; exit 1 ;;
esac
[ "$#" -le 1 ] || { echo "usage: ./build.sh [--play|--test]" >&2; exit 1; }

cd "$(dirname "$0")/android"

# d8 crashes on newer JDKs (seen on 27), so this must point at Java 17.
export JAVA_HOME=${JAVA_HOME:-/usr/lib/jvm/java-17-temurin}
export PATH="$JAVA_HOME/bin:$PATH"

# Drops the APK tools and build/ wipe for --test so CI can run unit tests without the Android SDK.
if [ "$TEST_ONLY" = true ]; then
    rm -rf build/test
    mkdir -p build/test
else
    rm -rf build
    mkdir -p build/classes build/test build/gen/io/github/multex/musubi
fi
javac -d build/test ButtonMap.java AudioBuffer.java Deadzone.java PlayerSlots.java Updater.java PhoneLog.java test/ButtonMapTest.java test/AudioBufferTest.java test/DeadzoneTest.java test/PlayerSlotsTest.java test/UpdaterTest.java test/PhoneLogTest.java
java -ea -cp build/test io.github.multex.musubi.ButtonMapTest
java -ea -cp build/test io.github.multex.musubi.AudioBufferTest
java -ea -cp build/test io.github.multex.musubi.DeadzoneTest
java -ea -cp build/test io.github.multex.musubi.PlayerSlotsTest
java -ea -cp build/test io.github.multex.musubi.UpdaterTest
java -ea -cp build/test io.github.multex.musubi.PhoneLogTest
[ "$TEST_ONLY" = true ] && exit 0

SDK=${ANDROID_HOME:-$HOME/Android/Sdk}
TOOLS=$SDK/build-tools/34.0.0
JAR=$SDK/platforms/android-28/android.jar

if [ "$PLAY" = true ]; then
    PLAY_STORE=true
    RELEASES_URL=""
    APK=musubi-play.apk
else
    PLAY_STORE=false
    RELEASES_URL="https://github.com/Multex/musubi/releases/latest"
    APK=musubi.apk
fi
cat > build/gen/io/github/multex/musubi/BuildConfig.java <<CONFIG
package io.github.multex.musubi;

final class BuildConfig {
    static final boolean PLAY_STORE = $PLAY_STORE;
    static final String RELEASES_URL = "$RELEASES_URL";

    private BuildConfig() {}
}
CONFIG
javac -source 8 -target 8 -Xlint:-options -cp "$JAR" -d build/classes build/gen/io/github/multex/musubi/BuildConfig.java ./*.java
"$TOOLS/d8" --lib "$JAR" --min-api 21 --output build build/classes/io/github/multex/musubi/*.class
"$TOOLS/aapt2" compile --dir res -o build/res.zip
"$TOOLS/aapt2" link -I "$JAR" --manifest AndroidManifest.xml \
    --min-sdk-version 21 --target-sdk-version 28 -o build/unsigned.apk build/res.zip
(cd build && "$TOOLS/aapt" add unsigned.apk classes.dex >/dev/null)
"$TOOLS/zipalign" -f 4 build/unsigned.apk build/aligned.apk

# Kept outside build/ because Android refuses updates signed with a different key.
[ -f debug.keystore ] || keytool -genkeypair -keystore debug.keystore -storepass android \
    -alias debug -keyalg RSA -keysize 2048 -validity 10000 -dname "CN=Musubi"
"$TOOLS/apksigner" sign --ks debug.keystore --ks-pass pass:android --out "build/$APK" build/aligned.apk
echo "android/build/$APK"
