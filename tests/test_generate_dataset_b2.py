"""Phase B2 checks with synthetic scene/action files and mocked Blender outputs."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

import generate_dataset as generator


BASH = shutil.which("bash")


@unittest.skipUnless(BASH and os.name == "posix", "WSL Bash is required")
class SingleSampleWorkspaceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="blendmimic-b2-with-spaces-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        scene_file = self.root / "clean scene.blend"
        scene_file.write_bytes(b"unchanged clean template")
        self.template_bytes = scene_file.read_bytes()
        action_dir = self.root / "animated character with spaces"
        action_dir.mkdir()
        for replication in ("R001", "R002"):
            (action_dir / f"P001A001{replication}.fbx").write_bytes(replication.encode())
        self.blender = self.root / "mock blender"
        self.blender.write_text("mock executable")
        self.scene_path = self.root / "scene.yaml"
        self.action_path = self.root / "action.yaml"
        self.scene_path.write_text(json.dumps({
            "id": "S001", "name": "Test Scene", "scene_file": str(scene_file),
            "placements": {"entry": {
                "location": [1, 2, 3], "rotation_deg": [0, 0, 90], "scale": 1,
            }},
        }), encoding="utf-8")
        self.action_path.write_text(json.dumps({
            "id": "A001", "name": "walking", "actor_count": 1,
            "interaction_type": "none",
            "assets": {"animated_fbx_dir": str(action_dir)},
            "start_points": {"S001": "entry"},
        }), encoding="utf-8")
        self.calls: list[tuple[str, list[str], Path]] = []
        self.actual_run_command = generator.run_command

    def request(self, replication: str) -> Path:
        """Write one request using shared scene/action configs and legacy subject P001."""
        request = {
            "dataset_version": "0.1", "run_id": f"RUN_{replication}",
            "scene_config": str(self.scene_path),
            "action_config": str(self.action_path),
            "subject": {"id": "P001"}, "replication": {"id": replication},
            "render": {"enabled": True, "width": 64, "height": 48, "fps": 24},
            "videos": {"enabled": True},
            "pipeline": {
                "blender_executable": str(self.blender),
                "armature_name": "GeneratedCharacter", "joint_id": "",
            },
            "output": {
                "root": str(self.root / "dataset"),
                "runs_root": str(self.root / "runs"),
                "overwrite": False, "save_working_blend": True,
            },
        }
        path = self.root / f"request_{replication}.yaml"
        path.write_text(json.dumps(request), encoding="utf-8")
        return path

    def mock_blender(self, command: list[str], cwd: Path, log_path: Path, label: str) -> None:
        """Provide Blender artifacts at the exact paths passed by the controller."""
        self.calls.append((label, command, cwd))
        if label == "prepare working scene":
            self.assertEqual(Path(command[command.index("--python") + 1]), generator.PROJECT_ROOT / "prepare_scene.py")
            options = command[command.index("--") + 1:]
            working_blend = Path(options[options.index("--output") + 1])
            self.assertEqual(working_blend.parent, cwd)
            working_blend.write_bytes(b"synthetic working scene")
            report = Path(options[options.index("--report") + 1])
            report.write_text(json.dumps({
                "frame_range": [11, 42],
                "cameras": [{"name": "Camera_0", "type": "PERSP"}],
            }), encoding="utf-8")
        elif label == "annotations":
            self.assertEqual(Path(command[0]), Path(BASH).resolve())
            self.assertEqual(Path(command[1]), generator.PROJECT_ROOT / "run_annotations.sh")
            working_blend = Path(command[command.index("--blend-file") + 1])
            self.assertEqual(working_blend.parent, cwd)
            self.assertEqual(command[command.index("--subject") + 1], "P001")
            legacy = (cwd / ".." / ".." / "BlendMimic3D" / "P001").resolve()
            self.assertEqual(legacy, cwd.parent.parent / "BlendMimic3D" / "P001")
            tag = 1 if "R001" in str(log_path) else 2
            action = "walking"
            pose3d = legacy / "D3_Positions" / action
            pose3d.mkdir(parents=True)
            np.savez_compressed(pose3d / f"{action}.npz", positions_3d=np.full((32, 20, 3), tag))
            cameras = legacy / "Cameras"
            cameras.mkdir()
            np.savez(cameras / "camera_params_P001.npz",
                     intrinsic_params=np.array([{"tag": tag}], dtype=object),
                     extrinsic_params={"P001": [{"tag": tag}]})
            np.savez(cameras / "matrices_P001.npz",
                     K=np.full((1, 3, 3), tag), RT=np.full((1, 3, 4), tag),
                     P=np.full((1, 3, 4), tag), types=["PERSP"])
            pose2d = legacy / "D2_Positions" / action
            pose2d.mkdir(parents=True)
            np.savez_compressed(pose2d / "2D_positions.npz", Cam_0=np.full((32, 20, 2), tag))
            occlusions = legacy / "Occlusions" / action
            occlusions.mkdir(parents=True)
            np.savez_compressed(occlusions / "occluded_kpt.npz", Cam_0=np.full((32, 20), tag))
            (legacy / "subjects.txt").write_text(f"{action}\n", encoding="utf-8")
        elif label == "render C001":
            sample = Path(command[command.index("--") + 1])
            images = sample / "C001/rgb"
            images.mkdir(parents=True)
            for frame in range(11,43):
                cv2.imwrite(str(images / f"{frame:04d}.png"), np.full((48,64,3),frame,dtype=np.uint8))
        elif label == "annotate C001":
            sample = Path(command[command.index("--img-dir")+1])
            output = sample / "C001/videos/annotated.avi"
            writer = cv2.VideoWriter(str(output), cv2.VideoWriter_fourcc(*"XVID"),24,(64,48))
            for frame in range(11,43):
                writer.write(np.full((48,64,3),frame,dtype=np.uint8))
            writer.release()
        else:
            self.fail(f"unexpected external stage: {label}")

    def test_two_samples_use_independent_legacy_paths(self) -> None:
        first_request = self.request("R001")
        second_request = self.request("R002")
        with patch.object(generator, "run_command", side_effect=self.mock_blender):
            for replication, request in (("R001", first_request), ("R002", second_request)):
                config, context = generator.load_and_validate_config(request)
                self.assertEqual(config["character_transform"]["location"], [1.0, 2.0, 3.0])
                self.assertEqual(config["placement_id"], "entry")
                self.assertEqual(context["paths"]["fbx"].name, f"P001A001{replication}.fbx")
                output = generator.execute(config, context)
                self.assertEqual(output.name, f"S001P001{replication}A001")

        first = self.root / "dataset" / ".staging" / "S001P001R001A001_RUN_R001" / "workspace" / "BlendMimic3D" / "P001"
        second = self.root / "dataset" / ".staging" / "S001P001R002A001_RUN_R002" / "workspace" / "BlendMimic3D" / "P001"
        self.assertNotEqual(first.resolve(), second.resolve())
        for tag, legacy, replication in ((1, first, "R001"), (2, second, "R002")):
            with np.load(legacy / "D3_Positions" / "walking" / "walking.npz") as archive:
                self.assertEqual(int(archive["positions_3d"][0, 0, 0]), tag)
            self.assertEqual((legacy / "subjects.txt").read_text(), "walking\n")
            self.assertEqual((self.root / "runs" / f"RUN_{replication}" / "scene_config.yaml").read_text(),
                             self.scene_path.read_text())
            saved_request = generator.yaml.safe_load(
                (self.root / "runs" / f"RUN_{replication}" / "config.yaml").read_text(encoding="utf-8")
            )
            self.assertEqual(saved_request["replication"]["id"], replication)
            with np.load(self.root / "dataset" / f"S001P001{replication}A001" / "C001" /
                         "annotations" / "pose2d.npz") as archive:
                self.assertEqual(int(archive["positions_2d"][0, 0, 0]), tag)
            sample = self.root / "dataset" / f"S001P001{replication}A001"
            self.assertTrue((sample / "C001" / "videos" / "original.mp4").is_file())
            self.assertTrue((sample / "C001" / "videos" / "annotated.avi").is_file())
            self.assertFalse((sample / "validation.json").exists())
            self.assertEqual(json.loads((self.root / "runs" / f"RUN_{replication}" / "validation.json").read_text())["status"], "PASS")
        self.assertEqual((self.root / "clean scene.blend").read_bytes(), self.template_bytes)
        self.assertEqual([label for label, _, _ in self.calls].count("annotations"), 2)

    def test_dry_run_and_existing_output_do_not_write(self) -> None:
        request = self.request("R001")
        result = subprocess.run([sys.executable, str(generator.PROJECT_ROOT / "generate_dataset.py"),
                                 "--config", str(request), "--dry-run"],
                                cwd=generator.PROJECT_ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.root / "runs").exists())
        self.assertFalse((self.root / "dataset").exists())
        config, context = generator.load_and_validate_config(request)
        target = self.root / "dataset" / "S001P001R001A001"
        target.mkdir(parents=True)
        (target / "keep.txt").write_text("existing", encoding="utf-8")
        with self.assertRaisesRegex(generator.PipelineError, "target already exists"):
            generator.execute(config, context)
        self.assertEqual((target / "keep.txt").read_text(), "existing")
        self.assertFalse((self.root / "runs").exists())

    def test_annotation_failure_keeps_run_for_debugging_without_publishing(self) -> None:
        request = self.request("R001")
        config, context = generator.load_and_validate_config(request)

        def fail_annotations(command: list[str], cwd: Path, log_path: Path, label: str) -> None:
            if label == "annotations":
                raise generator.PipelineError("mock Blender annotation failure")
            self.mock_blender(command, cwd, log_path, label)

        with patch.object(generator, "run_command", side_effect=fail_annotations):
            with self.assertRaisesRegex(generator.PipelineError, "annotation failure"):
                generator.execute(config, context)
        self.assertFalse((self.root / "dataset" / "S001P001R001A001").exists())
        self.assertTrue((self.root / "runs" / "RUN_R001" / "config.yaml").is_file())
        self.assertTrue((self.root / "dataset" / ".staging" / "S001P001R001A001_RUN_R001" / "workspace" / "preprocessing" /
                         "BlendMimic3D-DataExtractor" / "working_scene.blend").is_file())

    def test_inconsistent_2d_frame_count_is_not_published(self) -> None:
        request = self.request("R001")
        config, context = generator.load_and_validate_config(request)

        def inconsistent_annotations(command: list[str], cwd: Path, log_path: Path, label: str) -> None:
            self.mock_blender(command, cwd, log_path, label)
            if label == "annotations":
                source = cwd.parent.parent / "BlendMimic3D" / "P001" / "D2_Positions" / "walking" / "2D_positions.npz"
                np.savez_compressed(source, Cam_0=np.zeros((31, 20, 2)))

        with patch.object(generator, "run_command", side_effect=inconsistent_annotations):
            with self.assertRaisesRegex(generator.PipelineError, "annotation shape mismatch"):
                generator.execute(config, context)
        self.assertFalse((self.root / "dataset" / "S001P001R001A001").exists())
        report = json.loads((self.root / "runs" / "RUN_R001" / "validation.json").read_text())
        self.assertEqual(report["status"], "FAIL")

    def test_unknown_placement_and_missing_fbx_fail_preflight(self) -> None:
        request = self.request("R001")
        data = json.loads(request.read_text())
        data["placement"] = "unknown"
        request.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(generator.PipelineError, "placement"):
            generator.load_and_validate_config(request)
        del data["placement"]
        action_data = json.loads(self.action_path.read_text())
        action_data["start_points"]["S001"] = "unknown"
        self.action_path.write_text(json.dumps(action_data), encoding="utf-8")
        with self.assertRaisesRegex(generator.PipelineError, "placement"):
            generator.load_and_validate_config(request)
        action_data["start_points"]["S001"] = "entry"
        self.action_path.write_text(json.dumps(action_data), encoding="utf-8")
        data["replication"]["id"] = "R003"
        request.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(generator.PipelineError, "fbx file does not exist"):
            generator.load_and_validate_config(request)

    def test_existing_run_record_is_never_reused(self) -> None:
        request = self.request("R001")
        run_dir = self.root / "runs" / "RUN_R001"
        run_dir.mkdir(parents=True)
        marker = run_dir / "keep.txt"
        marker.write_text("prior run", encoding="utf-8")
        config, context = generator.load_and_validate_config(request)
        with self.assertRaisesRegex(generator.PipelineError, "run already exists"):
            generator.execute(config, context)
        result = subprocess.run([sys.executable, str(generator.PROJECT_ROOT / "generate_dataset.py"),
                                 "--config", str(request), "--dry-run"],
                                cwd=generator.PROJECT_ROOT, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("run record already exists", result.stderr)
        self.assertEqual(marker.read_text(), "prior run")

    def test_batch_overrides_select_one_fbx_and_scene_placement(self) -> None:
        request = self.request("R001")
        second_scene = self.root / "second scene.yaml"
        second_scene.write_text(json.dumps({
            "id": "S002", "scene_file": str(self.root / "clean scene.blend"),
            "placements": {"second_entry": {
                "location": [9, 0, 0], "rotation_deg": [0, 0, 0], "scale": 1,
            }},
        }), encoding="utf-8")
        action = json.loads(self.action_path.read_text())
        action["start_points"]["S002"] = "second_entry"
        self.action_path.write_text(json.dumps(action), encoding="utf-8")
        fbx = self.root / "animated character with spaces" / "P001A001R002.fbx"
        config, context = generator.load_and_validate_config(
            request, second_scene, self.action_path, fbx,
            "RUN_S002P001R002A001_BATCH_TEST",
        )
        self.assertEqual(context["ids"]["group"], "S002P001R002A001")
        self.assertEqual(context["paths"]["fbx"], fbx)
        self.assertEqual(config["placement_id"], "second_entry")
        self.assertEqual(config["character_transform"]["location"], [9.0, 0.0, 0.0])
        with self.assertRaisesRegex(generator.PipelineError, "action ID does not match"):
            generator.load_and_validate_config(
                request, second_scene, self.action_path,
                fbx.with_name("P001A002R002.fbx"), "RUN_BAD",
            )

    def test_windows_blender_receives_windows_paths_from_wsl(self) -> None:
        """Convert every file argument crossing from WSL into Blender.exe."""
        if not shutil.which("wslpath") or not str(generator.PROJECT_ROOT).startswith("/mnt/"):
            self.skipTest("WSL mounted repository is required")
        blender = Path("/mnt/c/Program Files/Blender Foundation/Blender 5.1/blender.exe")
        command = generator.blender_command(
            blender, generator.PROJECT_ROOT / "assets/scene_templates/S001_Industrial_Loft.blend",
            generator.PROJECT_ROOT / "prepare_scene.py",
            ["--fbx", str(generator.PROJECT_ROOT / "assets/animated_character/A001_walking/P001A001R001.fbx"),
             "--output", str(generator.PROJECT_ROOT / "runs/example/work/working_scene.blend"),
             "--report", str(generator.PROJECT_ROOT / "runs/example/scene_report.json")],
        )
        for value in (command[2], command[6], command[9], command[11], command[13]):
            self.assertTrue(value.startswith("C:\\"), value)
            self.assertNotIn("/mnt/c", value)


if __name__ == "__main__":
    unittest.main()
