"""Storage and recovery regression checks using tiny real PNG/MP4 artifacts."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

import generate_dataset as g
from generation_recovery import SampleLock, rename_noreplace


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.paths = {k: self.root / k for k in ('config', 'scene_config', 'action_config', 'template', 'fbx', 'blender')}
        for p in self.paths.values():
            p.write_text('source')
        self.paths['config'].write_text('{}')
        self.paths.update(output_root=self.root / 'dataset', runs_root=self.root / 'logs',
                          bash=Path('/bin/bash'), annotation_shell=Path('run_annotations.sh'),
                          visualize_shell=Path('run_visualize.sh'))
        self.ids = dict(group='S001P003R001A001', run='RUN_TEST', setup='S001',
                        subject='P003', replication='R001', action='A001')
        self.config = dict(dataset_version='0.1', setup={'id': 'S001'}, subject={'id': 'P003'},
                           replication={'id': 'R001'}, action={'id': 'A001', 'name': 'walking'},
                           render={'width': 16, 'height': 16, 'fps': 30}, output={'min_free_bytes': 0},
                           character_transform={'location': [0,0,0], 'rotation_deg': [0,0,0], 'scale': 1},
                           placement_id='start')
        self.context = dict(ids=self.ids, paths=self.paths)
        self.calls = []
        self.fail = None
        self.report = dict(frame_range=[1,2], cameras=[{'name': f'Camera.{i}', 'type':'PERSP'} for i in range(4)])

    def fake(self, command, cwd, log, label):
        self.calls.append(label)
        if label == self.fail:
            raise g.PipelineError('injected failure')
        if label == 'prepare working scene':
            cwd.joinpath('working_scene.blend').write_bytes(b'blend')
            log.parent.joinpath('scene_report.json').write_text(json.dumps(self.report))
        elif label == 'annotations':
            base = cwd.parent.parent / 'BlendMimic3D' / 'P003'
            for folder in ('D3_Positions/walking','D2_Positions/walking','Occlusions/walking','Cameras'):
                (base / folder).mkdir(parents=True, exist_ok=True)
            np.savez(base/'D3_Positions/walking/walking.npz', positions_3d=np.zeros((2,20,3)))
            np.savez(base/'D2_Positions/walking/2D_positions.npz', **{f'Cam_{i}':np.zeros((2,20,2)) for i in range(4)})
            np.savez(base/'Occlusions/walking/occluded_kpt.npz', **{f'Cam_{i}':np.ones((2,20)) for i in range(4)})
            np.savez(base/'Cameras/camera_params_P003.npz', intrinsic_params=[{}]*4, extrinsic_params={'P003':[{}]*4})
            np.savez(base/'Cameras/matrices_P003.npz', K=np.zeros((4,3,3)),RT=np.zeros((4,3,4)),P=np.zeros((4,3,4)),types=['PERSP']*4)
            (base/'subjects.txt').write_text('walking\n')
        elif label.startswith('render '):
            sample = Path(command[command.index('--')+1])
            rgb = sample / label.split()[1] / 'rgb'
            rgb.mkdir(parents=True)
            for i in (1,2):
                cv2.imwrite(str(rgb/f'{i:04}.png'), np.zeros((16,16,3),dtype=np.uint8))
        elif label.startswith('annotate '):
            sample = Path(command[command.index('--img-dir')+1])
            out = sample / label.split()[1] / 'videos/annotated.avi'
            writer = cv2.VideoWriter(str(out),cv2.VideoWriter_fourcc(*'XVID'),30,(16,16))
            for _ in range(2):
                writer.write(np.zeros((16,16,3),dtype=np.uint8))
            writer.release()

    def execute(self):
        with patch.object(g,'run_command',self.fake):
            return g.execute(self.config,self.context)

    def test_camera_failure_resume_and_legacy_skip(self):
        from threading import Barrier

        self.context["camera_workers"] = 4
        self.fail = 'render C004'
        ready = Barrier(4, timeout=5)

        def concurrent_render(command, cwd, log, label):
            if label.startswith("render "):
                ready.wait()
            return self.fake(command, cwd, log, label)

        with patch.object(g, "run_command", concurrent_render):
            with self.assertRaisesRegex(g.PipelineError, "render_C004"):
                g.execute(self.config, self.context)
        self.assertFalse((self.paths['output_root']/self.ids['group']).exists())
        self.assertFalse(any(label.startswith("annotate ") for label in self.calls))
        self.fail = None
        self.context['resume'] = True
        self.context["camera_workers"] = 1
        self.calls.clear()
        target = self.execute()
        self.assertNotIn('render C001',self.calls)
        self.assertIn('render C004',self.calls)
        self.assertTrue(g.check_published_sample(self.config,self.context))
        self.assertFalse((self.paths['runs_root']/'RUN_TEST/work').exists())
        self.assertEqual(len(list(target.rglob('*.png'))),8)

    def test_source_change_refuses_resume(self):
        self.fail = 'render C004'
        with self.assertRaises(g.PipelineError): self.execute()
        self.paths['fbx'].write_text('changed')
        self.context['resume'] = True
        with self.assertRaisesRegex(g.PipelineError,'mismatch'): self.execute()

    def test_regenerate_waits_for_explicit_publish(self):
        old = self.paths['output_root']/self.ids['group']
        old.mkdir(parents=True)
        (old/'marker').write_text('old')
        self.context['regenerate'] = True
        candidate = self.execute()
        self.assertTrue(candidate.is_dir())
        self.assertTrue((old/'marker').exists())
        self.context.update(regenerate=False,publish_candidate=True,archive_existing=True)
        self.execute()
        self.assertTrue((self.paths['output_root']/'.archive'/f"{self.ids['group']}_RUN_TEST"/'marker').exists())
        self.assertTrue((old/'metadata.json').exists())

    def test_failed_regenerate_can_resume_while_old_sample_exists(self):
        old = self.paths['output_root']/self.ids['group']
        old.mkdir(parents=True)
        (old/'marker').write_text('old')
        self.context['regenerate'] = True
        self.fail = 'render C004'
        with self.assertRaises(g.PipelineError): self.execute()
        self.fail = None
        self.context.update(regenerate=False,resume=True)
        candidate = self.execute()
        self.assertTrue(candidate.is_dir())
        self.assertEqual((old/'marker').read_text(),'old')

    def test_no_replace_even_empty_directory(self):
        src,dst = self.root/'src',self.root/'dst'
        src.mkdir(); dst.mkdir()
        with self.assertRaises(FileExistsError): rename_noreplace(src,dst)
        self.assertTrue(src.exists())

    def test_lock_conflict_and_kernel_release(self):
        path = self.root/'lock'
        with SampleLock(path):
            with self.assertRaises(RuntimeError):
                with SampleLock(path): pass
        with SampleLock(path): pass

    def test_low_disk_space_fails_before_blender(self):
        self.config['output']['min_free_bytes'] = 10**30
        with self.assertRaisesRegex(g.PipelineError,'free space'): self.execute()
        self.assertFalse(self.calls)

    def test_video_failure_does_not_rerender(self):
        self.fail = 'annotate C004'
        with self.assertRaises(g.PipelineError): self.execute()
        self.fail = None
        self.context['resume'] = True
        self.calls.clear()
        self.execute()
        self.assertFalse(any(x.startswith('render ') for x in self.calls))

    def test_validation_failure_keeps_rgb(self):
        with patch.object(g,'validate_staged_sample',side_effect=g.PipelineError('invalid')):
            with self.assertRaises(g.PipelineError): self.execute()
        self.context['resume'] = True
        self.calls.clear()
        self.execute()
        self.assertFalse(self.calls)

    def test_publication_failure_can_resume_without_generation(self):
        actual = g.rename_noreplace
        def fail_publish(src,dst):
            if src.name == 'sample': raise OSError('injected publish failure')
            return actual(src,dst)
        with patch.object(g,'rename_noreplace',side_effect=fail_publish):
            with self.assertRaises(OSError): self.execute()
        self.context['resume'] = True
        self.calls.clear()
        self.execute()
        self.assertFalse(self.calls)

    def test_archive_rollback_on_publication_failure(self):
        old = self.paths['output_root']/self.ids['group']
        old.mkdir(parents=True)
        (old/'marker').write_text('old')
        self.context['regenerate'] = True
        self.execute()
        self.context.update(regenerate=False,publish_candidate=True,archive_existing=True)
        actual = g.rename_noreplace
        def fail_publish(src,dst):
            if src.name == 'sample': raise OSError('injected')
            return actual(src,dst)
        with patch.object(g,'rename_noreplace',side_effect=fail_publish):
            with self.assertRaises(OSError): self.execute()
        self.assertEqual((old/'marker').read_text(),'old')

    def test_corrupt_checkpoint_and_camera_frames_rejected(self):
        self.fail = 'render C004'
        with self.assertRaises(g.PipelineError): self.execute()
        stage = self.paths['output_root']/'.staging'/f"{self.ids['group']}_RUN_TEST"
        (stage/'sample/C001/rgb/0001.png').write_bytes(b'not a PNG')
        self.context['resume'] = True
        with self.assertRaises(g.PipelineError): self.execute()
        (stage/'state.json').write_text('{}')
        with self.assertRaises(g.PipelineError): self.execute()

    def test_cleanup_failure_does_not_unpublish(self):
        real = g.shutil.rmtree
        def fail_workspace(path, *args, **kwargs):
            if Path(path).name == 'workspace': raise OSError('locked')
            return real(path, *args, **kwargs)
        with patch.object(g.shutil,'rmtree',side_effect=fail_workspace):
            target = self.execute()
        self.assertTrue((target/'metadata.json').exists())

    def test_no_rgb_or_video_copy(self):
        actual = g.shutil.copy2
        def guarded(src,dst):
            self.assertNotIn(Path(src).suffix,('.png','.mp4','.avi'))
            return actual(src,dst)
        with patch.object(g.shutil,'copy2',side_effect=guarded): self.execute()

    def test_real_visualization_shell_consumes_canonical_rgb(self):
        import subprocess
        self.paths['visualize_shell'] = g.PROJECT_ROOT/'run_visualize.sh'
        original = self.fake
        def with_real_visualizer(command,cwd,log,label):
            if label.startswith('annotate '):
                result = subprocess.run(command,cwd=cwd,capture_output=True,text=True)
                self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            else:
                original(command,cwd,log,label)
        with patch.object(g,'run_command',side_effect=with_real_visualizer):
            target = g.execute(self.config,self.context)
        self.assertTrue((target/'C004/videos/annotated.avi').exists())

    def test_windows_path_conversion(self):
        blender = Path('/mnt/c/blender.exe')
        with patch.object(g,'blender_path',side_effect=lambda b,p:'WIN:'+str(p)):
            cmd = g.blender_command(blender,Path('/scene.blend'),Path('export_image.py'),['/sample','--canonical'])
        self.assertEqual(cmd[cmd.index('--')+1],'WIN:/sample')

    def test_config_and_scene_changes_reject_resume(self):
        self.fail = 'render C004'
        with self.assertRaises(g.PipelineError): self.execute()
        self.context['resume'] = True
        self.config['render']['fps'] = 25
        with self.assertRaisesRegex(g.PipelineError,'mismatch'): self.execute()
        self.config['render']['fps'] = 30
        self.paths['template'].write_text('different scene')
        with self.assertRaisesRegex(g.PipelineError,'mismatch'): self.execute()

    def test_cross_filesystem_and_unsupported_rename_fail(self):
        from unittest.mock import Mock
        src,dst = Mock(),Mock()
        src.stat.return_value.st_dev = 1
        dst.parent.stat.return_value.st_dev = 2
        with self.assertRaises(OSError): rename_noreplace(src,dst)

    def test_live_log_is_written_before_child_exit(self):
        import sys
        import threading
        import time
        log = self.root/'live.log'
        errors = []
        def run():
            try:
                g.run_command([sys.executable,'-u','-c',
                               "import time; print('first',flush=True); time.sleep(1)"],self.root,log,'live')
            except BaseException as exc: errors.append(exc)
        thread = threading.Thread(target=run)
        thread.start()
        deadline = time.monotonic()+0.8
        while time.monotonic() < deadline:
            if log.exists() and 'first' in log.read_text(): break
            time.sleep(0.02)
        visible = log.exists() and 'first' in log.read_text()
        alive = thread.is_alive()
        thread.join()
        self.assertTrue(visible and alive)
        self.assertFalse(errors)

    def test_done_publication_missing_dataset_is_error(self):
        self.execute()
        import shutil
        shutil.rmtree(self.paths['output_root']/self.ids['group'])
        self.context['resume'] = True
        with self.assertRaisesRegex(g.PipelineError,'published sample is missing'): self.execute()

    def test_completed_video_with_missing_checkpoint_is_reused(self):
        self.fail = 'annotate C002'
        with self.assertRaises(g.PipelineError): self.execute()
        stage = self.paths['output_root']/'.staging'/f"{self.ids['group']}_RUN_TEST"
        state_path = stage/'state.json'
        state = json.loads(state_path.read_text())
        state['stages']['annotated_C001'] = {'status':'running'}
        state_path.write_text(json.dumps(state))
        self.context['resume'] = True
        self.fail = None
        self.calls.clear()
        self.execute()
        self.assertNotIn('annotate C001',self.calls)


if __name__ == '__main__':
    unittest.main()
