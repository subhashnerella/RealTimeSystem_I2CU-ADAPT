"""Pydantic models for API requests and responses"""
from pydantic import BaseModel
from typing import Dict, Optional
from .enums import CameraStatus, RecordingStatus


class CameraResponse(BaseModel):
    camera_id: str
    status: CameraStatus
    recording_status: RecordingStatus
    message: str
    recording_start_time: Optional[str] = None  # ISO datetime string when recording started
    paused_at: Optional[str] = None  # ISO datetime string when paused
    total_paused_duration: float = 0  # Total seconds paused


class RecordingRequest(BaseModel):
    camera_id: str


class RecordingResponse(BaseModel):
    success: bool
    message: str
    recording_status: RecordingStatus
    ai_task_id: Optional[str] = None  # Task ID for automatic AI processing (if started)
    recorded_files: Optional[list] = None  # List of recorded file paths


class StatusResponse(BaseModel):
    cameras: Dict[str, Optional[CameraResponse]]  # "depth_camera" and "rgb_camera"


# PTZ Control Request Models
class PTZMoveRequest(BaseModel):
    direction: str
    speed: int = 4
    duration: float = 0.3  # Duration in seconds (default 0.3 for a short step)


class PTZZoomRequest(BaseModel):
    direction: str  # 'in' or 'out'
    speed: int = 4
    duration: float = 0.3  # Duration in seconds (default 0.3 for a short step)


class PTZFocusRequest(BaseModel):
    direction: str  # 'near' or 'far'
    speed: int = 4
    duration: float = 0.3  # Duration in seconds (default 0.3 for a short step)


class PTZPresetRequest(BaseModel):
    preset_number: int

