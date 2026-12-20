# Default AAudio in Firefox 162.0

On the Edge 70 (XT2601-2 RETEU, Android 17 A171WRH.35-24), reset `media.cubeb.backend`, force-stop Firefox and reopen it. Use the built-in speaker. The first WAV is the control. If the app UID is already on the fast path it may take a restart of the phone to get the deep-buffer baseline.

1. Play the one-minute Plain audio WAV on [Firefox Audio Check](https://firefox-audio-check.vercel.app/#test-heading).
2. Open [trigger.html](trigger.html) as a web page in the same browser. For example, serve this directory with `python3 -m http.server 8000` on a development machine and navigate to its address from the phone. Tap the button once. The page resumes a 24 kHz AudioContext with no source connected and closes it after 1.75 seconds. Wait for “now closed”.
3. Play the same Plain audio WAV again. Capture `adb shell dumpsys media.audio_flinger` during each WAV and `adb shell dumpsys media.metrics` after playback. Look for the active Firefox UID on the speaker output and match the port ID to `audio.track.<port>`.

## Same phone, same process, same original DEEP_BUFFER request

| WAV | Android output | AAudio performance mode | Capacity / burst in frames | Underruns at stop |
| --- | --- | --- | ---: | ---: |
| First, port 312 | DEEP_BUFFER | POWER_SAVING | 5,772 / 1,924 | 0 |
| Second, port 316 | FAST and RAW | LOW_LATENCY | 144 / 144 | 99 |

The listener heard the usual crackling during the second run. Android recorded a capacity of one burst at open. The final active size was also 144 frames. At 48 kHz that gives the track 3 ms of audio.

While Firefox created the Web Audio stream, it opened two 48 kHz FAST and RAW tracks with no recorded start (ports 313 and 314), then a 24 kHz track that received RAW only (port 315). All three were separate from the two WAVs. This sequence is sufficient on the tested phone. It does not isolate which intermediate open first triggered the UID rule. [AudioFlinger and media.metrics excerpts](firefox-162-audioflinger.txt) · [Mozilla's request](https://bugzilla.mozilla.org/show_bug.cgi?id=2094669#c8)
