# AAudio output allocation check

This standalone ARM64 Android 9+ app measures which buffers AAudio allocates before playback. It uses the ordinary app package `org.example.edge70.aaudioprobe`, requests no permissions or audio focus, and never starts a stream or submits audio. The callback counts unexpected invocations and immediately returns STOP. It records allocations, not sound quality, underruns, or Firefox’s internal state.

## What changed at stream open

Both phones ran the same app. The media request is 48 kHz, stereo, float PCM, shared, POWER_SAVING. The intervening low-latency stream uses a data callback with default rate and channel count. No stream was started.

| Media trial | Edge 70 Android 17 | HONOR REA-NX9 Android 15 |
|---|---|---|
| Before the low-latency open | POWER_SAVING, 5,772 | POWER_SAVING, 3,844 |
| Same request afterward | LOW_LATENCY, 144 | POWER_SAVING, 3,844 |
| Same request with builder capacity 4,800 | LOW_LATENCY, 4,800 | POWER_SAVING, 4,800 |

The units are frames of capacity. On the Edge 70, `AAudioStream_setBufferSizeInFrames` after open returned 144 for requests of 288 and 4,800 on the redirected 144-frame stream. With `AAudioStreamBuilder_setBufferCapacityInFrames(builder, 4800)` before open, the stream started with size and capacity 4,800. The same two size calls then returned 288 and 4,800. The service still granted FAST and RAW. A second run on that UID began with the small grant and reproduced the capacity result.

For a Firefox mitigation, this supports testing a capacity request before open and keeping the larger active size when the original intent was power saving. Playback quality with that change is untested. The phones differ in both hardware and Android version.

[Edge 70 first run](observations/edge-70-1.json) · [Edge 70 repeat](observations/edge-70-2.json) · [HONOR control](observations/honor-rea-nx9.json) · [Firefox profile log excerpts](../firefox/profile-setup.txt)

## Collect

Install the APK once. For a previously unused package, the first run samples its first audio stream before the low-latency open. Android assigns the UID. Uninstalling/reinstalling can reuse a UID, and clearing the app’s data resets its run counter. Record whether the package was already installed when interpreting the first stage.

```sh
adb install out/edge70-aaudio-probe.apk
python3 run.py > result.json
```

The helper waits for the specific run it started. Add `-s SERIAL` to select a device. A run with errors still prints any collected data. To collect without Python, tap **Run allocation check** and wait for the completion message, then run:

```sh
adb exec-out run-as org.example.edge70.aaudioprobe cat files/result.json > result.json
```

The report contains the device model, OS build display, numeric app UID, timestamps and audio stream properties. It contains no playback, microphone data, serial number, other app names or system logs.

## What the stages measure

1. **beforePrime** opens a callback-based POWER_SAVING output stream, media usage, 48 kHz, stereo, float PCM, with default capacity.
2. **lowLatencyPrime** opens and closes a LOW_LATENCY stream with a callback and every other builder field at its default, matching the configuration in cubeb’s AAudio `init_dummy_stream`. No size setter is called in this stage.
3. **afterPrime** repeats the first builder configuration under the same UID. This is a within-run comparison, not proof of a specific vendor policy.
4. **explicitCapacity** requests 4,800 frames from the builder when opening the same media configuration.

Each stream is closed before the next opens. The three media stages read the initial effective buffer size, request two bursts, and then request 4,800 frames on that same stream. Each setter records the size before the call, the signed return value, and the read-back size. AAudio may clamp the effective size to the opened capacity. A negative setter result is an AAudio error. The explicit-capacity stage tests the separate builder-time allocation control. At 48 kHz, 4,800 frames are 100 ms. Results use AAudio numeric constants (performance mode 10 = NONE, 11 = POWER_SAVING, 12 = LOW_LATENCY; stream state 2 = OPEN; format 2 = PCM_FLOAT). A null requested field means no builder setter was invoked.

## Build

On Linux x86-64, install JDK 17, zip, Android SDK Platform 35, Build Tools 35.0.1 and NDK r27d. Set `ANDROID_SDK_ROOT`, then run `./build.sh`. The script builds and signs `out/edge70-aaudio-probe.apk`, checks its signature and 16 KiB ZIP alignment, and creates a local diagnostic signing key outside the source tree. Override `ANDROID_NDK_HOME`, `ANDROID_BUILD_TOOLS`, `ANDROID_JAR`, or `REPRO_KEYSTORE` as needed. The keystore alias is `diagnostic`; the development password defaults to `android` and can be set with `REPRO_STOREPASS`.
