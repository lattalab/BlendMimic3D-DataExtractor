#!/usr/bin/env python3
"""Compare identical camera workloads with 1, 2 and 4 Blender processes."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
import shlex

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import generate_dataset as g


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--blend', required=True, type=Path)
    parser.add_argument('--scene-report', required=True, type=Path)
    parser.add_argument('--blender', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--frame-start', type=int, default=1)
    parser.add_argument('--frame-end', type=int, default=3)
    parser.add_argument('--fps', type=int, default=30)
    parser.add_argument('--width', type=int, default=1920)
    parser.add_argument('--height', type=int, default=1080)
    return parser.parse_args()


def require_idle():
    """Refuse to compete with existing Windows Blender or Linux controllers."""
    ps = subprocess.run(['ps','-eo','args'],capture_output=True,text=True,check=True).stdout
    for line in ps.splitlines():
        try:
            names = {Path(token).name for token in shlex.split(line)}
        except ValueError:
            continue
        if names & {'generate_dataset.py','run.sh','run_annotations.sh','run_visualize.sh','blender'}:
            raise RuntimeError('active dataset controller detected')
    windows = '/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe'
    result = subprocess.run([windows,'-NoProfile','-NonInteractive','-Command',
        "@(Get-Process blender -ErrorAction SilentlyContinue).Count"], capture_output=True,text=True,check=True)
    if int(result.stdout.strip()):
        raise RuntimeError('active Windows Blender detected; benchmark refused')


def benchmark(args, launch=None):
    """Keep camera indices and total workload identical across concurrency groups."""
    report = json.loads(args.scene_report.read_text())
    cameras = report['cameras']
    if len(cameras) != 4 or [c['name'] for c in cameras] != sorted(set(c['name'] for c in cameras)):
        raise ValueError('benchmark requires four unique sorted cameras')
    start,end = report['frame_range']
    if not start <= args.frame_start <= args.frame_end <= end:
        raise ValueError('benchmark frame range exceeds the working scene')
    args.output.mkdir(parents=True, exist_ok=False)
    summary = {'working_blend_sha256':g.file_sha256(args.blend),
               'export_script_sha256':g.file_sha256(g.PROJECT_ROOT/'export_image.py'),
               'cameras':cameras,'frames':[args.frame_start,args.frame_end],
               'resolution':[args.width,args.height], 'groups':[]}
    stop = threading.Event()
    samples = []
    def monitor():
        executable = shutil.which('nvidia-smi')
        if not executable and Path('/usr/lib/wsl/lib/nvidia-smi').is_file():
            executable = '/usr/lib/wsl/lib/nvidia-smi'
        if not executable: return
        while not stop.is_set():
            try:
                p = subprocess.run([executable,'--query-gpu=timestamp,memory.used,utilization.gpu',
                    '--format=csv,noheader,nounits'],capture_output=True,text=True,timeout=5)
                samples.append({'elapsed':time.monotonic()-origin,'reading':p.stdout.strip()})
            except (OSError,subprocess.TimeoutExpired): return
            stop.wait(1)
    origin = time.monotonic()
    thread = threading.Thread(target=monitor,daemon=True)
    thread.start()
    def render(group,index):
        directory = args.output/f'concurrency_{group}'/f'process_{index}'
        directory.mkdir(parents=True)
        command = g.blender_command(args.blender,args.blend,g.PROJECT_ROOT/'export_image.py',[
            str(directory),'--canonical','--camera-index',str(index),'--frame-start',str(args.frame_start),
            '--frame-end',str(args.frame_end),'--strict-gpu'])
        before = time.monotonic()
        try:
            if launch:
                launch(command,directory,index,args)
            else:
                with (directory/'blender.log').open('w') as handle:
                    subprocess.run(command,stdout=handle,stderr=subprocess.STDOUT,check=True)
            rgb = directory/f'C{index+1:03d}'/'rgb'
            frames = g.rgb_frames(rgb,args.frame_start,args.frame_end)
            for path in frames:
                image = g.cv2.imread(str(path))
                if image is None or image.shape[:2] != (args.height,args.width):
                    raise ValueError(f'invalid output: {path}')
            return {'camera':index,'seconds':time.monotonic()-before,'status':'PASS'}
        except Exception as exc:
            return {'camera':index,'seconds':time.monotonic()-before,'status':'FAIL','error':str(exc)}
    try:
        for count in (1,2,4):
            before = time.monotonic()
            print(f'START concurrency={count}',flush=True)
            with ThreadPoolExecutor(max_workers=count) as pool:
                results = list(pool.map(lambda index:render(count,index),range(4)))
            summary['groups'].append({'concurrency':count,'seconds':time.monotonic()-before,
                                     'start_elapsed':before-origin,'end_elapsed':time.monotonic()-origin,
                                     'cameras':results})
            print(f'DONE concurrency={count} elapsed={time.monotonic()-before:.2f}s',flush=True)
            (args.output/'summary.json').write_text(json.dumps(summary,indent=2))
    finally:
        stop.set()
        thread.join(6)
        summary['gpu_samples'] = samples
        for group in summary['groups']:
            readings = []
            for sample in samples:
                if group['start_elapsed'] <= sample['elapsed'] <= group['end_elapsed']:
                    for line in sample['reading'].splitlines():
                        try:
                            fields = line.split(',')
                            readings.append((float(fields[-2]),float(fields[-1])))
                        except (ValueError,IndexError):
                            continue
            group['peak_gpu_memory_mib'] = max((v[0] for v in readings),default=None)
            group['peak_gpu_utilization_percent'] = max((v[1] for v in readings),default=None)
        summary['source_unchanged'] = g.file_sha256(args.blend) == summary['working_blend_sha256']
        (args.output/'summary.json').write_text(json.dumps(summary,indent=2))
    return summary


def main():
    args = arguments()
    require_idle()
    summary = benchmark(args)
    return int(not summary['source_unchanged'] or
               any(c['status'] != 'PASS' for group in summary['groups'] for c in group['cameras']))


if __name__ == '__main__':
    raise SystemExit(main())
