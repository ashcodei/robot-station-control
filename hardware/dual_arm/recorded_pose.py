"""
Pose data models (Qt-free).
位姿数据模型（不依赖 Qt）。

RecordedPose / Step are plain dataclasses used by the controllers, the pose
manager, and the web backend — kept free of any GUI/Qt imports so non-GUI
consumers don't need PySide6.
"""

from typing import List, Dict, Optional, Any
from dataclasses import dataclass, asdict, field


@dataclass
class RecordedPose:
    """Represents a recorded robot pose / 记录的机器人位姿"""
    name: str
    timestamp: str
    arm: str  # "left", "right", or "both"
    pose_type: str  # "joint" or "tcp" or "force_grab"
    joints: List[float]  # Left arm joints (or primary arm)
    position: Dict[str, float] = field(default_factory=dict)  # x, y, z
    euler: Dict[str, float] = field(default_factory=dict)  # roll, pitch, yaw
    speed: float = 0.5
    acceleration: float = 0.5
    # Hand positions (optional)
    hand_positions: Optional[List[int]] = None
    hand_type: Optional[str] = None
    hand_side: Optional[str] = None
    # Force grab settings (optional)
    force_grab: Optional[Dict] = None
    # Trajectory recording (optional)
    trajectory_file: Optional[str] = None
    trajectory_duration: Optional[float] = None
    trajectory_points: Optional[int] = None
    # Right arm data (for dual-arm "both" poses)
    right_joints: Optional[List[float]] = None
    right_position: Optional[Dict[str, float]] = None
    right_euler: Optional[Dict[str, float]] = None
    right_speed: Optional[float] = None
    right_acceleration: Optional[float] = None
    right_hand_positions: Optional[List[int]] = None
    right_hand_type: Optional[str] = None
    # Gripper state (optional, right arm LMG-90, 0-100%)
    gripper_position: Optional[int] = None
    gripper_torque: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary / 转换为字典"""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> 'RecordedPose':
        """Create from dictionary / 从字典创建"""
        valid_keys = {f.name for f in cls.__dataclass_fields__.values()}
        filtered_data = {k: v for k, v in data.items() if k in valid_keys}
        return cls(**filtered_data)


@dataclass
class Step:
    """Represents a step containing multiple poses / 包含多个位姿的步骤"""
    name: str
    poses: List[RecordedPose]
    created: str

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary / 转换为字典"""
        return {
            'name': self.name,
            'poses': [p.to_dict() for p in self.poses],
            'created': self.created
        }

    @classmethod
    def from_dict(cls, data: dict) -> 'Step':
        """Create from dictionary / 从字典创建"""
        poses = [RecordedPose.from_dict(p) for p in data.get('poses', [])]
        return cls(name=data['name'], poses=poses, created=data.get('created', ''))
