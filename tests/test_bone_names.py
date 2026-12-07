"""Exact joint resolution for the legacy 3D and visibility extractors."""

import unittest

from bone_names import BASE_JOINT_NAMES, resolve_joint_names


class BoneNameResolutionTests(unittest.TestCase):
    def test_mixamo_prefix_variants_keep_the_20_joint_order(self):
        for prefix in ("mixamorig:", "mixamorig9:", "mixamorig3:", ""):
            with self.subTest(prefix=prefix):
                names = [prefix + joint for joint in BASE_JOINT_NAMES]
                self.assertEqual(resolve_joint_names(dict.fromkeys(reversed(names))), names)

    def test_different_prefixes_per_bone_are_supported(self):
        names = [
            ("mixamorig9:" if index % 2 else "") + joint
            for index, joint in enumerate(BASE_JOINT_NAMES)
        ]
        self.assertEqual(resolve_joint_names(dict.fromkeys(names)), names)

    def test_substring_is_not_a_match(self):
        with self.assertRaisesRegex(ValueError, "Required joint 'Hips' is missing"):
            resolve_joint_names({"mixamorig9:Hips_extra": object()}, ("Hips",))

    def test_missing_joint_is_reported(self):
        with self.assertRaisesRegex(ValueError, "Required joint 'LeftArm' is missing"):
            resolve_joint_names({"mixamorig9:RightArm": object()}, ("LeftArm",))

    def test_ambiguous_joint_is_reported(self):
        bones = {"mixamorig:Hips": object(), "mixamorig9:Hips": object()}
        with self.assertRaisesRegex(ValueError, "Required joint 'Hips' is ambiguous"):
            resolve_joint_names(bones, ("Hips",))


if __name__ == "__main__":
    unittest.main()
