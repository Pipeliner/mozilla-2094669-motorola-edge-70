"""Read-only snapshots for one active Android output track. Python 3.8+."""
import re
import time

from android_audio import adb_cmd, audioflinger, dump_status


_CLASSES = {
    '0': 'OTHER', 'TS': 'OTHER', 'NORMAL': 'OTHER', '1': 'FIFO', 'FF': 'FIFO',
    '2': 'RR', '3': 'BATCH', 'B': 'BATCH', '5': 'IDLE', 'IDL': 'IDLE',
    '6': 'DEADLINE', 'DLN': 'DEADLINE', '7': 'EXT',
}
_CLASS_NAMES = {'OTHER', 'FIFO', 'RR', 'BATCH', 'IDLE', 'DEADLINE', 'EXT'}


def _scheduler(value):
    name = value.upper().replace('SCHED_', '')
    name = _CLASSES.get(name, name)
    return 'SCHED_' + name if name in _CLASS_NAMES else None


def _integer(value, low, high):
    if re.fullmatch(r'-?[0-9]+', value):
        number = int(value)
        if low <= number <= high:
            return number
    return None


def _candidate(raw, uid, pid):
    """Parse ps -AT or ps -T -p PID with explicit numeric UID/PID/TID columns."""
    if not raw or not raw.strip():
        return {'status': 'unavailable'}
    lines = raw.strip().splitlines()
    header = lines[0].upper().split()
    if (not {'UID', 'PID', 'TID'} <= set(header)
            or header[-1] not in ('CMD', 'COMMAND', 'NAME', 'COMM')):
        return {'status': 'unavailable'}
    candidates = []
    for line in lines[1:]:
        fields = line.split(None, len(header) - 1)
        if len(fields) != len(header):
            continue
        row = dict(zip(header, fields))
        if row['UID'] != str(uid) or row['PID'] != str(pid) or not fields[-1].startswith('AudioTrack'):
            continue
        tid = _integer(row['TID'], 1, 2**31 - 1)
        if tid is None:
            return {'status': 'unavailable'}
        candidates.append({
            'exactName': fields[-1] == 'AudioTrack', 'tid': tid,
            'schedulerClass': _scheduler(row.get('SCH', row.get('SCHED', ''))),
            'rtPriority': _integer(row.get('RTPRIO', ''), 0, 99),
            'nice': _integer(row.get('NI', row.get('NICE', '')), -20, 19),
        })
    if len(candidates) != 1:
        return {'status': 'ambiguous' if candidates else 'no_matching_thread'}
    if not candidates[0].pop('exactName'):
        return {'status': 'no_matching_thread'}
    return dict(status='matched', association='single_AudioTrack_thread_in_track_owner',
                **candidates[0])


def _proc_scheduler(raw, tid):
    # /proc/PID/task/TID/stat: nice=19, RT priority=40, policy=41 (1-based).
    match = re.fullmatch(r'([0-9]+) \(AudioTrack\) (\S.*)', (raw or '').strip())
    if not match or match[1] != str(tid):
        return {}
    tail = match[2].split()
    if len(tail) < 39:
        return {}
    return {'schedulerClass': _scheduler(tail[38]),
            'rtPriority': _integer(tail[37], 0, 99), 'nice': _integer(tail[16], -20, 19)}


def _chrt_scheduler(raw, tid):
    fields = {}
    for line in (raw or '').splitlines():
        match = re.fullmatch(
            r"\s*(?:pid\s+)?([0-9]+)'s current scheduling (policy|priority):\s*(\w+)\s*",
            line, re.I)
        if match and match[1] == str(tid):
            if match[2].lower() == 'policy':
                fields['schedulerClass'] = _scheduler(match[3])
            else:
                fields['rtPriority'] = _integer(match[3], 0, 99)
    return fields


def _thread_snapshot(read, uid, pid):
    def ps(columns):
        return _candidate(read('ps', '-T', '-p', str(pid), '-o', columns), uid, pid)

    row = ps('UID,PID,TID,SCH,NI,RTPRIO,CMD')
    if row['status'] == 'unavailable':
        row = ps('UID,PID,TID,NI,CMD')
    if row['status'] != 'matched':
        return row
    realtime = ('SCHED_FIFO', 'SCHED_RR')
    if (row['schedulerClass'] is None or row['nice'] is None
            or (row['schedulerClass'] in realtime and row['rtPriority'] is None)):
        tid = row['tid']
        fields = _proc_scheduler(read('cat', f'/proc/{pid}/task/{tid}/stat'), tid)
        if not fields.get('schedulerClass'):
            fields.update(_chrt_scheduler(read('chrt', '-p', str(tid)), tid))
            # chrt takes only a TID, so confirm it still belongs to this owner.
            checked = ps('UID,PID,TID,NI,CMD')
            if checked.get('tid') != tid:
                return {'status': 'ambiguous' if checked['status'] == 'ambiguous' else 'unavailable'}
        for key, value in fields.items():
            if value is not None:
                row[key] = value
    if row['schedulerClass'] is None or row['nice'] is None or (
            row['schedulerClass'] in realtime and row['rtPriority'] is None):
        row['status'] = 'partial'
    return row


_PROFILE = re.compile(r'\bI/O handle:\s*(\d+);\s*IOProfile name:\s*([\w.-]{1,80});', re.ASCII)
_CLIENT = re.compile(r'\bPort ID:\s*(\d+);\s*Session ID:\s*(\d+);\s*uid\s+(\d+);\s*State:\s*(\w+)', re.I)


def policy_for_track(raw, uid, port, session):
    """Read client attributes only within the owning output profile/client block."""
    unavailable = dump_status(raw)
    if unavailable:
        return {'status': unavailable}
    profile = client = None
    matches = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        if profile and indent <= profile['indent']:
            profile = None
        if client and indent <= client['indent']:
            client = None
        if 'IOProfile name:' in line:
            profile = client = None
            header = _PROFILE.search(line)
            if header and 'AUDIO_OUTPUT_FLAG_' in line:
                profile = {'indent': indent, 'ioHandle': int(header[1]), 'ioProfile': header[2]}
            continue
        if 'Port ID:' in line:
            client = None
            record = _CLIENT.search(line)
            if profile and record and tuple(map(int, record.group(1, 2, 3))) == (port, session, uid):
                client = {'indent': indent, 'active': record[4].lower() == 'active',
                          'ioHandle': profile['ioHandle'], 'ioProfile': profile['ioProfile']}
                matches.append(client)
            continue
        if client is None:
            continue
        if line.lstrip().startswith('Attributes:'):
            for key, pattern in (
                    ('usage', r'\bUsage:\s*(AUDIO_USAGE_[A-Z0-9_]+)\b'),
                    ('contentType', r'\bContent type:\s*(AUDIO_CONTENT_TYPE_[A-Z0-9_]+)\b'),
                    ('attributeFlags', r'\bFlags:\s*(0x[0-9a-fA-F]+)\b')):
                # Tags may contain application-supplied text.
                match = re.search(pattern, line.partition('Tags:')[0])
                if match:
                    client[key] = int(match[1], 16) if key == 'attributeFlags' else match[1]
        elif line.lstrip().startswith('Stream:'):
            match = re.search(r'\bFlags:\s*(?:0x)?([0-9a-fA-F]{1,8})\b', line)
            if match:
                client['outputFlags'] = int(match[1], 16)
    for item in matches:
        del item['indent']
    if not matches:
        return {'status': 'no_matching_client'}
    if any(item != matches[0] for item in matches[1:]):
        return {'status': 'ambiguous'}
    if not matches[0]['active']:
        return {'status': 'inactive'}
    return dict(status='matched', **matches[0])


def _track(af, uid):
    tracks = af.get('tracks', []) if af and af.get('status') == 'matched' else []
    if len(tracks) != 1:
        return {'status': 'ambiguous' if len(tracks) > 1 else 'no_matching_active_track'}
    row = tracks[0]
    keys = ('clientPid', 'trackId', 'portId', 'sessionId')
    if (row.get('clientUid', uid) != uid or
            any(type(row.get(key)) is not int or row[key] < 0 for key in keys) or
            not row['clientPid'] or not row['portId']):
        return {'status': 'unavailable'}
    return dict(status='matched', uid=uid, **{key: row[key] for key in keys})


def collect_track_runtime(adb, uid, active):
    """Pass the untrimmed result of android_audio.audioflinger(raw, uid).

    Use once per newly observed track. Never write raw ps, /proc, policy or
    AudioFlinger dumps to the report. 'matched' at the top refers to the track
    identity bracketing the snapshot. Check each child for availability.
    """
    track = _track(active, uid)
    if track['status'] != 'matched':
        return track

    deadline = time.monotonic() + 8

    def read(*args):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        return adb_cmd(adb, 'shell', *args, optional=True, timeout=min(5, remaining))

    thread = _thread_snapshot(read, uid, track['clientPid'])
    policy = policy_for_track(read('dumpsys', '-t', '3', 'media.audio_policy'),
                              uid, track['portId'], track['sessionId'])
    final = audioflinger(read('dumpsys', '-t', '3', 'media.audio_flinger'), uid)
    final_track = _track(final, uid)
    if final_track != track:
        if final_track['status'] == 'ambiguous':
            return {'status': 'ambiguous'}
        if final['status'] not in ('matched', 'no_matching_active_output'):
            return {'status': 'unavailable'}
        return {'status': 'track_disappeared_or_changed'}
    return dict(track, callbackThread=thread, audioPolicy=policy)
