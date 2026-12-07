"""Resolve the dataset's 20 joint names across FBX bone namespaces."""

BASE_JOINT_NAMES = (
    "Hips", "Spine", "Spine1", "Spine2", "Head", "HeadTop_End",
    "LeftUpLeg", "LeftLeg", "LeftFoot",
    "RightUpLeg", "RightLeg", "RightFoot",
    "LeftShoulder", "LeftArm", "LeftForeArm", "LeftHand",
    "RightShoulder", "RightArm", "RightForeArm", "RightHand",
)


def resolve_joint_names(pose_bones, joint_names=BASE_JOINT_NAMES):
    """Return exact pose bone names in dataset order, rejecting missing or ambiguous joints.

    Only the namespace before the final colon is removed. The remaining
    bone name must equal the requested joint name in full.
    """
    available = tuple(pose_bones.keys())
    resolved = []
    for joint_name in joint_names:
        matches = [
            bone_name for bone_name in available
            if bone_name.rsplit(":", 1)[-1] == joint_name
        ]
        if not matches:
            raise ValueError(
                f"Required joint {joint_name!r} is missing; "
                f"available pose bones: {', '.join(available)}"
            )
        if len(matches) > 1:
            raise ValueError(
                f"Required joint {joint_name!r} is ambiguous: "
                f"{', '.join(matches)}"
            )
        resolved.append(matches[0])
    return resolved
