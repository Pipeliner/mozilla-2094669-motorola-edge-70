#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "$0")" && pwd)
src="$root/probe"
out="${OUTPUT_DIR:-$root/out}"
sdk=${ANDROID_SDK_ROOT:?Set ANDROID_SDK_ROOT}
ndk=${ANDROID_NDK_HOME:-"$sdk/ndk/27.3.13750724"}
bt=${ANDROID_BUILD_TOOLS:-"$sdk/build-tools/35.0.1"}
platform=${ANDROID_JAR:-"$sdk/platforms/android-35/android.jar"}
jdk=${JAVA_HOME:?Set JAVA_HOME}/bin
llvm="$ndk/toolchains/llvm/prebuilt/linux-x86_64/bin"
export PATH="$jdk:$PATH"
pkg=org.mozilla.audiocreate.rates
filename=opensl-allocation-rates.apk
mkdir -p "$out"
out=$(cd "$out" && pwd)
stage=$(mktemp -d "$out/.create-only-XXXXXXXX")
trap 'rm -rf "$stage"' EXIT
mkdir -p "$stage/classes" "$stage/dex" "$stage/payload/lib/arm64-v8a"
so="$stage/payload/lib/arm64-v8a/libopenslcreate.so"
"$llvm/aarch64-linux-android26-clang" -std=c11 -O2 -mno-outline-atomics -Werror -Wall -fPIC -fvisibility=hidden -shared \
    -Wl,-z,defs,-z,relro,-z,now,-z,max-page-size=16384,--build-id \
    -o "$so" "$src/probe.c" -lOpenSLES
"$jdk/javac" -encoding UTF-8 -source 8 -target 8 -bootclasspath "$platform:$bt/core-lambda-stubs.jar" \
    -d "$stage/classes" "$src/ProbeActivity.java"
"$bt/d8" --release --min-api 26 --lib "$platform" --output "$stage/dex" "$stage"/classes/org/mozilla/audiocreate/*.class
"$bt/aapt2" link -I "$platform" --manifest "$src/AndroidManifest.xml" -o "$stage/unsigned.apk"
cp "$stage/dex/classes.dex" "$stage/payload/"
(cd "$stage/payload" && zip -qX0 "$stage/unsigned.apk" lib/arm64-v8a/libopenslcreate.so && zip -qX "$stage/unsigned.apk" classes.dex)
"$bt/zipalign" -P 16 -f 4 "$stage/unsigned.apk" "$stage/aligned.apk"
keystore=${REPRO_KEYSTORE:-"$out/signing/debug.p12"}
if [[ ! -f "$keystore" ]]; then
    mkdir -p "$(dirname "$keystore")"
    keydir=$(mktemp -d "$(dirname "$keystore")/.create-signing-XXXXXXXX")
    (umask 077; "$jdk/keytool" -genkeypair -noprompt -storetype PKCS12 -keystore "$keydir/key.p12" \
        -alias diagnostic -storepass android -keypass android -keyalg RSA -keysize 3072 -validity 3650 \
        -dname 'CN=OpenSL Allocation Diagnostic')
    ln "$keydir/key.p12" "$keystore" || test -f "$keystore"
    rm -rf "$keydir"
fi
"$bt/apksigner" sign --ks "$keystore" --ks-key-alias diagnostic --ks-pass pass:android \
    --v4-signing-enabled false --out "$stage/signed.apk" "$stage/aligned.apk"
"$bt/apksigner" verify "$stage/signed.apk"
"$bt/zipalign" -P 16 -c 4 "$stage/signed.apk"
python3 "$src/verify.py" "$stage/signed.apk" "$llvm/llvm-readelf" "$src/probe.c"
"$bt/aapt2" dump badging "$stage/signed.apk" > "$stage/badging.txt"
grep -Fq "package: name='$pkg' " "$stage/badging.txt"
mv "$stage/signed.apk" "$out/$filename"
(cd "$out" && sha256sum "$filename" > SHA256SUMS)
echo "Built $out/$filename"
