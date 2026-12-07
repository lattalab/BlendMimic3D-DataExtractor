"""Batch controller tests using synthetic configs and a mock single-sample generator."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")

MOCK_GENERATOR = """import argparse, json, os
from pathlib import Path
import yaml
parser = argparse.ArgumentParser()
for name in ("config", "scene-config", "action-config", "fbx", "run-id"):
    parser.add_argument("--" + name, required=True)
parser.add_argument("--dry-run", action="store_true")
parser.add_argument("--camera-workers", type=int)
args = parser.parse_args()
scene = yaml.safe_load(Path(args.scene_config).read_text(encoding="utf-8"))
action = yaml.safe_load(Path(args.action_config).read_text(encoding="utf-8"))
request = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
stem = Path(args.fbx).stem
sample = scene["id"] + stem[:4] + stem[8:12] + action["id"]
if not Path(args.fbx).is_file():
    raise SystemExit(8)
with Path(os.environ["FAKE_BATCH_CALLS"]).open("a", encoding="utf-8") as handle:
    handle.write(json.dumps({"sample": sample, "run_id": args.run_id,
                             "fbx": args.fbx, "scene": args.scene_config,
                             "action": args.action_config}) + "\\n")
target = Path(request["output"]["root"]) / sample
if target.exists():
    raise SystemExit(9)
if sample == os.environ.get("FAKE_FAIL_SAMPLE"):
    raise SystemExit(7)
if not args.dry_run:
    target.mkdir(parents=True)
    (target / "complete.txt").write_text(args.run_id, encoding="utf-8")
"""


@unittest.skipUnless(BASH and os.name == "posix", "WSL Bash is required")
class BatchShellTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="blendmimic batch with spaces ")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        shutil.copy2(ROOT / "run.sh", self.root / "run.sh")
        (self.root / "generate_dataset.py").write_text(MOCK_GENERATOR, encoding="utf-8")
        self.calls = self.root / "calls.jsonl"
        self.dataset = self.root / "dataset"
        self.base = self.root / "base request.yaml"
        self.base.write_text(json.dumps({"output": {"root": str(self.dataset), "runs_root": str(self.root / "runs")}}), encoding="utf-8")
        self.scenes = []
        for scene_id in ("S001", "S002"):
            path = self.root / f"{scene_id} scene.yaml"
            path.write_text(json.dumps({"id": scene_id, "placements": {"entry": {}}}), encoding="utf-8")
            self.scenes.append(path)
        assets = self.root / "assets" / "animated character with spaces"
        assets.mkdir(parents=True)
        for name in ("P001A001R001.fbx", "P001A001R002.fbx", "P002A001R001.fbx"):
            (assets / name).touch()
        (assets / "invalid.fbx").touch()
        self.action = self.root / "A001 action.yaml"
        self.action.write_text(json.dumps({
            "id": "A001", "assets": {"animated_fbx_dir": "assets/animated character with spaces"},
            "start_points": {"S001": "entry", "S002": "entry"},
        }), encoding="utf-8")

    def run_batch(self, scenes: list[Path] | None = None, fail_sample: str = "", workers: int | None = None) -> subprocess.CompletedProcess[str]:
        """Invoke the copied batch shell with its mock generator and WSL Python."""
        args = [str(BASH), str(self.root / "run.sh"), "--config", self.base.as_posix(),
                "--python", Path(sys.executable).as_posix()]
        for scene in scenes or [self.scenes[0]]:
            args.extend(["--scene-config", scene.as_posix()])
        args.extend(["--action-config", self.action.as_posix()])
        if workers is not None:
            args.extend(["--camera-workers", str(workers)])
        env = os.environ.copy()
        env["FAKE_BATCH_CALLS"] = str(self.calls)
        env["FAKE_FAIL_SAMPLE"] = fail_sample
        return subprocess.run(args, cwd=self.root, env=env, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", check=False)

    def recorded(self) -> list[dict[str, str]]:
        """Read the mock generator's ordered single-sample invocations."""
        return [json.loads(line) for line in self.calls.read_text(encoding="utf-8").splitlines()]

    def test_three_fbxs_execute_in_deterministic_order(self) -> None:
        result = self.run_batch()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([entry["sample"] for entry in self.recorded()], [
            "S001P001R001A001", "S001P001R002A001", "S001P002R001A001",
        ])
        for entry in self.recorded():
            self.assertTrue((self.dataset / entry["sample"] / "complete.txt").is_file())
            self.assertIn(entry["sample"], entry["run_id"])
        self.assertIn("SUMMARY success=3 skipped=0 failure=0", result.stdout)
        self.assertEqual(len(list((self.root / "logs").glob("BATCH_*/batch.log"))), 1)

    def test_two_scenes_produce_six_distinct_samples_and_runs(self) -> None:
        result = self.run_batch(self.scenes)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.recorded()
        self.assertEqual(len(calls), 6)
        self.assertEqual(len({entry["sample"] for entry in calls}), 6)
        self.assertEqual(len({entry["run_id"] for entry in calls}), 6)
        self.assertEqual([entry["sample"][:4] for entry in calls], ["S001"] * 3 + ["S002"] * 3)

    def test_failure_does_not_remove_completed_samples_and_returns_nonzero(self) -> None:
        result = self.run_batch(fail_sample="S001P001R002A001")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(self.recorded()), 3)
        self.assertTrue((self.dataset / "S001P001R001A001" / "complete.txt").is_file())
        self.assertFalse((self.dataset / "S001P001R002A001").exists())
        self.assertTrue((self.dataset / "S001P002R001A001" / "complete.txt").is_file())
        self.assertIn("SUMMARY success=2 skipped=0 failure=1", result.stdout)

    def test_existing_sample_is_preserved_and_reported_failed(self) -> None:
        existing = self.dataset / "S001P001R001A001"
        existing.mkdir(parents=True)
        marker = existing / "keep.txt"
        marker.write_text("prior result", encoding="utf-8")
        result = self.run_batch()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(marker.read_text(), "prior result")
        self.assertTrue((self.dataset / "S001P001R002A001" / "complete.txt").is_file())
        self.assertIn("FAIL S001P001R001A001 exit_code=9", result.stdout)

    def test_camera_worker_batch_stops_after_sample_failure(self) -> None:
        result = self.run_batch(fail_sample="S001P001R002A001", workers=2)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual([item["sample"] for item in self.recorded()], [
            "S001P001R001A001", "S001P001R002A001",
        ])


if __name__ == "__main__":
    unittest.main()
