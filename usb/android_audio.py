"""Read only numeric playback rows attributed to an Android package UID.

Reused from the companion Android cubeb repro, verified against the Pixel 8a dumps in bug 2087144.
"""
import collections
import datetime
import re
import subprocess
import time


def dump_status(raw):
    if raw is None:
        return 'adb_unavailable'
    if re.search(r'Permission Denial|permission denied|not allowed to dump', raw, re.I):
        return 'permission_denied'
    if not raw.strip() or "Can't find service" in raw or 'DUMP TIMEOUT' in raw:
        return 'service_unavailable'
    return None


def aaudio(raw, uid):
    """Export only fields from registered output-stream rows with the app UID."""
    status = dump_status(raw)
    if status:
        return {'status': status}
    rows, direction, columns, known = {}, None, [], False
    for line in raw.splitlines():
        words = line.split()
        if line.strip().startswith('Direction:'):
            direction = line.split(':', 1)[1].strip()
            columns = []
        elif 'Handle' in words and 'UId' in words and 'XRuns' in words:
            columns = words[words.index('Handle'):]
            known = True
        elif columns:
            match = re.search(r'\b0x[0-9a-fA-F]+\b', line)
            if not match:
                columns = []
                continue
            values = line[match.start():].split()
            # AOSP writes the 8-digit mask without a separator when it fills its field.
            # On the reported Pixel the channel and mask tokens appear as "280000003".
            if len(values) == len(columns)-1 and 'Chan' in columns and 'Mask' in columns:
                index = columns.index('Chan')
                if (columns[index:index+2] == ['Chan','Mask'] and len(values) > index and
                        re.fullmatch(r'[0-9]+[0-9a-fA-F]{8}', values[index])):
                    combined = values[index]
                    values[index:index+1] = [combined[:-8], combined[-8:]]
            if len(values) != len(columns) or direction != 'OUTPUT':
                continue
            row = dict(zip(columns, values))
            if row.get('UId') != str(uid) or row.get('Run') != 'yes':
                continue
            fields = {'Port':'portId', 'Burst':'burstFrames', 'Capacity':'capacityFrames',
                      'Avail':'availableFramesSnapshot', 'XRuns':'xruns', 'HwRate':'hardwareRateHz'}
            if not all(row.get(k, '').lstrip('-').isdigit() for k in fields):
                continue
            rows[row['Handle']] = dict(handle=row['Handle'], **{v:int(row[k]) for k,v in fields.items()})
    return {'status': 'matched' if rows else ('no_matching_active_output' if known else 'no_recognized_table'),
            'streams': list(rows.values())}


def audioflinger(raw, uid):
    """Restrict to AudioFlinger playback tables that explicitly attribute a PID/UID."""
    status = dump_status(raw)
    if status:
        return {'status': status}
    rows, table, known, has_tail = {}, False, False, False
    thread = {}
    for line in raw.splitlines():
        if line.startswith(('Output thread ', 'Input thread ', 'Record thread ')):
            thread = {}
            table = False
            match = re.search(r'type \d+ \(([A-Z_]+)\)', line)
            if match and line.startswith('Output thread '):
                thread['threadType'] = match[1]
        if line.strip().startswith('Output devices:'):
            thread['outputDeviceTypes'] = re.findall(r'\bAUDIO_DEVICE_OUT_[A-Z0-9_]+\b', line)
        if line.strip().startswith('HAL frame count:'):
            match = re.search(r'count:\s*(\d+)', line)
            if match:
                thread['halFrameCount'] = int(match[1])
        if 'Client(pid/uid)' in line:
            table = all(k in line for k in ('Type', 'Active', 'SRate', 'Underruns', 'FrmCnt'))
            known |= table
            has_tail = 'Flushed BitPerfect InternalMute' in ' '.join(line.split())
            continue
        if not table:
            continue
        match = re.match(r'^\s*(?:F\d+\s+)?(?:[SP?]\s+)?(\d+)\s+(yes|no)\s+'
                         r'(\d+)\s*/\s*(\d+)\s+(\d+)\s+(\d+)\s+\S+\s+'
                         r'0x[0-9a-f]+\s+[0-9a-f]+\s+[0-9a-f]+\s+(\d+)\s+', line, re.I)
        if not match:
            table = False
            continue
        track, active, pid, owner, session, port, rate = match.groups()
        if int(owner) != uid or active != 'yes':
            continue
        item = dict(trackId=int(track), clientPid=int(pid), sessionId=int(session),
                    portId=int(port), sampleRateHz=int(rate), **thread)
        # Current AOSP suffix includes a filling-state flag and optional underrun status.
        # Skip unknown formats rather than attaching a counter from the wrong column.
        tail = re.search(r'\b[0-9a-fA-F]{8}\s+(\d+)[re]?\s+(\d+)\s+[IfFA?]\s+'
                         r'(\d+)[*<]?\s+\d+\s+(?:true|false)\s+(?:true|false)(?:\s|$)', line)
        if has_tail and tail:
            item.update(bufferFrames=int(tail[1]), framesReadySnapshot=int(tail[2]),
                        underrunFrames=int(tail[3]))
        rows[(track, pid, port)] = item
    return {'status': 'matched' if rows else ('no_matching_active_output' if known else 'no_recognized_table'),
            'tracks': list(rows.values())}

# Android MediaMetrics emits local wall time without the year or UTC offset.
# These bounds also limit passive collection if a device ignores --prefix or --since.
METRICS_LOOKBACK_MS = 300_000
MAX_METRICS_BYTES = 256 * 1024
MAX_TRACKS = 8
OUTPUT_FLAGS = {f'AUDIO_OUTPUT_FLAG_{word}' for word in (
    'NONE DIRECT PRIMARY FAST DEEP_BUFFER COMPRESS_OFFLOAD NON_BLOCKING HW_AV_SYNC TTS RAW SYNC '
    'IEC958_NONAUDIO DIRECT_PCM MMAP_NOIRQ VOIP_RX INCALL_MUSIC GAPLESS_OFFLOAD SPATIALIZER '
    'ULTRASOUND BIT_PERFECT').split()}
_CALLERS = {'aaudio', 'opensles', 'java', 'native', 'audiotrack', 'jni', 'mediaplayer',
            'soundpool', 'tonegenerator', 'unknown'}
_METRIC_ROW = re.compile(r'^\s*\d+:\s*\{audio\.track\.(\d{1,10}),\s*'
                         r'\((\d\d-\d\d \d\d:\d\d:\d\d\.\d{3})\),\s*'
                         r'\([^,()]+,\s*-?\d+,\s*(\d{1,10})\),\s*\(([^\r\n]*)\)\}\s*$')


def _uint(value):
    return int(value) if value and re.fullmatch(r'\d{1,10}', value) and int(value) <= 2**31-1 else None


def _flags(value):
    flags = value.split('|') if value else []
    return flags if flags and all(flag in OUTPUT_FLAGS for flag in flags) else None


def _metric_time(stamp, reference_ms, zone):
    reference = datetime.datetime.fromtimestamp(reference_ms / 1000, zone)
    times = []
    # Dec 31/Jan 1 can be crossed during a recording; avoid guessing the host timezone.
    for year in (reference.year - 1, reference.year, reference.year + 1):
        try:
            date = datetime.datetime.strptime(f'{year}-{stamp}', '%Y-%m-%d %H:%M:%S.%f')
            times.append(round(date.replace(tzinfo=zone).timestamp() * 1000))
        except ValueError:
            continue
    return min(times, key=lambda t: abs(t-reference_ms)) if times else None


def track_metrics(raw, uid, track, first_start, first_end, last_start, last_end, end_ms, zone):
    """Parse one bounded TimeMachine dump. A browser UID/port alone cannot prove track identity."""
    empty = {'create': None, 'starts': [], 'stops': []}
    if raw is not None and len(raw.encode('utf-8')) >= MAX_METRICS_BYTES:
        return dict(status='size_limit', **empty)
    status = dump_status(raw)
    if status:
        return dict(status=status, **empty)
    events = []
    for line in raw.splitlines():
        match = _METRIC_ROW.fullmatch(line)
        if not match or int(match[1]) != track['portId']:
            continue
        when = _metric_time(match[2], first_end, zone)
        if when is None or not first_start - METRICS_LOOKBACK_MS <= when <= end_ms:
            continue
        fields = dict(part.split('=', 1) for part in match[4].split(', ') if '=' in part)
        if fields.get('event#') in ('server.ctor','create','start','stop','dtor'):
            events.append((when, int(match[3]), fields))
    # Prefer a missing measurement to merging two lifetimes, even if the UID/port was recycled.
    # The service's enumeration is chronological; maintain its order for equal timestamps.
    events.sort(key=lambda event: event[0])
    ctors = [i for i,(t,_,f) in enumerate(events) if f['event#']=='server.ctor' and t<=first_end]
    if not ctors:
        return dict(status='missing_constructor', **empty)
    start_index = ctors[-1]
    if len(ctors)>1 and events[start_index][0]>=first_start:
        return dict(status='ambiguous_lifetime', **empty)
    _, owner, ctor = events[start_index]
    if (owner != uid or _uint(ctor.get('internalTrackId')) != track['trackId'] or
            ('_allowUid' in ctor and _uint(ctor['_allowUid']) != uid)):
        return dict(status='constructor_mismatch', **empty)
    result = dict(status='matched', **empty)
    for when, owner, f in events[start_index+1:]:
        kind = f['event#']
        if kind == 'server.ctor':
            if when <= last_end:
                return dict(status='ambiguous_lifetime', **empty)
            break
        if owner != uid:
            continue
        if kind == 'dtor' and when < last_start:
            return dict(status='ambiguous_lifetime', **empty)
        if 'trackId' in f and _uint(f['trackId']) != track['portId']:
            return dict(status='identity_mismatch', **empty)
        if 'sessionId' in f and _uint(f['sessionId']) != track['sessionId']:
            return dict(status='identity_mismatch', **empty)
        if kind in ('create','start') and f.get('status#') not in (None,'0'):
            continue
        if kind == 'create':
            row = {'timeMs':when, 'originalFlags':_flags(f.get('originalFlags')),
                   'grantedFlags':_flags(f.get('flags')), 'allocatedFrames':_uint(f.get('frameCount')),
                   'sampleRateHz':_uint(f.get('sampleRate'))}
            if when > first_end or result['create'] not in (None,row):
                return dict(status='ambiguous_lifetime', **empty)
            result['create'] = row
        elif kind == 'start':
            caller = f.get('callerName')
            row = {'timeMs':when,'callerName':caller if caller in _CALLERS else None}
            if not result['starts'] or result['starts'][-1]!=row:
                result['starts'].append(row)
        elif kind == 'stop' and when >= first_end:
            row = {'timeMs':when,'effectiveBufferFrames':_uint(f.get('bufferSizeFrames')),
                   'underrunEvents':_uint(f.get('underrun'))}
            if not result['stops'] or result['stops'][-1]!=row:
                result['stops'].append(row)
        if len(result['starts']) + len(result['stops']) > 128:
            return dict(status='event_limit', **empty)
    return result


def collect_track_metrics(adb, uid, samples, capture_start, capture_end):
    """Fetch at most eight previously seen ports. Keep device-wide dump text out of the report."""
    observed = {}
    for n,sample in enumerate(samples):
        af = sample.get('audioFlinger',{})
        if af.get('status') != 'matched':
            continue
        for row in af.get('tracks',[]):
            if row.get('clientUid',uid) != uid:
                continue
            keys = ('portId','trackId','clientPid','sessionId')
            identity = tuple(row.get(k) for k in keys)
            if any(type(v) != int or not 0 <= v <= 2**31-1 for v in identity) or identity[0] == 0:
                continue
            if identity not in observed:
                observed[identity] = {**dict(zip(keys,identity)), 'firstSample':n}
            observed[identity]['lastSample'] = n
    if not observed:
        return {'status':'no_observed_track','tracks':[]}
    start_ms, end_ms = capture_start.get('unixMs'), capture_end.get('unixMs')
    boot0, boot1 = capture_start.get('bootLowerNs'), capture_end.get('bootUpperNs')
    if (None in (start_ms,end_ms,boot0,boot1) or not 0 <= end_ms-start_ms <= 600_000
            or abs((boot1-boot0)/1e6 - (end_ms-start_ms)) > 2000):
        return {'status':'missing_or_inconsistent_device_clock','tracks':[]}
    deadline = time.monotonic()+12
    offset = (adb_cmd(adb,'shell','date','+%z',optional=True,timeout=3) or '').strip()
    m = re.fullmatch(r'([+-])([01]\d|2[0-3])([0-5]\d)',offset)
    if not m:
        return {'status':'missing_device_timezone','tracks':[]}
    minutes = (1 if m[1]=='+' else -1)*(60*int(m[2])+int(m[3]))
    zone = datetime.timezone(datetime.timedelta(minutes=minutes))
    tracks = []
    port_counts = collections.Counter(k[0] for k in observed)
    for row in list(observed.values())[:MAX_TRACKS]:
        port = row['portId']
        bounds = tuple(samples[row[index]].get(clock,{}).get('unixMs')
                       for index in ('firstSample','lastSample') for clock in ('startClock','endClock'))
        fields = {'create':None,'starts':[],'stops':[]}
        if port_counts[port] != 1:
            fields['status'] = 'observed_port_reuse'
        elif (None in bounds or not start_ms <= bounds[0] <= bounds[1] <= end_ms or
              not bounds[0] <= bounds[2] <= bounds[3] <= end_ms or bounds[3]<bounds[1]):
            fields['status'] = 'missing_observation_time'
        elif time.monotonic() >= deadline:
            fields['status'] = 'time_limit'
        else:
            # AOSP's --prefix also matches numeric suffixes. Filter the exact handle again here
            # and in the parser. The byte cap runs on Android before adb transfers data.
            pattern = (rf'^[[:space:]]*[0-9]+:[[:space:]]*\{{audio\.track\.{port},|Restricting to prefix|'
                       r'Permission Denial|permission denied|DUMP TIMEOUT|Can.t find service')
            seconds = (end_ms-start_ms+METRICS_LOOKBACK_MS)//1000 + 30
            cmd = (f'dumpsys -t 3 media.metrics --prefix audio.track.{port} --since -{seconds} '
                   f"| grep -E '{pattern}' | head -c {MAX_METRICS_BYTES+1}")
            raw = adb_cmd(adb,'shell',cmd,optional=True,timeout=max(0.01,min(5,deadline-time.monotonic())))
            fields = track_metrics(raw,uid,row,*bounds,end_ms,zone)
        tracks.append({**row, **fields})
    return {'status':'collected','tracks':tracks,'omittedTrackCount':len(observed)-len(tracks)}


def adb_cmd(prefix, *args, optional=False, timeout=10):
    try:
        result = subprocess.run([*prefix, *args], capture_output=True, text=True,
                                errors='replace', timeout=timeout)
    except subprocess.TimeoutExpired:
        if optional:
            return None
        raise RuntimeError('adb timed out running ' + args[0]) from None
    if result.returncode:
        if optional:
            return None
        raise RuntimeError((result.stderr or result.stdout or 'adb failed').strip()[:500])
    return result.stdout


def identity(prefix, package):
    user = adb_cmd(prefix, 'shell', 'am', 'get-current-user').strip()
    if not user.isdigit():
        raise RuntimeError('Could not identify the active Android user.')
    packages = adb_cmd(prefix, 'shell', 'cmd', 'package', 'list', 'packages', '--user', user, '-U', package)
    match = re.search(r'^package:' + re.escape(package) + r'\s+uid:(\d+)\s*$', packages, re.M)
    if not match:
        raise RuntimeError(f'{package} is unavailable for the current Android user. Check --package.')
    uid = int(match[1])
    details = adb_cmd(prefix, 'shell', 'dumpsys', 'package', package, optional=True) or ''
    version = re.search(r'^\s*versionName=(\S+)', details, re.M)
    code = re.search(r'^\s*versionCode=(\d+)', details, re.M)
    device = {}
    for label, prop in [('model','ro.product.model'),('manufacturer','ro.product.manufacturer'),
                        ('androidRelease','ro.build.version.release'),('buildDisplay','ro.build.display.id')]:
        value = adb_cmd(prefix, 'shell', 'getprop', prop, optional=True)
        device[label] = (value or '').strip() or None
    return uid, {'device':device, 'application':{'package':package,
                  'versionName':version[1] if version else None, 'versionCode':int(code[1]) if code else None}}


def counter_changes(samples, field, group, keys, counter):
    """Compute consecutive pairs only. Ignore stream turnover and reset counters."""
    prev, changes = {}, []
    for i, sample in enumerate(samples):
        current = {tuple(row[k] for k in keys):row[counter]
                   for row in sample[field].get(group, []) if counter in row and row[counter] >= 0}
        for key in prev.keys() & current.keys():
            if current[key] >= prev[key]:
                changes.append({**dict(zip(keys,key)), 'fromSample':i-1, 'toSample':i,
                                'increase':current[key]-prev[key]})
        prev = current
    return changes


