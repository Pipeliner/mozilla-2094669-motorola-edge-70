import sys
import unittest
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import silent_allocations as allocation


UID, PID, PORT, SESSION, TRACK = 10309, 8021, 161, 609, 123
HEADER = 'Output thread 0x123, name AudioOut_15, tid 14, type 0 (MIXER)\n'
ROW = (' F1 123 no 8021/ 10309 609 161 I 0x000 00000005 00000003 48000 '
       '3 1 0 0 0 0 0 0 false 00000000 144 0 I 0 0 false false\n')
PROFILE = ('  1. Port ID: 2; I/O handle: 21; IOProfile name:raw_out; Latency: 3; '
           '0x0104 (AUDIO_OUTPUT_FLAG_FAST|AUDIO_OUTPUT_FLAG_RAW)\n')
POLICY = (PROFILE + '      2. Port ID: 161; Session ID: 609; uid 10309; State: Inactive\n'
          '         Attributes: { Flags: 0x100 Tags: private }\n'
          '         Stream: 3; Flags: 00000104; Refcount: 1\n')
C = {'playerCreates':1,'playerRealizes':1,'playerDestroys':0,'queueCallbacks':0,'queuedBuffers':0,
     'playState':1,'openSLReportedMode':0}


class AllocationTests(unittest.TestCase):
    def test_idle_joins_owner_and_capacity(self):
        report=allocation.flinger(HEADER+' 2 Tracks of which 0 are active\n'+ROW+ROW.replace('8021','8022'),UID,PID)
        self.assertEqual(report['activeCount'],0)
        self.assertEqual(len(report['tracks']),1)
        row=report['tracks'][0]
        self.assertEqual((row['trackId'],row['sessionId'],row['bufferFrames'],row['framesReady'],row['fastSlot']),(TRACK,SESSION,144,0,1))
        self.assertEqual(row['ioHandle'],21)

    def test_unknown_thread_count_rejects_idle(self):
        self.assertIsNone(allocation.flinger(HEADER+' 2 Tracks\n')['activeCount'])
        self.assertEqual(allocation.flinger(HEADER+' 2 Tracks of which 1 are active\n')['activeCount'],1)

    def test_inactive_policy_match_keeps_only_own_profile(self):
        p=allocation.policies(POLICY,UID,PORT,SESSION)
        self.assertEqual((p['status'],p['ioProfile'],p['clientFlagsHex'],p['attributeFlagsHex']),('matched','raw_out','0x104','0x100'))
        self.assertEqual(allocation.policies(POLICY,UID+1,PORT,SESSION)['status'],'unavailable')
        self.assertNotIn('private',str(p))

    def test_metrics_requires_unique_constructor_identity(self):
        def event(n,fields):return f'{n}: {{audio.track.161, (12-10 12:13:14.000), (10309, 8021, 10309), ({fields})}}'
        stream=[event(0,'_allowUid=10309, event#=server.ctor, internalTrackId=123'),
                event(1,'event#=create, flags=AUDIO_OUTPUT_FLAG_FAST, frameCount=144, sessionId=609, trackId=161'),
                event(2,'event#=dtor')]
        track=dict(clientUid=UID,clientPid=PID,portId=PORT,sessionId=SESSION,trackId=TRACK)
        row=allocation.metrics('\n'.join(stream),track)
        self.assertEqual(row['observedStartCount'],0)
        self.assertTrue(row['hasDestructor'])
        self.assertEqual(row['create']['frameCount'],144)
        self.assertEqual(allocation.metrics('\n'.join(stream+[event(3,'event#=start')]),track)['observedStartCount'],1)
        track['trackId']+=1
        self.assertIsNone(allocation.metrics('\n'.join(stream),track)['observedStartCount'])

    def test_no_private_keys_and_no_callback(self):
        ready=allocation.safe_receipt(dict(state='ready',native=C,token='private',requestedMode='deep',slots=2))
        self.assertNotIn('private',str(ready))
        done={**ready,'state':'released','reason':'requested','afterRelease':{**C,'playerDestroys':1}}
        allocation.verify_receipts(ready,done)
        with self.assertRaises(allocation.GuardError):
            allocation.verify_receipts(ready,{**done,'native':{**C,'queueCallbacks':1}})

    def test_balanced_measured_blocks_after_cold_baseline(self):
        self.assertTrue(all(set(block)==set(range(4)) for block in allocation.ORDER))
        self.assertEqual(Counter(i for block in allocation.ORDER for i in block),Counter({i:3 for i in range(4)}))
        self.assertEqual([allocation.CONDITIONS[i] for i in [0,*allocation.ORDER[0][:3]]],
                         [('deep',2),('deep',4),('fast',2),('deep',2)])


if __name__=='__main__': unittest.main()
