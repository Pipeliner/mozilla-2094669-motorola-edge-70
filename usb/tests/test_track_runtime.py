import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import track_runtime as runtime
from android_audio import audioflinger


# Representative rows from the Edge 70 snapshots. No whole-device fixture.
UID, PID, PORT, SESSION = 10395, 14923, 467, 1641
AF_HEADER = ('Type Id Active Client(pid/uid) Session Port Id SRate '
             'FrmCnt Underruns Flushed BitPerfect InternalMute\n')
AF_ROW = (' F1 325 yes 14923/ 10395 1641 467 A 0x000 00000005 00000003 48000 '
          '3 1 0 0 0 0 0 0 false 000026A1 144 144 f 479 0 false false\n')
AF = AF_HEADER + AF_ROW
PROFILE = '  2. Port ID: 6; I/O handle: 21; IOProfile name:raw_out; Latency: 43; 0x0104 (AUDIO_OUTPUT_FLAG_FAST|AUDIO_OUTPUT_FLAG_RAW)\n'
CLIENT = '      2. Port ID: 467; Session ID: 1641; uid 10395; State: Active\n'
ATTRS = ('         AUDIO_FORMAT_PCM_FLOAT; 48000; Channel mask: 0x3\n'
         '         Attributes: { Content type: AUDIO_CONTENT_TYPE_UNKNOWN Usage: AUDIO_USAGE_MEDIA Source: AUDIO_SOURCE_DEFAULT Flags: 0x100 Tags: user-private }\n'
         '         Stream: 3; Flags: 00000104; Refcount: 1; InternalMute: No\n')
POLICY = PROFILE + CLIENT + ATTRS
PS = ('UID PID TID SCH NI RTPRIO CMD\n'
      '10395 14923 15123 0 -16 - AudioTrack\n'
      '10395 14923 15124 1 -20 3 Gecko\n'
      '10395 15000 16000 2 -10 3 AudioTrack\n'
      '10123 14923 15120 1 -19 4 AudioTrack\n')


class TrackRuntimeTests(unittest.TestCase):
    def collect(self, *, first=AF, last=AF, ps=PS, policy=POLICY):
        def read(adb, shell, *cmd, **kwargs):
            self.assertEqual(shell, 'shell')
            if cmd[0] == 'ps':
                return ps
            return {'media.audio_flinger': last, 'media.audio_policy': policy}[cmd[-1]]
        with patch.object(runtime, 'adb_cmd', side_effect=read):
            return runtime.collect_track_runtime([], UID, audioflinger(first, UID))

    def test_scoped_and_bracketed_snapshot(self):
        result = self.collect()
        self.assertEqual(result['status'], 'matched')
        self.assertEqual(result['portId'], PORT)
        self.assertEqual(result['callbackThread'], dict(status='matched',
                         association='single_AudioTrack_thread_in_track_owner', tid=15123,
                         schedulerClass='SCHED_OTHER', rtPriority=None, nice=-16))
        self.assertEqual(result['audioPolicy'], dict(status='matched', active=True, ioHandle=21,
                         ioProfile='raw_out', usage='AUDIO_USAGE_MEDIA', contentType='AUDIO_CONTENT_TYPE_UNKNOWN',
                         attributeFlags=0x100, outputFlags=0x104))
        self.assertNotIn('user-private', json.dumps(result))
        self.assertNotIn('Gecko', json.dumps(result))

    def test_competing_audio_threads_and_combination_of_roles(self):
        for name in ['AudioTrack', 'AudioTrack-JNI']:
            result = self.collect(ps=PS + f'10395 14923 15127 1 -19 2 {name}\n')
            self.assertEqual(result['callbackThread'], {'status': 'ambiguous'})
            self.assertEqual(result['audioPolicy']['status'], 'matched')
        self.assertEqual(self.collect(ps=PS.replace('15123 0 -16 - AudioTrack', '15123 0 -16 - Gecko'))
                         ['callbackThread'], {'status': 'no_matching_thread'})

    def test_scheduling_class_and_rt_priority_are_independent_of_nice(self):
        row = runtime._candidate(PS.replace('15123 0 -16 -', '15123 FF -4 3'), UID, PID)
        self.assertEqual((row['schedulerClass'], row['rtPriority'], row['nice']), ('SCHED_FIFO', 3, -4))

    def test_track_disappears_reopens_or_has_competing_stream(self):
        second = AF_ROW.replace('325 yes', '326 yes').replace('1641 467', '1643 468')
        self.assertEqual(self.collect(last=AF_HEADER), {'status': 'track_disappeared_or_changed'})
        self.assertEqual(self.collect(last=AF_HEADER + second), {'status': 'track_disappeared_or_changed'})
        self.assertEqual(self.collect(last=AF + second), {'status': 'ambiguous'})
        self.assertEqual(self.collect(first=AF + second), {'status': 'ambiguous'})
        self.assertEqual(self.collect(last='Permission Denial'), {'status': 'unavailable'})

    def test_multiple_policy_sections_and_unrelated_client_state(self):
        other = CLIENT.replace('467;', '468;')
        unrelated = ATTRS.replace('0x100 Tags:', '0x200 Tags:')
        repeated = POLICY + other + unrelated + PROFILE + CLIENT.replace('2. Port', 'id 1: Port') + ATTRS
        match = runtime.policy_for_track(repeated, UID, PORT, SESSION)
        self.assertEqual(match['attributeFlags'], 0x100)
        for text in [PROFILE + other + ATTRS, POLICY.replace('uid 10395', 'uid 10123'),
                     POLICY.replace('Session ID: 1641', 'Session ID: 2000'),
                     PROFILE + 'Unrelated section:\n' + CLIENT + ATTRS]:
            self.assertEqual(runtime.policy_for_track(text, UID, PORT, SESSION), {'status': 'no_matching_client'})
        different = POLICY + POLICY.replace('raw_out', 'deep_buffer_out')
        self.assertEqual(runtime.policy_for_track(different, UID, PORT, SESSION), {'status': 'ambiguous'})
        stopped = POLICY.replace('State: Active', 'State: Inactive')
        self.assertEqual(runtime.policy_for_track(stopped, UID, PORT, SESSION), {'status': 'inactive'})
        self.assertEqual(runtime.policy_for_track('Permission Denial', UID, PORT, SESSION), {'status': 'permission_denied'})

    def test_ps_columns_unavailable_falls_back_to_checked_proc_task(self):
        basic = 'UID PID TID NI CMD\n10395 14923 15123 -16 AudioTrack\n'
        tail = ['0'] * 39
        tail[0], tail[16], tail[37], tail[38] = 'S', '-16', '2', '2'
        stat = '15123 (AudioTrack) ' + ' '.join(tail)
        def read(*args):
            if args[-1] == 'UID,PID,TID,NI,CMD':
                return basic
            if args[0] == 'cat':
                self.assertEqual(args[1], '/proc/14923/task/15123/stat')
                return stat
            return 'invalid -o parameter'
        result = runtime._thread_snapshot(read, UID, PID)
        self.assertEqual((result['schedulerClass'], result['rtPriority'], result['nice']), ('SCHED_RR', 2, -16))
        self.assertEqual(runtime._proc_scheduler(stat, 2000), {})

    def test_chrt_fallback_checks_tid_and_scoped_ps_again(self):
        basic = 'UID PID TID NI CMD\n10395 14923 15123 -16 AudioTrack\n'
        chrt = "pid 15123's current scheduling policy: SCHED_FIFO\npid 15123's current scheduling priority: 3"
        values = ['unrecognized option', basic, None, chrt, basic]
        result = runtime._thread_snapshot(lambda *cmd: values.pop(0), UID, PID)
        self.assertEqual((result['schedulerClass'], result['rtPriority'], result['nice']), ('SCHED_FIFO', 3, -16))
        changed = ['unrecognized option', basic, None, chrt, basic.replace('15123', '15124')]
        self.assertEqual(runtime._thread_snapshot(lambda *cmd: changed.pop(0), UID, PID), {'status': 'unavailable'})
        self.assertEqual(runtime._chrt_scheduler(chrt, 15124), {})
        self.assertEqual(runtime._candidate('  ', UID, PID), {'status': 'unavailable'})


if __name__ == '__main__':
    unittest.main()
