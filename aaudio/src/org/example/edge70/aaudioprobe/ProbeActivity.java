package org.example.edge70.aaudioprobe;

import android.app.Activity;
import android.content.Intent;
import android.os.Build;
import android.os.Bundle;
import android.os.Process;
import android.os.SystemClock;
import android.util.AtomicFile;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;
import org.json.JSONArray;
import org.json.JSONObject;
import java.io.File;
import java.io.FileOutputStream;
import java.nio.charset.StandardCharsets;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicBoolean;

public final class ProbeActivity extends Activity {
    private static native String trial(int index);
    private static final AtomicBoolean busy = new AtomicBoolean();
    private static final String[] NAMES = {"beforePrime", "lowLatencyPrime", "afterPrime", "explicitCapacity"};
    private TextView status;

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        LinearLayout panel = new LinearLayout(this);
        panel.setOrientation(LinearLayout.VERTICAL);
        panel.setFitsSystemWindows(true);
        panel.setPadding(36, 60, 36, 24);
        status = new TextView(this);
        status.setText("Measure Android’s output buffers in four AAudio configurations. The test opens and closes streams without playing audio.");
        Button button = new Button(this);
        button.setText("Run allocation check");
        button.setOnClickListener(v -> start(new Intent()));
        panel.addView(status);
        panel.addView(button);
        setContentView(panel);
        if (state == null && getIntent().getBooleanExtra("run", false)) start(getIntent());
    }

    @Override protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        if (intent.getBooleanExtra("run", false)) start(intent);
    }

    private void persist(JSONObject report) throws Exception {
        AtomicFile file = new AtomicFile(new File(getFilesDir(), "result.json"));
        FileOutputStream output = file.startWrite();
        try {
            output.write(report.toString(2).getBytes(StandardCharsets.UTF_8));
            file.finishWrite(output);
        } catch (Exception e) {
            file.failWrite(output);
            throw e;
        }
    }

    private void start(Intent action) {
        if (!busy.compareAndSet(false, true)) return;
        String supplied = action.getStringExtra("run_id");
        String id = supplied != null && supplied.matches("[A-Za-z0-9_-]{1,64}") ? supplied : UUID.randomUUID().toString();
        status.setText("Checking Android output allocations…");
        new Thread(() -> runTrials(id), "measure-aaudio").start();
    }

    private void runTrials(String id) {
        JSONObject report = new JSONObject();
        String message;
        try {
            report.put("schemaVersion", 1).put("runId", id).put("status", "running")
                .put("package", getPackageName()).put("uid", Process.myUid()).put("model", Build.MODEL)
                .put("buildDisplay", Build.DISPLAY).put("androidSdk", Build.VERSION.SDK_INT)
                .put("startEpochMs", System.currentTimeMillis());
            int count = getPreferences(MODE_PRIVATE).getInt("runCount", 0) + 1;
            if (!getPreferences(MODE_PRIVATE).edit().putInt("runCount",count).commit()) throw new Exception("Could not persist run count");
            report.put("installationRunNumber", count);
            JSONArray stages = new JSONArray();
            report.put("trials", stages);
            persist(report);
            System.loadLibrary("allocation");
            boolean allOK = true;
            for (int index = 0; index < NAMES.length; index++) {
                boolean prime = index == 1;
                JSONObject stage = new JSONObject().put("name", NAMES[index])
                    .put("requestedPerformanceMode", prime ? 12 : 11)
                    .put("requestedCapacityFrames", index == 3 ? 4800 : JSONObject.NULL)
                    .put("requestedSampleRateHz", prime ? JSONObject.NULL : 48000)
                    .put("requestedUsage", prime ? JSONObject.NULL : "MEDIA")
                    .put("requestedDirection", prime ? JSONObject.NULL : "OUTPUT")
                    .put("requestedChannels", prime ? JSONObject.NULL : 2)
                    .put("requestedFormat", prime ? JSONObject.NULL : "PCM_FLOAT")
                    .put("openEpochMs", System.currentTimeMillis()).put("openElapsedNs", SystemClock.elapsedRealtimeNanos());
                JSONObject result = new JSONObject(trial(index));
                stage.put("result", result).put("endElapsedNs", SystemClock.elapsedRealtimeNanos());
                stages.put(stage);
                persist(report);
                if (result.has("errorAt") || result.optInt("callbackCount", -1) != 0 || result.optInt("closeResult", -1) != 0) allOK = false;
                if (result.optInt("callbackCount", -1) != 0 || result.optInt("closeResult", 0) != 0) break;
            }
            String finalStatus = allOK && stages.length()==4 ? "completed" : "error";
            report.put("status",finalStatus).put("endEpochMs",System.currentTimeMillis());
            persist(report);
            message = "Allocation check " + finalStatus + ". Saved files/result.json.";
        } catch (Exception | LinkageError error) {
            message = "Allocation check failed: " + error;
            try { report.put("status", "error").put("error", error.toString()); persist(report); }
            catch (Exception ignored) { }
        } finally {
            busy.set(false);
        }
        String finalMessage = message;
        runOnUiThread(() -> status.setText(finalMessage));
    }
}
