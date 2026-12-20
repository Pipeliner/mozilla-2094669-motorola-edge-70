package org.mozilla.audiocreate;

import android.app.Activity;
import android.content.Intent;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.Process;
import android.os.SystemClock;
import android.util.AtomicFile;
import android.util.Log;
import android.view.WindowManager;
import android.widget.TextView;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.nio.charset.StandardCharsets;

// A shell-only entry point. All native calls and status transitions run on the main thread.
public final class ProbeActivity extends Activity {
    static { System.loadLibrary("openslcreate"); }
    private static native String openPlayer(boolean fast, int slots, int sampleRateHz);
    private static native int[] snapshot();
    private static native void releasePlayer();

    private final Handler timer = new Handler(Looper.getMainLooper());
    private final Runnable expiry = () -> release("timeout");
    private String token, mode;
    private int slots, sampleRateHz;
    private long openedNs, readyNs;
    private boolean holding;
    private TextView label;

    @Override public void onCreate(Bundle saved) {
        super.onCreate(saved);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE);
        label = new TextView(this);
        label.setText("OpenSL allocation probe");
        setContentView(label);
        handle(getIntent());
    }
    @Override protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handle(intent);
    }
    @Override protected void onDestroy() {
        if (holding) release("activity_destroyed");
        super.onDestroy();
    }

    private void handle(Intent intent) {
        if (intent == null) return;
        String requestedToken = intent.getStringExtra("token");
        if (requestedToken == null || !requestedToken.matches("[A-Za-z0-9_-]{1,64}")) {
            if (!holding) finish();
            return;
        }
        String action = intent.getAction();
        if ("org.mozilla.audiocreate.RELEASE".equals(action)) {
            if (holding && requestedToken.equals(token)) release("requested");
            if (!holding) finish();
            return;
        }
        if (!"org.mozilla.audiocreate.OPEN".equals(action) || holding) {
            if (!holding) finish();
            return;
        }
        mode = intent.getStringExtra("mode");
        slots = intent.getIntExtra("slots", 0);
        sampleRateHz = intent.getIntExtra("rate_hz", 48000);
        int durationMs = intent.getIntExtra("hold_ms", 30000);
        token = requestedToken;
        openedNs = SystemClock.elapsedRealtimeNanos();
        readyNs = 0;
        if (!("deep".equals(mode) || "fast".equals(mode)) || (slots != 2 && slots != 4)
                || (sampleRateHz != 24000 && sampleRateHz != 48000)
                || durationMs < 1000 || durationMs > 60000) {
            publish("error", "invalid_parameters", null, null);
            finish();
            return;
        }

        String error = openPlayer("fast".equals(mode), slots, sampleRateHz);
        if (error != null) {
            publish("error", error, snapshot(), null);
            finish();
            return;
        }
        holding = true;
        int[] opened = snapshot();
        if (!idle(opened)) {
            releasePlayer();
            holding = false;
            publish("error", "unexpected_player_state", opened, snapshot());
            finish();
            return;
        }
        readyNs = SystemClock.elapsedRealtimeNanos();
        label.setText("Inspecting an inactive OpenSL track");
        publish("ready", null, opened, null);
        timer.postDelayed(expiry, durationMs);
    }

    // SL_PLAYSTATE_STOPPED = 1. The native API returns -1 for unavailable queries.
    private boolean idle(int[] values) {
        return values[3] == 0 && values[4] == 0 && values[5] == 1;
    }

    private void release(String reason) {
        timer.removeCallbacks(expiry);
        if (!holding) return;
        int[] before = snapshot();
        releasePlayer();
        holding = false;
        int[] after = snapshot();
        boolean complete = idle(before) && after[2] == 1 && after[3] == 0;
        publish(complete ? "released" : "error", complete ? reason : "unexpected_release_state", before, after);
        if (!isFinishing()) finish();
    }

    private static JSONObject counters(int[] values) throws JSONException {
        if (values == null) return null;
        JSONObject result = new JSONObject();
        String[] keys = {"playerCreates", "playerRealizes", "playerDestroys", "queueCallbacks",
                "queuedBuffers", "playState", "openSLReportedMode"};
        for (int i = 0; i < keys.length; i++) result.put(keys[i], values[i]);
        return result;
    }

    private void publish(String state, String reason, int[] before, int[] after) {
        AtomicFile file = new AtomicFile(new File(getFilesDir(), "probe.json"));
        FileOutputStream stream = null;
        try {
            JSONObject report = new JSONObject();
            report.put("schemaVersion", 1);
            report.put("token", token);
            report.put("state", state);
            report.put("reason", reason);
            report.put("pid", Process.myPid());
            report.put("uid", Process.myUid());
            report.put("requestedMode", mode);
            report.put("slots", slots);
            report.put("sampleRateHz", sampleRateHz);
            report.put("channels", 2);
            report.put("pcm", "float32");
            report.put("openedElapsedNs", openedNs);
            report.put("readyElapsedNs", readyNs);
            report.put("observedElapsedNs", SystemClock.elapsedRealtimeNanos());
            report.put("wallTimeMs", System.currentTimeMillis());
            report.put("native", counters(before));
            report.put("afterRelease", counters(after));
            stream = file.startWrite();
            stream.write(report.toString().getBytes(StandardCharsets.UTF_8));
            file.finishWrite(stream);
        } catch (Exception ex) {
            if (stream != null) file.failWrite(stream);
            Log.e("OpenSLCreate", "Could not publish probe status", ex);
        }
    }
}
