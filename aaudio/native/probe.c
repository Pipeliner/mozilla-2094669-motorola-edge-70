#include <aaudio/AAudio.h>
#include <jni.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>

// Four worker-thread trials executed sequentially. The callback never touches the audio buffer.
static atomic_int callbacks[4];
static aaudio_data_callback_result_t data_callback(AAudioStream *stream, void *user,
                                                   void *audio, int32_t frames) {
    (void)stream; (void)audio; (void)frames;
    atomic_fetch_add_explicit((atomic_int *)user, 1, memory_order_relaxed);
    return AAUDIO_CALLBACK_RESULT_STOP;
}

static void measure_setter(AAudioStream *stream, int32_t request, char *json, size_t length) {
    int32_t before = AAudioStream_getBufferSizeInFrames(stream);
    int32_t reply = AAudioStream_setBufferSizeInFrames(stream, request);
    int32_t after = AAudioStream_getBufferSizeInFrames(stream);
    snprintf(json, length, "{\"requestedFrames\":%d,\"beforeFrames\":%d,\"returnValue\":%d,\"afterFrames\":%d}",
             request, before, reply, after);
}

JNIEXPORT jstring JNICALL Java_org_example_edge70_aaudioprobe_ProbeActivity_trial(
        JNIEnv *env, jclass type, jint index) {
    (void)type;
    char result[2048];
    if (index < 0 || index >= 4) return (*env)->NewStringUTF(env,"{\"error\":\"invalid trial\"}");
    const int dummy = index == 1;
    const int requested_mode = dummy ? AAUDIO_PERFORMANCE_MODE_LOW_LATENCY : AAUDIO_PERFORMANCE_MODE_POWER_SAVING;
    const int requested_capacity = index == 3 ? 4800 : AAUDIO_UNSPECIFIED;
    AAudioStreamBuilder *builder = NULL;
    AAudioStream *stream = NULL;
    atomic_store_explicit(&callbacks[index], 0, memory_order_relaxed);
    int rc = AAudio_createStreamBuilder(&builder);
    if (rc != AAUDIO_OK) {
        snprintf(result,sizeof(result),"{\"errorAt\":\"createBuilder\",\"errorCode\":%d,\"callbackCount\":0,\"startCalls\":0}",rc);
        return (*env)->NewStringUTF(env,result);
    }
    AAudioStreamBuilder_setPerformanceMode(builder, requested_mode);
    AAudioStreamBuilder_setDataCallback(builder, data_callback, &callbacks[index]);
    if (!dummy) {
        AAudioStreamBuilder_setDirection(builder, AAUDIO_DIRECTION_OUTPUT);
        AAudioStreamBuilder_setUsage(builder, AAUDIO_USAGE_MEDIA);
        AAudioStreamBuilder_setFormat(builder, AAUDIO_FORMAT_PCM_FLOAT);
        AAudioStreamBuilder_setSampleRate(builder, 48000);
        AAudioStreamBuilder_setChannelCount(builder, 2);
    }
    if (requested_capacity) AAudioStreamBuilder_setBufferCapacityInFrames(builder, requested_capacity);
    rc = AAudioStreamBuilder_openStream(builder, &stream);
    AAudioStreamBuilder_delete(builder);
    if (rc != AAUDIO_OK) {
        snprintf(result,sizeof(result),"{\"errorAt\":\"openStream\",\"errorCode\":%d,\"callbackCount\":%d,\"startCalls\":0}",
                 rc, atomic_load(&callbacks[index]));
        return (*env)->NewStringUTF(env,result);
    }
    int state0 = AAudioStream_getState(stream);
    int mode = AAudioStream_getPerformanceMode(stream), sharing = AAudioStream_getSharingMode(stream);
    int32_t burst = AAudioStream_getFramesPerBurst(stream), cap = AAudioStream_getBufferCapacityInFrames(stream);
    int32_t initial = AAudioStream_getBufferSizeInFrames(stream), rate = AAudioStream_getSampleRate(stream);
    int32_t channels = AAudioStream_getChannelCount(stream), format = AAudioStream_getFormat(stream);
    int32_t device = AAudioStream_getDeviceId(stream), usage = AAudioStream_getUsage(stream);
    char two_bursts[180] = "null", sized[180] = "null";
    if (!dummy) {
        if (burst > 0 && burst <= INT32_MAX / 2) measure_setter(stream, 2 * burst, two_bursts, sizeof(two_bursts));
        measure_setter(stream, 4800, sized, sizeof(sized));
    }
    int final_size = AAudioStream_getBufferSizeInFrames(stream);
    int state1 = AAudioStream_getState(stream);
    int64_t written = AAudioStream_getFramesWritten(stream), read = AAudioStream_getFramesRead(stream);
    rc = AAudioStream_close(stream);
    snprintf(result,sizeof(result),
        "{\"grantedPerformanceMode\":%d,\"grantedSharingMode\":%d,\"sampleRateHz\":%d,\"channels\":%d,\"format\":%d,\"usage\":%d,\"deviceId\":%d,"
        "\"burstFrames\":%d,\"capacityFrames\":%d,\"initialSizeFrames\":%d,\"setTwoBursts\":%s,\"set4800Frames\":%s,\"finalSizeFrames\":%d,"
        "\"stateAfterOpen\":%d,\"stateBeforeClose\":%d,\"framesWrittenBeforeClose\":%lld,\"framesReadBeforeClose\":%lld,"
        "\"callbackCount\":%d,\"startCalls\":0,\"closeResult\":%d}",
        mode,sharing,rate,channels,format,usage,device,burst,cap,initial,two_bursts,sized,final_size,
        state0,state1,(long long)written,(long long)read,atomic_load(&callbacks[index]),rc);
    return (*env)->NewStringUTF(env,result);
}
