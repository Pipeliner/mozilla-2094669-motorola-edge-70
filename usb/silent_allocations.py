#!/usr/bin/env python3
"""Measure inactive OpenSL track allocation on an idle Motorola Edge 70."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

from android_audio import OUTPUT_FLAGS
from track_runtime import _thread_snapshot

PKG = 'org.mozilla.audiocreate'
ACTIVITY = PKG + '.ProbeActivity'
FRESH = PKG + '.fresh'
RATES = PKG + '.rates'
CONDITIONS = [('deep', 2), ('fast', 2), ('deep', 4), ('fast', 4)]
ORDER = [(2, 1, 0, 3), (1, 2, 3, 0), (3, 0, 2, 1)]
COUNT = re.compile(r'^\s*(\d+) Tracks?(?: of which (\d+) are active)?\s*$', re.I)
ROW = re.compile(r'^\s*(?:(F\d+)\s+)?(?:[SP?]\s+)?(\d+)\s+(yes|no)\s+(\d+)\s*/\s*(\d+)\s+(\d+)\s+(\d+)\s+(\S+)\s+0x[\da-f]+\s+[\da-f]+\s+[\da-f]+\s+(\d+)\s+', re.I)
TAIL = re.compile(r'\b[\da-fA-F]{8}\s+(\d+)[re]?\s+(\d+)\s+[IfFA?]\s+(\d+)[*<]?\s+\d+\s+(?:true|false)\s+(?:true|false)\b')
PROF = re.compile(r'\bI/O handle:\s*(\d+);\s*IOProfile name:\s*([\w.-]{1,80});.*?\((AUDIO_OUTPUT_FLAG_[A-Z_|0-9]+)\)')
CLIENT = re.compile(r'\bPort ID:\s*(\d+);\s*Session ID:\s*(\d+);\s*uid\s+(\d+);\s*State:\s*(\w+)')
METRIC = re.compile(r'^\s*\d+:\s*\{audio\.track\.(\d+), \(([^()]*)\), \(([^,()]+), (\d+), (\d+)\), \((.*)\)\}\s*$')
AF_FIELDS = r"""awk '/^Output thread /{output=1;print;next} /^(Input thread |Record thread |Mmap .*thread )/{output=0} output && (/^[[:space:]]*[0-9]+ Tracks?( of which [0-9]+ are active)?[[:space:]]*$/ || /Client\(pid\/uid\)/ || /HAL frame count:|HAL buffer size:|Normal frame count:|AudioStreamOut:|Output devices:/){print} output && /^[[:space:]]*(F[0-9]+[[:space:]]+)?([SP?][[:space:]]+)?[0-9]+[[:space:]]+(yes|no)[[:space:]]+/ && $0 ~ owner {print} /DUMP TIMEOUT|Permission Denial|Can.t find service/{print}'"""
POLICY_FIELDS = r"""awk '/IOProfile name:|State: (Active|Inactive)|^[[:space:]]*Stream:|^[[:space:]]*Attributes:|DUMP TIMEOUT|Permission Denial|Can.t find service/{sub(/Tags:.*/, ""); print}'"""


class GuardError(RuntimeError):
    pass


def checked(condition, message):
    if not condition:
        raise GuardError(message)


def save(path, data):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, indent=2) + '\n')
    tmp.replace(path)


def flinger(text, uid=None, pid=None):
    threads, rows, context = [], [], None
    for line in text.splitlines():
        if line.startswith('Output thread '):
            context = {}
            threads.append(context)
            m = re.search(r'name AudioOut_([0-9a-fA-F]+),.*?\(([A-Z_]+)\)', line)
            if m:
                context.update(ioHandle=int(m[1],16), threadType=m[2])
            continue
        if context is None:
            continue
        m = COUNT.match(line)
        if m:
            total = int(m[1])
            context['total'] = total
            context['active'] = int(m[2]) if m[2] else (0 if total == 0 else None)
        for key, label in [('halFrames','HAL frame count:'), ('halBufferBytes','HAL buffer size:'), ('normalFrames','Normal frame count:')]:
            if line.strip().startswith(label):
                context[key] = int(line.partition(label)[2].strip().split()[0])
        if line.strip().startswith('Output devices:'):
            context['outputTypes'] = sorted(set(re.findall(r'\bAUDIO_DEVICE_OUT_[A-Z0-9_]+\b', line)))
        if 'AudioStreamOut:' in line:
            context['threadOutputFlags'] = re.findall(r'\bAUDIO_OUTPUT_FLAG_[A-Z0-9_]+\b', line)
        m = ROW.match(line)
        if m and uid is not None and (int(m[5]),int(m[4])) == (uid,pid):
            row = dict(trackId=int(m[2]),active=m[3].lower()=='yes',clientPid=pid,clientUid=uid,
                       sessionId=int(m[6]),portId=int(m[7]),flingerState=m[8],rateHz=int(m[9]),
                       fastSlot=int(m[1][1:]) if m[1] else None)
            row.update({k:v for k,v in context.items() if k not in ('active','total')})
            tail=TAIL.search(line)
            if tail: row.update(bufferFrames=int(tail[1]),framesReady=int(tail[2]),underrunFrames=int(tail[3]))
            rows.append(row)
    understood = bool(threads) and all(isinstance(t.get('active'),int) for t in threads)
    return dict(outputThreads=len(threads), activeCount=sum(t['active'] for t in threads) if understood else None, tracks=rows)


def policies(raw, uid, port, session):
    profile, client = None, None
    matches=[]
    for line in raw.splitlines():
        indent=len(line)-len(line.lstrip())
        if profile and indent <= profile[0]: profile=None
        if client and indent <= client[0]: client=None
        h=PROF.search(line)
        if h:
            profile=(indent, int(h[1]),h[2],h[3].split('|'))
            client=None
            continue
        c=CLIENT.search(line)
        if c:
            client=None
            if profile and (int(c[1]),int(c[2]),int(c[3]))==(port,session,uid):
                entry=dict(ioHandle=profile[1],ioProfile=profile[2],profileFlags=profile[3],clientState=c[4])
                matches.append(entry)
                client=(indent,entry)
            continue
        if client and line.lstrip().startswith('Stream:'):
            m=re.search(r'\bFlags:\s*(?:0x)?([0-9a-fA-F]+)',line)
            if m: client[1]['clientFlagsHex']=hex(int(m[1],16))
        if client and line.lstrip().startswith('Attributes:'):
            m=re.search(r'\bFlags:\s*(0x[0-9a-fA-F]+)',line)
            if m: client[1]['attributeFlagsHex']=hex(int(m[1],16))
    if matches and all(v==matches[0] for v in matches): return dict(status='matched',**matches[0])
    return {'status':'ambiguous' if matches else 'unavailable'}


def metrics(text, track):
    uid,pid,port,tid,session=(track[k] for k in ('clientUid','clientPid','portId','trackId','sessionId'))
    kinds=Counter()
    ctors=[]
    creates=[]
    for line in text.splitlines():
        m=METRIC.fullmatch(line)
        if not m or int(m[1])!=port or int(m[5])!=uid: continue
        d=dict(x.split('=',1) for x in m[6].split(', ') if '=' in x)
        event=d.get('event#')
        if event in ('server.ctor','create','start','stop','pause','dtor','flush','setPlayerIId'):
            kinds[event]+=1
        if event=='server.ctor':
            ctors.append(int(m[4])==pid and d.get('internalTrackId')==str(tid) and d.get('_allowUid',str(uid))==str(uid))
        if event=='create':
            fields={k:[f for f in d.get(k,'').split('|') if f in OUTPUT_FLAGS] for k in ('originalFlags','flags')}
            for k in ('frameCount','requestedFrameCount','notificationFrames','sampleRate','threadId'):
                if re.fullmatch(r'\d+',d.get(k,'')): fields[k]=int(d[k])
            if d.get('state') in ('STATE_STOPPED','STATE_ACTIVE','STATE_PAUSED'): fields['state']=d['state']
            creates.append((d.get('sessionId')==str(session) and d.get('trackId')==str(port),fields))
    unique=len(ctors)==1 and ctors[0] and len(creates)==1 and creates[0][0]
    return dict(status='matched' if unique else 'unresolved_lifetime',observedEventCounts=dict(kinds),
                observedStartCount=kinds['start'] if unique else None,hasDestructor=kinds['dtor']>0,
                create=creates[0][1] if unique else None)


class Probe:
    def __init__(self, args):
        self.adb=[args.adb]+(['-s',args.serial] if args.serial else [])
        self.package=getattr(args,'package',PKG)
        self.uid=None
        self.pid=None

    def command(self, *parts, timeout=16, optional=False):
        try:
            p=subprocess.run([*self.adb,*parts],capture_output=True,text=True,timeout=timeout)
        except subprocess.TimeoutExpired:
            if optional: return ''
            raise GuardError('ADB command timed out')
        if p.returncode:
            if optional: return ''
            raise GuardError('ADB command failed or transport disconnected')
        return p.stdout

    def shell(self, *parts, **kwargs):
        return self.command('shell',*parts,**kwargs)

    def receipt(self):
        text=self.command('exec-out','run-as',self.package,'cat','files/probe.json',optional=True)
        try: return json.loads(text)
        except (ValueError,TypeError): return {}

    def await_state(self, token, goal):
        end=time.monotonic()+12
        while time.monotonic()<end:
            state=self.receipt()
            if state.get('token')==token:
                if state.get('state')==goal: return state
                checked(state.get('state') not in ('error','failed'), 'probe reported a failure')
            time.sleep(.15)
        raise GuardError('probe receipt unavailable for requested state '+goal)

    def idle(self, row=False):
        # Filter on the phone; never persist package names, playback labels or nonprobe rows.
        owner=f'{self.pid}[[:space:]]*/[[:space:]]*{self.uid}[[:space:]]' if self.pid else '^$'
        af=AF_FIELDS.replace("awk '",f"awk -v owner='{owner}' '",1)
        with ThreadPoolExecutor(max_workers=2) as pool:
            a=pool.submit(self.shell,'dumpsys -t 4 media.audio_flinger | '+af)
            p=pool.submit(self.shell,'dumpsys -t 4 media.audio_policy | '+POLICY_FIELDS)
            afraw,pol=a.result(),p.result()
        checked(not any(w in afraw+pol for w in ('DUMP TIMEOUT','Permission Denial',"Can't find service")), 'audio service unavailable')
        f=flinger(afraw,self.uid,self.pid)
        n=sum(x[4].lower()=='active' for x in CLIENT.finditer(pol))
        checked(PROF.search(pol) and f['activeCount'] is not None,'device idle state unavailable')
        checked(f['activeCount']==0 and n==0,'active playback or policy client; stopped')
        snap=dict(observedUtc=dt.datetime.now(dt.timezone.utc).isoformat(),activeOutputTracks=f['activeCount'],activePolicyClients=n,
                  outputThreadsChecked=f['outputThreads'],probeTrackCount=len(f['tracks']))
        if row:
            checked(len(f['tracks'])==1,'unable to isolate one inactive track for this probe PID/UID')
            tr=f['tracks'][0]
            checked(not tr['active'] and tr.get('framesReady')==0,'probe track is active, queued, or unrecognized')
            snap.update(track=tr,audioPolicy=policies(pol,self.uid,tr['portId'],tr['sessionId']))
            polrow=snap['audioPolicy']
            if polrow['status']=='matched':
                checked(polrow['clientState'].lower()=='inactive','policy client is not inactive')
        return snap

    def cache_markers(self, start_ms, end_ms):
        # Only count the known shipping-firmware diagnostic for this numeric UID and window.
        pattern=f'Forcing FAST, RAW and stripping DEEP_BUFFER for game UID: {self.uid} at createTrack entry'
        raw=self.shell(f"logcat -d -b main -v epoch | grep -F '{pattern}' | tail -128",optional=True)
        times=[]
        for line in raw.splitlines():
            m=re.match(r'\s*(\d+)\.(\d{1,9})\s+',line)
            if m and pattern in line:
                ms=int(m[1])*1000+int(m[2].ljust(3,'0')[:3])
                if start_ms<=ms<=end_ms: times.append(ms)
        return times

    def scheduler(self):
        def read(*parts):return self.shell(*parts,optional=True,timeout=7)
        return _thread_snapshot(read,self.uid,self.pid)

    def intent(self, op, token, *args):
        reply=self.shell('am','start','-W','-n',self.package+'/'+ACTIVITY,'-a',PKG+'.'+op,'--es','token',token,*args)
        checked('Error:' not in reply and 'Exception' not in reply and 'timeout' not in reply.lower(),'probe Activity launch failed')

    def trial(self, trial, mode, slots, rate):
        token=uuid.uuid4().hex
        trial['before']=self.idle()
        checked(trial['before']['probeTrackCount']==0,'previous probe track still visible')
        try:
            open_args=['--es','mode',mode,'--ei','slots',str(slots),'--ei','hold_ms','60000']
            if self.package==RATES:
                open_args+=['--ei','rate_hz',str(rate)]
            self.intent('OPEN',token,*open_args)
            ready=self.await_state(token,'ready')
            trial['ready']=safe_receipt(ready)
            checked(ready.get('requestedMode')==mode and ready.get('slots')==slots and ready.get('sampleRateHz')==rate,'requested condition mismatch')
            verify_stopped(trial['ready'])
            self.pid=ready.get('pid')
            checked(type(self.pid) is int and self.pid>0 and ready.get('uid')==self.uid, 'probe UID/PID receipt mismatch')
            checked(self.shell('pidof',self.package).strip()==str(self.pid),'probe PID changed')
            first=self.idle(row=True)
            trial['snapshots']=[first]
            first['callbackThread']=self.scheduler()
            time.sleep(.5)
            second=self.idle(row=True)
            second['callbackThread']=self.scheduler()
            trial['snapshots'].append(second)
            tr=first['track']
            checked(all(tr.get(k)==second['track'].get(k) for k in ('trackId','portId','sessionId','clientUid','clientPid','bufferFrames')), 'track changed during hold')
        finally:
            self.intent('RELEASE',token)
            trial['released']=safe_receipt(self.await_state(token,'released'))
        trial['after']=self.idle()
        checked(trial['after']['probeTrackCount']==0,'probe track remained allocated after release')
        port=tr['portId']
        raw=self.shell(f'dumpsys -t 4 media.metrics --prefix audio.track.{port} --since -180 | head -c 262145')
        trial['metrics']=metrics(raw,tr)
        # Wall clock at release minus monotonic interval estimates the OPEN-to-RELEASE window.
        fin=trial['released']
        begun=fin['wallTimeMs']-(fin['observedElapsedNs']-fin['openedElapsedNs'])//1_000_000
        trial['forceFastLogTimesMs']=self.cache_markers(begun-50,fin['wallTimeMs']+50)
        checked(trial['metrics']['observedStartCount']==0,'start observed or MediaMetrics lifetime unavailable')
        checked(trial['metrics']['hasDestructor'],'MediaMetrics destruction not observed')
        verify_receipts(trial['ready'],trial['released'])
        trial['status']='completed'


def safe_receipt(r):
    numeric = ('schemaVersion','slots','pid','uid','sampleRateHz','channels','openedElapsedNs',
               'readyElapsedNs','observedElapsedNs','wallTimeMs')
    values = {k:r[k] for k in numeric if type(r.get(k)) is int}
    for k, options in {'state':('ready','released'),'reason':('requested','timeout','activity_destroyed'),
                       'requestedMode':('deep','fast'),'pcm':('float32',)}.items():
        if r.get(k) in options: values[k]=r[k]
    counters=('playerCreates','playerRealizes','playerDestroys','queueCallbacks','queuedBuffers','playState','openSLReportedMode')
    for k in ('native','afterRelease'):
        if isinstance(r.get(k),dict):
            values[k]={n:r[k][n] for n in counters if type(r[k].get(n)) is int}
    return values


def verify_stopped(receipt):
    expected=dict(playerCreates=1,playerRealizes=1,playerDestroys=0,queueCallbacks=0,queuedBuffers=0,playState=1)
    checked(all(receipt.get('native',{}).get(k)==v for k,v in expected.items()),'OpenSL state/counters mismatch')


def verify_receipts(ready,released):
    checked(ready.get('state')=='ready' and released.get('state')=='released'
            and released.get('reason')=='requested','probe receipts incomplete or probe expired')
    verify_stopped(ready)
    verify_stopped(released)
    checked(all(ready.get(k)==released.get(k) for k in ('pid','uid','slots','requestedMode','openedElapsedNs','readyElapsedNs')),
            'receipt identity changed during hold')
    checked(released.get('afterRelease',{}).get('playerDestroys')==1 and released.get('afterRelease',{}).get('queueCallbacks')==0,
            'probe destruction counters unavailable')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--adb',default='adb')
    parser.add_argument('--serial')
    parser.add_argument('--package',choices=[PKG,FRESH,RATES],default=PKG)
    parser.add_argument('--sequence',choices=['matrix','uid-control','rate-control'],default='matrix')
    parser.add_argument('--apk',type=Path,required=True)
    parser.add_argument('--sha256',required=True,help='digest of the source-audited probe APK')
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--reuse-verified',action='store_true',help='resume using an identical APK previously installed by this test')
    parser.add_argument('--uninstall',action='store_true',help='remove only the probe installed by this invocation')
    args=parser.parse_args()
    if args.sequence=='rate-control' and args.package!=RATES:
        parser.error('--sequence rate-control requires --package '+RATES)
    p=Probe(args)
    checked(hashlib.sha256(args.apk.read_bytes()).hexdigest()==args.sha256,'APK digest mismatch')
    args.out.mkdir(parents=True,exist_ok=True)
    path=args.out/'run.json'
    checked(not path.exists(),'output already exists')
    result={'startedUtc':dt.datetime.now(dt.timezone.utc).isoformat(),'apkSha256':args.sha256,
            'package':args.package,'sequence':args.sequence,'trials':[],'status':'starting'}
    installed=False
    try:
        checked(p.command('get-state').strip()=='device','no selected device')
        checked(p.shell('getprop','ro.product.model').strip().lower()=='motorola edge 70','unexpected target device')
        checked(p.shell('getprop','ro.build.version.release').strip()=='17','unexpected Android release')
        result['initialIdle']=p.idle()
        if args.reuse_verified:
            paths=p.shell('pm','path',args.package).strip().splitlines()
            checked(len(paths)==1 and re.fullmatch(r'package:/data/app/[A-Za-z0-9._~=/+-]+/base.apk',paths[0]),'installed probe path unavailable')
            digest=p.shell('sha256sum',paths[0][8:]).split()
            checked(digest and digest[0]==args.sha256,'installed probe APK digest mismatch')
            result['previouslyInstalledByTest']=True
        else:
            pkgs=p.shell('pm','list','packages',args.package).splitlines()
            checked('package:'+args.package not in pkgs,'probe already present; refusing to replace it')
            out=p.command('install',str(args.apk),timeout=90)
            checked('Success' in out,'installation failed')
            installed=True
        # run-as selects the foreground Android user and the owner of the exact package.
        owner=p.shell('run-as',args.package,'id','-u').strip()
        checked(re.fullmatch(r'[0-9]{4,10}',owner),'package UID unavailable')
        p.uid=int(owner)
        result['uid']=p.uid
        blocks = {'matrix':[(0,),*ORDER], 'uid-control':[(0,2,1,0)], 'rate-control':[(0,1,0)]}[args.sequence]
        for rep,block in enumerate(blocks):
            for order,idx in enumerate(block,1):
                mode,slots=CONDITIONS[idx]
                rate=24000 if args.sequence=='rate-control' and mode=='fast' else 48000
                trial={'requestedRateHz':rate,'block':rep,'position':order,'requestedMode':mode,'requestedSlots':slots,'status':'in_progress'}
                result['trials'].append(trial)
                save(path,result)
                p.trial(trial,mode,slots,rate)
                save(path,result)
                print(f'Completed {rep}.{order} {mode}/{slots}',flush=True)
        result['status']='completed'
    except (OSError,GuardError,subprocess.SubprocessError,ValueError) as e:
        result['status']='stopped'
        result['reason']=str(e)
        if result['trials'] and result['trials'][-1]['status']=='in_progress': result['trials'][-1]['status']='incomplete'
    finally:
        if args.uninstall and installed:
            result['probeUninstalled']='Success' in p.command('uninstall',args.package,optional=True,timeout=30)
        result['finishedUtc']=dt.datetime.now(dt.timezone.utc).isoformat()
        save(path,result)
    print(result['status'],result.get('reason',''),flush=True)
    return 0 if result['status']=='completed' else 1


if __name__=='__main__': sys.exit(main())
