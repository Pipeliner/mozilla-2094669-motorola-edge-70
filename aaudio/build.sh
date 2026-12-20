#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
sdk=${ANDROID_SDK_ROOT:-${ANDROID_HOME:?Set ANDROID_SDK_ROOT or ANDROID_HOME}}
ndk=${ANDROID_NDK_HOME:-$sdk/ndk/27.3.13750724}
bt=${ANDROID_BUILD_TOOLS:-$sdk/build-tools/35.0.1}
jar=${ANDROID_JAR:-$sdk/platforms/android-35/android.jar}
cc="$ndk/toolchains/llvm/prebuilt/linux-x86_64/bin/aarch64-linux-android28-clang"
key=${REPRO_KEYSTORE:-${XDG_DATA_HOME:-$HOME/.local/share}/edge70-aaudio-probe/diagnostic.p12}
password=${REPRO_STOREPASS:-android}
dir=$(mktemp -d)
trap 'rm -rf "$dir"' EXIT
mkdir -p "$dir/dex" "$dir/classes" "$dir/lib/arm64-v8a" out
"$cc" -std=c11 -Wall -Wextra -Werror -fPIC -shared -Os -Wl,-z,max-page-size=16384,-z,defs,-soname,liballocation.so native/probe.c -laaudio -o "$dir/lib/arm64-v8a/liballocation.so"
"${JAVAC:-javac}" -source 8 -target 8 -encoding UTF-8 -bootclasspath "$jar:$bt/core-lambda-stubs.jar" -d "$dir/classes" src/org/example/edge70/aaudioprobe/*.java
"$bt/d8" --min-api 28 --lib "$jar" --output "$dir/dex" "$dir"/classes/org/example/edge70/aaudioprobe/*.class
"$bt/aapt2" link -I "$jar" --manifest AndroidManifest.xml -o "$dir/app.apk"
(cd "$dir" && zip -q -0 app.apk lib/arm64-v8a/liballocation.so)
(cd "$dir/dex" && zip -q "$dir/app.apk" classes.dex)
"$bt/zipalign" -P 16 -f 4 "$dir/app.apk" "$dir/aligned.apk"
if [[ ! -e "$key" ]]; then
  mkdir -p "$(dirname "$key")"
  (umask 077; "${KEYTOOL:-keytool}" -genkeypair -noprompt -storetype PKCS12 -keystore "$key" -alias diagnostic -storepass "$password" -keyalg RSA -keysize 2048 -validity 3650 -dname 'CN=Local AAudio Allocation Diagnostic')
fi
export REPRO_STOREPASS="$password"
"$bt/apksigner" sign --ks "$key" --ks-key-alias diagnostic --ks-pass env:REPRO_STOREPASS --v4-signing-enabled false --out "$dir/final.apk" "$dir/aligned.apk"
"$bt/apksigner" verify --verbose "$dir/final.apk"
"$bt/zipalign" -c -P 16 4 "$dir/final.apk"
mv "$dir/final.apk" out/edge70-aaudio-probe.apk
