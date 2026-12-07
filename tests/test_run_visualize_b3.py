"""Strict rendering/visualization shell tests with a fake Blender executable."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np


ROOT = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")


@unittest.skipUnless(BASH and os.name == "posix", "WSL Bash is required")
class VisualizationShellTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="blendmimic-b3-with-spaces-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.work = self.root / "RUN_001" / "work"
        self.blend_dir = self.work / "preprocessing" / "BlendMimic3D-DataExtractor"
        self.blend_dir.mkdir(parents=True)
        self.blend = self.blend_dir / "working scene.blend"
        self.blend.touch()
        self.legacy = self.work / "BlendMimic3D" / "P001"
        (self.legacy / "D2_Positions" / "walking").mkdir(parents=True)
        (self.legacy / "Occlusions" / "walking").mkdir(parents=True)
        (self.legacy / "subjects.txt").write_text("walking\n", encoding="utf-8")
        np.savez_compressed(self.legacy / "D2_Positions" / "walking" / "2D_positions.npz",
                            Cam_0=np.full((3, 20, 2), 12.0))
        np.savez_compressed(self.legacy / "Occlusions" / "walking" / "occluded_kpt.npz",
                            Cam_0=np.ones((3, 20)))
        self.images = self.work / "images" / "Cam_0"
        self.images.mkdir(parents=True)
        for frame in (11, 12, 13):
            self.assertTrue(cv2.imwrite(str(self.images / f"{frame:04d}.png"),
                                        np.full((48, 64, 3), frame, dtype=np.uint8)))
        self.blender = self.root / "fake blender with spaces.sh"
        self.blender.write_text("#!/usr/bin/env bash\nprintf 'render\\n' >> \"$FAKE_RENDER_LOG\"\n", encoding="utf-8", newline="\n")
        self.blender.chmod(0o755)
        self.render_log = self.root / "render calls.txt"

    def call_shell(self, videos: Path) -> subprocess.CompletedProcess[str]:
        """Run the real shell and visualizer against synthetic camera inputs."""
        env = os.environ.copy()
        env["FAKE_RENDER_LOG"] = self.render_log.as_posix()
        return subprocess.run([
            str(BASH), str(ROOT / "run_visualize.sh"),
            "--blend", self.blend.as_posix(), "--subject", "P001",
            "--blender", self.blender.as_posix(), "--python", Path(sys.executable).as_posix(),
            "--img-dir", os.path.relpath(self.images.parent, self.blend_dir).replace("\\", "/"),
            "--video-dir", os.path.relpath(videos, self.blend_dir).replace("\\", "/"),
            "--fps", "24", "--frame-start", "11", "--frame-end", "13",
            "--width", "64", "--height", "48", "--strict",
        ], cwd=ROOT, env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", check=False)

    def test_one_render_and_strict_annotated_video(self) -> None:
        videos = self.work / "videos with spaces"
        result = self.call_shell(videos)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.render_log.read_text(), "render\n")
        output = videos / "Cam_0" / "annotated.avi"
        capture = cv2.VideoCapture(str(output))
        self.assertTrue(capture.isOpened())
        self.assertAlmostEqual(capture.get(cv2.CAP_PROP_FPS), 24, delta=0.1)
        self.assertEqual(int(capture.get(cv2.CAP_PROP_FRAME_COUNT)), 3)
        capture.release()

    def test_missing_rgb_frame_fails_without_silent_truncation(self) -> None:
        (self.images / "0012.png").unlink()
        result = self.call_shell(self.work / "videos")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("RGB frame range mismatch", result.stdout + result.stderr)
        self.assertFalse((self.work / "videos" / "Cam_0" / "annotated.avi").exists())


if __name__ == "__main__":
    unittest.main()
