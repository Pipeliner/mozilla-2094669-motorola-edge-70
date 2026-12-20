# Android speaker track allocation on the Motorola Edge 70

**For Firefox maintainers** · [Reproduce the Web Audio trigger in Firefox](firefox/README.md) · [AudioFlinger and AAudio records](firefox/firefox-162-audioflinger.txt) · [Motorola thread](https://forums.lenovo.com/t5/motorola-edge-70/Edge-70-Android-17-Firefox-speaker-audio-crackles-after-an-earlier-low-latency-request/m-p/10057073)

The same 60-second WAV in Firefox 162.0 went from zero to 99 underruns after a silent Web Audio context. Android reported a capacity of just 144 frames at stream open. The browser test uses the default AAudio backend. The standalone test below isolates the allocation change using a different Android audio API.

**AAudio capacity experiment** · [Native probe and two-phone comparison](aaudio/README.md) · [Firefox profiler setup messages](firefox/profile-setup.txt)

On the affected Edge 70, asking for 4,800 frames at stream creation yielded 4,800 frames. Asking for that size after opening the 144-frame stream returned 144. This is a silent allocation test of the mitigation proposed in [Mozilla comment 8](https://bugzilla.mozilla.org/show_bug.cgi?id=2094669#c8).

## Standalone OpenSL ES test

This probe opens three OpenSL ES output players under one Android app UID. The first and third request identical 48 kHz deep-buffer tracks. The middle player makes a 24 kHz low-latency request. All three players stay stopped with empty queues. Comparing the two deep-buffer grants tests whether the earlier request affects a later track. [Firefox bug 2094669, comment 6](https://bugzilla.mozilla.org/show_bug.cgi?id=2094669#c6)

## Build

Use Linux x86-64 with JDK 17, Python 3.8 or newer, Bash, Info-ZIP and the Android SDK. The build uses SDK Platform 35, Build Tools 35.0.1 and NDK 27.3.13750724. If the Android SDK command-line tools are installed, the required SDK packages are:

```sh
sdkmanager "platforms;android-35" "build-tools;35.0.1" "ndk;27.3.13750724" "platform-tools"
```

Set `JAVA_HOME` to your JDK and `ANDROID_SDK_ROOT` to your SDK, then run:

```sh
./build.sh
```

The build produces a locally signed ARM64 APK and a SHA-256 manifest in `out/`. It verifies the Android manifest, packaged files, signing, alignment and native library. It also checks the native OpenSL method calls against an allowlist. The test app targets SDK 35 and requires at least API 26. The measurements below used Android 17.

## Run

Connect an authorized Edge 70 over USB with the built-in speaker selected and other playback paused. Make Android Platform Tools available to the runner:

```sh
python3 repro.py --adb "$ANDROID_SDK_ROOT/platform-tools/adb"
```

The runner installs the diagnostic package, performs the three opens, writes `edge70-silent-*/run.json`, and removes the package it installed. An existing `org.mozilla.audiocreate.rates` installation causes it to stop before installation. Pass `--serial DEVICE` to select one device. The native player records its OpenSL state, the queue depth and the callback count. The host matches the Android track records to the test app and checks that each track was destroyed without a recorded start.

The measured sequence on an Edge 70 XT2601-2 (RETEU), Android 17 build `A171WRH.35-24`, was:

| Sample rate | Requested flags | Returned flags | Allocated frames |
| --- | --- | --- | ---: |
| 48 kHz | DEEP_BUFFER | DEEP_BUFFER | 5,772 |
| 24 kHz | FAST + RAW | RAW | 872 |
| 48 kHz | DEEP_BUFFER | FAST + RAW | 144 |

Use the **first allocation as the baseline**. A UID that already triggered the handset's policy can receive FAST + RAW on the first open. Android may reuse a numeric UID after an uninstall. A run with both deep requests already on the fast path cannot demonstrate the transition. The probe measures allocation and records no listening result.

To summarize an existing full report offline:

```sh
python3 repro.py --report path/to/run.json
```

## Verify the tooling

```sh
python3 -m unittest discover -s usb/tests
python3 probe/test_verify.py out/opensl-allocation-rates.apk \
  "$ANDROID_SDK_ROOT/ndk/27.3.13750724/toolchains/llvm/prebuilt/linux-x86_64/bin/llvm-readelf"
```

The Android source is in `probe/`, and the host-side collectors and parser tests are in `usb/`. The probe follows the media player configuration in Mozilla's cubeb OpenSL backend through player realization. The Android OpenSL implementation then creates the underlying AudioTrack. [Mozilla cubeb OpenSL setup](https://github.com/mozilla-firefox/firefox/blob/15042d44470615be4729b468fbdcae5538e03e97/media/libcubeb/src/cubeb_opensl.cpp#L1370-L1412) · [Android OpenSL implementation](https://android.googlesource.com/platform/frameworks/wilhelm/+/cbc8f246cd0c18d3c286ab39620846badd0676fb/src/android/AudioPlayer_to_android.cpp#1578)
