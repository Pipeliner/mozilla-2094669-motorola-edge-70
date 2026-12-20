#!/usr/bin/env python3
"""Run the three-open, never-playing Edge 70 reproduction, or summarize a saved run."""
import argparse
import datetime
import json
import subprocess
import sys
from pathlib import Path

RATES_APK = 'opensl-allocation-rates.apk'

def summarize(report):
    """Require three complete owner-matched system lifetimes before classifying an experiment."""
    rows = []
    trials = report.get('trials', [])
    if report.get('status') != 'completed' or len(trials) != 3:
        return ['Incomplete experiment: ' + report.get('reason', 'three completed opens required')], False
    for trial, expected in zip(trials, [('deep',48000),('fast',24000),('deep',48000)]):
        ready = trial.get('ready', {})
        measurements = trial.get('metrics', {})
        if (trial.get('status') != 'completed' or (ready.get('requestedMode'), ready.get('sampleRateHz')) != expected
                or measurements.get('status') != 'matched' or measurements.get('observedStartCount') != 0
                or not measurements.get('hasDestructor')):
            return ['Could not verify the three expected stopped track lifetimes.'], False
        create = measurements['create']
        original = create['originalFlags']
        granted = create['flags']
        frames = create['frameCount']
        rows.append((ready['sampleRateHz'], original, granted, frames))
    def display(flags):
        return '+'.join(f.replace('AUDIO_OUTPUT_FLAG_', '') for f in flags)

    lines = []
    for rate, original, granted, frames in rows:
        lines.append(f'{rate} Hz   {display(original)} -> {display(granted)}   {frames} frames')
    deep = ['AUDIO_OUTPUT_FLAG_DEEP_BUFFER']
    fast = {'AUDIO_OUTPUT_FLAG_FAST','AUDIO_OUTPUT_FLAG_RAW'}
    match = (rows[0][1]==deep and rows[0][2]==deep and set(rows[1][1])==fast and rows[2][1]==deep
             and set(rows[2][2])==fast and rows[2][3]<rows[0][3])
    lines.append('Deep-to-fast change reproduced.' if match else 'Deep-to-fast change not established in this run.')
    return lines, True

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--report',type=Path,help='summarize saved run.json without ADB')
    ap.add_argument('--adb',default='adb',help='Android platform-tools adb executable')
    ap.add_argument('--serial',help='select one authorized phone')
    ap.add_argument('--build-dir', type=Path, default=Path(__file__).resolve().parent/'out',
                    help='directory containing the locally built APK and SHA256SUMS')
    args=ap.parse_args()
    root=Path(__file__).resolve().parent
    if args.report:
        report_path=args.report
        code=0
    else:
        if not (args.build_dir/'SHA256SUMS').is_file():
            ap.error('missing local build digest. Run ./build.sh or pass --build-dir PATH.')
        sums=dict((name,sha) for sha,name in (ln.split() for ln in (args.build_dir/'SHA256SUMS').read_text().splitlines()))
        now=datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
        out=Path.cwd()/('edge70-silent-'+now)
        argv=[sys.executable,str(root/'usb/silent_allocations.py'),'--package','org.mozilla.audiocreate.rates',
              '--sequence','rate-control','--apk',str(args.build_dir/RATES_APK),'--sha256',sums[RATES_APK],
              '--out',str(out),'--uninstall','--adb',args.adb]
        if args.serial: argv+=['--serial',args.serial]
        code=subprocess.run(argv,check=False).returncode
        report_path=out/'run.json'
    if not report_path.is_file():
        ap.exit(code or 1,'No run report was produced.\n')
    lines,complete=summarize(json.loads(report_path.read_text()))
    print(*lines,sep='\n')
    print('Report:', report_path)
    return code or (0 if complete else 1)

if __name__=='__main__':
    sys.exit(main())
