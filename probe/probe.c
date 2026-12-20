#include <jni.h>
#include <SLES/OpenSLES.h>
#include <SLES/OpenSLES_Android.h>
#include <stdatomic.h>
#include <stdio.h>

// The Activity serializes all lifecycle operations on its main thread.
// OpenSL could deliver a queue callback concurrently; it only increments this counter.
static SLObjectItf engine_object, mix, player;
static SLEngineItf engine;
static SLBufferQueueItf queue;
static SLPlayItf play;
static SLAndroidConfigurationItf config;
static _Atomic int callback_count;
static int player_creates, player_realizes, player_destroys;

static void count_callback(SLBufferQueueItf caller, void *context) {
    (void)caller;
    (void)context;
    atomic_fetch_add(&callback_count, 1);
}

static void release_objects(void) {
    if (player) {
        (*player)->Destroy(player);
        player_destroys++;
        player = NULL;
    }
    play = NULL;
    queue = NULL;
    config = NULL;
    if (mix) {
        (*mix)->Destroy(mix);
        mix = NULL;
    }
    if (engine_object) {
        (*engine_object)->Destroy(engine_object);
        engine_object = NULL;
    }
    engine = NULL;
}

JNIEXPORT jstring JNICALL
Java_org_mozilla_audiocreate_ProbeActivity_openPlayer(JNIEnv *env, jclass klass, jboolean fast, jint slots, jint sample_rate) {
    (void)klass;
    if (engine_object || (slots != 2 && slots != 4) || (sample_rate != 24000 && sample_rate != 48000)) {
        return (*env)->NewStringUTF(env, "invalid lifecycle, slot count or rate");
    }
    atomic_store(&callback_count, 0);
    player_creates = player_realizes = player_destroys = 0;

    // Match cubeb's PCM buffer queue, volume interface and explicit Android configuration.
    SLDataLocator_BufferQueue source_queue = { SL_DATALOCATOR_BUFFERQUEUE, (SLuint32)slots };
    SLAndroidDataFormat_PCM_EX format = {
        SL_ANDROID_DATAFORMAT_PCM_EX, 2, (SLuint32)sample_rate * 1000U, 32, 32,
        SL_SPEAKER_FRONT_LEFT | SL_SPEAKER_FRONT_RIGHT, SL_BYTEORDER_LITTLEENDIAN,
        SL_ANDROID_PCM_REPRESENTATION_FLOAT
    };
    SLDataSource source = {&source_queue, &format};
    SLDataLocator_OutputMix sink_mix = {SL_DATALOCATOR_OUTPUTMIX, NULL};
    SLDataSink sink = {&sink_mix, NULL};
    SLInterfaceID ids[] = {SL_IID_BUFFERQUEUE, SL_IID_VOLUME, SL_IID_ANDROIDCONFIGURATION};
    SLboolean required[] = {SL_BOOLEAN_TRUE, SL_BOOLEAN_TRUE, SL_BOOLEAN_TRUE};
    SLint32 stream_type = SL_ANDROID_STREAM_MEDIA;
    SLuint32 requested_mode = fast ? SL_ANDROID_PERFORMANCE_LATENCY : SL_ANDROID_PERFORMANCE_POWER_SAVING;

    const char *step;
    SLresult result;
#define CHECK(label, expression) do { step = label; result = (expression); if (result != SL_RESULT_SUCCESS) goto failed; } while (0)
    CHECK("create engine", slCreateEngine(&engine_object, 0, NULL, 0, NULL, NULL));
    CHECK("realize engine", (*engine_object)->Realize(engine_object, SL_BOOLEAN_FALSE));
    CHECK("get engine", (*engine_object)->GetInterface(engine_object, SL_IID_ENGINE, &engine));
    CHECK("create mix", (*engine)->CreateOutputMix(engine, &mix, 0, NULL, NULL));
    CHECK("realize mix", (*mix)->Realize(mix, SL_BOOLEAN_FALSE));
    sink_mix.outputMix = mix;
    CHECK("create player", (*engine)->CreateAudioPlayer(engine, &player, &source, &sink, 3, ids, required));
    player_creates++;
    CHECK("get config", (*player)->GetInterface(player, SL_IID_ANDROIDCONFIGURATION, &config));
    CHECK("set media", (*config)->SetConfiguration(config, SL_ANDROID_KEY_STREAM_TYPE, &stream_type, sizeof(stream_type)));
    CHECK("set mode", (*config)->SetConfiguration(config, SL_ANDROID_KEY_PERFORMANCE_MODE, &requested_mode, sizeof(requested_mode)));
    CHECK("realize player", (*player)->Realize(player, SL_BOOLEAN_FALSE));
    player_realizes++;
    CHECK("get play state interface", (*player)->GetInterface(player, SL_IID_PLAY, &play));
    CHECK("get queue", (*player)->GetInterface(player, SL_IID_BUFFERQUEUE, &queue));
    CHECK("register observation", (*queue)->RegisterCallback(queue, count_callback, NULL));
    return NULL;
failed: {
        char message[96];
        snprintf(message, sizeof(message), "%s returned %u", step, result);
        release_objects();
        return (*env)->NewStringUTF(env, message);
    }
#undef CHECK
}

JNIEXPORT jintArray JNICALL
Java_org_mozilla_audiocreate_ProbeActivity_snapshot(JNIEnv *env, jclass klass) {
    (void)klass;
    SLBufferQueueState state = {0};
    SLuint32 play_state = 0, mode = 0, length = sizeof(mode);
    jint values[] = {
        player_creates, player_realizes, player_destroys, atomic_load(&callback_count),
        queue && (*queue)->GetState(queue, &state) == SL_RESULT_SUCCESS ? (jint)state.count : -1,
        play && (*play)->GetPlayState(play, &play_state) == SL_RESULT_SUCCESS ? (jint)play_state : -1,
        config && (*config)->GetConfiguration(config, SL_ANDROID_KEY_PERFORMANCE_MODE, &length, &mode) == SL_RESULT_SUCCESS ? (jint)mode : -1
    };
    jintArray output = (*env)->NewIntArray(env, 7);
    if (output) (*env)->SetIntArrayRegion(env, output, 0, 7, values);
    return output;
}

JNIEXPORT void JNICALL
Java_org_mozilla_audiocreate_ProbeActivity_releasePlayer(JNIEnv *env, jclass klass) {
    (void)env;
    (void)klass;
    release_objects();
}
