"""Exercise scheduling and output isolation without Blender or a GPU."""

import argparse
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import os
import subprocess
from unittest.mock import patch

import cv2
import numpy as np

spec = importlib.util.spec_from_file_location('benchmark',Path(__file__).resolve().parents[1]/'scripts/benchmark_cameras.py')
b = importlib.util.module_from_spec(spec)
spec.loader.exec_module(b)


class BenchmarkTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get('BLENDMIMIC_GPU_SMOKE_ROOT'), 'explicit GPU smoke opt-in required')
    def test_real_three_frame_gpu_smoke(self):
        b.require_idle()
        with tempfile.TemporaryDirectory(prefix='blendmimic-gpu-smoke-',dir=os.environ['BLENDMIMIC_GPU_SMOKE_ROOT']) as folder:
            root = Path(folder)
            blender = Path('/mnt/c/Program Files/Blender Foundation/Blender 5.1/blender.exe')
            scene = b.g.PROJECT_ROOT/'assets/scene_templates/S001_Industrial_Loft.blend'
            fbx = b.g.PROJECT_ROOT/'assets/animated_character/A001_walking/P003A001R001.fbx'
            before = (b.g.file_sha256(scene),b.g.file_sha256(fbx))
            command = b.g.blender_command(blender,scene,b.g.PROJECT_ROOT/'prepare_scene.py',[
                '--fbx',str(fbx),'--output',str(root/'working.blend'),'--report',str(root/'report.json'),
                '--armature-name','GeneratedCharacter','--location','0','0','0',
                '--rotation-deg','0','0','90','--scale','1','--width','1920','--height','1080','--fps','30'])
            with (root/'prepare.log').open('w') as handle:
                subprocess.run(command,stdout=handle,stderr=subprocess.STDOUT,check=True)
            args = argparse.Namespace(blend=root/'working.blend',scene_report=root/'report.json',blender=blender,
                output=root/'benchmark',frame_start=1,frame_end=3,width=1920,height=1080)
            b.require_idle()
            summary = b.benchmark(args)
            print('GPU_SMOKE_RESULT',json.dumps(summary),flush=True)
            self.assertEqual(before,(b.g.file_sha256(scene),b.g.file_sha256(fbx)))
            self.assertTrue(all(c['status']=='PASS' for group in summary['groups'] for c in group['cameras']))

    def test_equal_workload_isolated_outputs_and_failure_report(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            blend = root/'working.blend'
            blend.write_bytes(b'mock')
            report = root/'report.json'
            report.write_text(json.dumps({'frame_range':[1,181],
                'cameras':[{'name':f'Camera{i}','type':'PANO'} for i in range(4)]}))
            args = argparse.Namespace(blend=blend,scene_report=report,blender=Path('/fake/blender'),
                output=root/'output',frame_start=1,frame_end=3,width=16,height=16)
            calls = []
            def launch(command,directory,index,args):
                calls.append(str(directory))
                if 'concurrency_2' in str(directory) and index == 3:
                    raise RuntimeError('mock GPU OOM')
                rgb = directory/f'C{index+1:03d}'/'rgb'
                rgb.mkdir(parents=True)
                for frame in range(1,4):
                    cv2.imwrite(str(rgb/f'{frame:04}.png'),np.zeros((16,16,3),dtype=np.uint8))
            with patch.object(b.shutil,'which',return_value=None):
                summary = b.benchmark(args,launch)
            self.assertEqual(len(set(calls)),12)
            self.assertEqual([g['concurrency'] for g in summary['groups']],[1,2,4])
            self.assertEqual(sum(c['status']=='FAIL' for g in summary['groups'] for c in g['cameras']),1)
            self.assertTrue((args.output/'summary.json').exists())


if __name__ == '__main__': unittest.main()
