"""Shell-only checks for the legacy annotation wrapper; Blender is mocked."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")

FAKE_BLENDER = """#!/usr/bin/env bash
set -euo pipefail
script=""
while (($#)); do
    case "$1" in
        --python) script="$2"; shift 2 ;;
        --) shift; break ;;
        *) shift ;;
    esac
done
stage="${script##*/}"
printf '%s|%s|%s\\n' "$PWD" "$stage" "$script" >> "$FAKE_BLENDER_LOG"
if [[ "${FAKE_FAIL_STAGE:-}" == "$stage" ]]; then exit 17; fi
if [[ "$stage" == "ActionDetect.py" ]]; then
    printf 'TARGET:Armature One:walking\\nTARGET:Armature Two:running\\n'
    exit 0
fi
if [[ "${FAKE_SKIP_OUTPUT_STAGE:-}" == "$stage" ]]; then exit 0; fi
case "$stage" in
    3D_extraction.py|occlusion.py)
        while (($#)); do
            case "$1" in
                --subject) subject="$2" ;;
                --action) action="$2" ;;
            esac
            shift 2
        done
        ;;
    camParams.py) subject="$1" ;;
    2D_extraction.py) subject="$1"; action="$2" ;;
    *) exit 9 ;;
esac
base="../../BlendMimic3D/$subject"
case "$stage" in
    3D_extraction.py)
        mkdir -p "$base/D3_Positions/$action"
        printf data > "$base/D3_Positions/$action/$action.npz" ;;
    camParams.py)
        mkdir -p "$base/Cameras"
        printf data > "$base/Cameras/camera_params_$subject.npz"
        printf data > "$base/Cameras/matrices_$subject.npz" ;;
    2D_extraction.py)
        mkdir -p "$base/D2_Positions/$action"
        printf data > "$base/D2_Positions/$action/2D_positions.npz" ;;
    occlusion.py)
        mkdir -p "$base/Occlusions/$action"
        printf data > "$base/Occlusions/$action/occluded_kpt.npz" ;;
esac
"""


@unittest.skipUnless(BASH and os.name == "posix", "WSL Bash is required")
class AnnotationShellTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="blendmimic-annotations-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.script_dir = self.root / "research scripts with spaces"
        self.script_dir.mkdir()
        self.script = self.script_dir / "run_annotations.sh"
        shutil.copy2(PROJECT_ROOT / "run_annotations.sh", self.script)
        for name in (
            "ActionDetect.py", "3D_extraction.py", "camParams.py",
            "2D_extraction.py", "occlusion.py",
        ):
            (self.script_dir / name).touch()

        self.working_dir = (
            self.root / "sample work with spaces" / "preprocessing" / "BlendMimic3D-DataExtractor"
        )
        self.working_dir.mkdir(parents=True)
        self.blend = self.working_dir / "working scene.blend"
        self.blend.touch()
        tools_dir = self.root / "tools with spaces"
        tools_dir.mkdir()
        self.fake_blender = tools_dir / "fake blender.sh"
        self.fake_blender.write_text(FAKE_BLENDER, encoding="utf-8", newline="\n")
        self.fake_blender.chmod(0o755)
        self.log = self.root / "fake blender calls.log"
        self.output = self.root / "sample work with spaces" / "BlendMimic3D" / "P001"

    def run_shell(self, *args: str, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        """Invoke the copied script through WSL Bash with a fake Blender binary."""
        env = os.environ.copy()
        env["FAKE_BLENDER_LOG"] = self.log.as_posix()
        env.update(env_extra or {})
        return subprocess.run(
            [str(BASH), self.script.as_posix(), "--blender", self.fake_blender.as_posix(),
             "--blend-file", self.blend.as_posix(), "--subject", "P001", *args],
            cwd=PROJECT_ROOT, env=env, text=True, capture_output=True, check=False,
        )

    def called_stages(self) -> list[str]:
        """Return the stages actually reached by the fake Blender process."""
        if not self.log.exists():
            return []
        return [line.split("|")[1] for line in self.log.read_text(encoding="utf-8").splitlines()]

    def test_explicit_action_keeps_stage_order_and_paths_with_spaces(self) -> None:
        result = self.run_shell("--action", "walking", "--armature", "Generated Character", "--joint-id", "")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.called_stages(), [
            "3D_extraction.py", "camParams.py", "2D_extraction.py", "occlusion.py",
        ])
        self.assertEqual((self.output / "subjects.txt").read_text(encoding="utf-8"), "walking\n")
        calls = self.log.read_text(encoding="utf-8").splitlines()
        self.assertTrue(all("sample work with spaces/preprocessing" in line for line in calls))
        self.assertTrue(all("research scripts with spaces" in line for line in calls))
        self.assertTrue((self.output / "D3_Positions" / "walking" / "walking.npz").is_file())
        self.assertTrue((self.output / "Cameras" / "matrices_P001.npz").is_file())
        self.assertTrue((self.output / "D2_Positions" / "walking" / "2D_positions.npz").is_file())
        self.assertTrue((self.output / "Occlusions" / "walking" / "occluded_kpt.npz").is_file())

    def test_blender_failure_stops_before_later_stages_and_metadata(self) -> None:
        result = self.run_shell("--action", "walking", env_extra={"FAKE_FAIL_STAGE": "2D_extraction.py"})
        self.assertEqual(result.returncode, 17, result.stdout + result.stderr)
        self.assertEqual(self.called_stages(), [
            "3D_extraction.py", "camParams.py", "2D_extraction.py",
        ])
        self.assertFalse((self.output / "subjects.txt").exists())

    def test_missing_stage_output_fails_even_if_process_exits_zero(self) -> None:
        result = self.run_shell("--action", "walking", env_extra={"FAKE_SKIP_OUTPUT_STAGE": "camParams.py"})
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.called_stages(), ["3D_extraction.py", "camParams.py"])
        self.assertIn("expected annotation output is missing", result.stderr)
        self.assertFalse((self.output / "subjects.txt").exists())

    def test_auto_detection_remains_available(self) -> None:
        result = self.run_shell()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.called_stages(), [
            "ActionDetect.py",
            "3D_extraction.py", "camParams.py", "2D_extraction.py", "occlusion.py",
            "3D_extraction.py", "camParams.py", "2D_extraction.py", "occlusion.py",
        ])
        self.assertEqual((self.output / "subjects.txt").read_text(encoding="utf-8"), "walking\nrunning\n")

    def test_same_subject_in_two_run_workspaces_is_isolated(self) -> None:
        first_work = self.root / "RUN_001" / "work" / "preprocessing" / "BlendMimic3D-DataExtractor"
        first_work.mkdir(parents=True)
        first_blend = first_work / "working scene.blend"
        first_blend.touch()
        first = self.run_shell("--action", "walking", "--blend-file", first_blend.as_posix())
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        first_output = self.root / "RUN_001" / "work" / "BlendMimic3D" / "P001"
        marker = first_output / "D3_Positions" / "walking" / "walking.npz"
        marker.write_text("first run", encoding="utf-8")

        second_work = self.root / "RUN_002" / "work" / "preprocessing" / "BlendMimic3D-DataExtractor"
        second_work.mkdir(parents=True)
        second_blend = second_work / "working scene.blend"
        second_blend.touch()
        second = self.run_shell("--action", "walking", "--blend-file", second_blend.as_posix())
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        second_output = self.root / "RUN_002" / "work" / "BlendMimic3D" / "P001"
        self.assertEqual(marker.read_text(encoding="utf-8"), "first run")
        self.assertEqual((second_output / "D3_Positions" / "walking" / "walking.npz").read_text(), "data")
        self.assertEqual((second_output / "subjects.txt").read_text(), "walking\n")
        self.assertNotEqual(first_output.resolve(), second_output.resolve())

    def test_missing_argument_and_help(self) -> None:
        self.assertEqual(self.run_shell("--action").returncode, 2)
        help_result = subprocess.run(
            [str(BASH), self.script.as_posix(), "--help"],
            cwd=PROJECT_ROOT, text=True, capture_output=True, check=False,
        )
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        self.assertIn("--blender", help_result.stdout)


if __name__ == "__main__":
    unittest.main()
