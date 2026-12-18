"""
Settings API Routes
Handles AI processing settings and storage mode management
"""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from typing import Literal, Optional
from utils.ai_config import load_ai_config, save_ai_config, DEFAULT_FPS
from utils.admin import get_admin_status
from utils.storage_mode import get_storage_status, recording_now, save_storage_mode

router = APIRouter()


# --- Storage mode (issue #4) -------------------------------------------------------------

class StorageModeUpdate(BaseModel):
    mode: Literal["inference_only", "local_transfer"] = Field(
        description="inference_only: delete every recording once its inference is confirmed in MongoDB; "
                    "nothing goes to the shared drive. local_transfer: keep recordings and copy them to the shared drive"
    )


def _storage_mode_response(message: Optional[str] = None) -> dict:
    status = get_storage_status()
    blockers = recording_now()
    admin = get_admin_status()
    status.update({
        "can_switch": not blockers,
        "blocked_reasons": blockers,
        # Only admins (MongoDB users with "admin": true) may change the mode
        "username": admin["username"],
        "is_admin": admin["is_admin"],
        "admin_reason": admin["reason"],
    })
    if message:
        status["message"] = message
    return status


@router.get("/storage-mode")
async def get_storage_mode_settings():
    """
    Storage mode, whether it can be changed now (only while nothing is recording), and in
    inference-only mode the counts from the last cleanup (deleted, waiting for MongoDB, ...).
    """
    return _storage_mode_response()


@router.put("/storage-mode")
async def update_storage_mode(update: StorageModeUpdate):
    """
    Switch storage mode. Only for admins: the Windows user signed in on the cart must have
    "admin": true in the MongoDB users list (403 otherwise). Refused (409) while any camera or
    the Thunderboard is recording, so a segment never ends up half in one mode. Switching to
    inference_only starts deleting every recording on the cart whose inference is confirmed in
    MongoDB, including older ones.
    """
    admin = get_admin_status()
    if not admin["is_admin"]:
        raise HTTPException(status_code=403, detail=f"Only admins can change the storage mode: {admin['reason']}")

    if update.mode == get_storage_status()["configured_mode"]:
        return _storage_mode_response(f"Storage mode is already {update.mode}")

    blockers = recording_now()
    if blockers:
        raise HTTPException(
            status_code=409,
            detail="Stop recording before changing the storage mode: " + "; ".join(blockers),
        )
    try:
        save_storage_mode(update.mode)
        print(f"[Settings] Storage mode changed to {update.mode} by admin {admin['username']}")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to save storage mode: {e}")

    try:
        from utils.status_manager import update_status
        update_status()  # Report the new mode in the status sent to MongoDB
    except Exception as e:
        print(f"[Settings] Warning: could not update status after storage mode change: {e}")
    return _storage_mode_response(f"Storage mode changed to {update.mode}")


class RecordingSettings(BaseModel):
    """Recording and AI Processing Settings Model"""
    default_fps: int = Field(
        default=DEFAULT_FPS,
        ge=1,
        le=30,
        description="Default frame rate used for all cameras when not explicitly set (1-30 FPS)"
    )
    recording_fps: int = Field(
        default=DEFAULT_FPS,
        ge=1,
        le=30,
        description="Unified recording frame rate for both cameras (1-30 FPS). Uses default_fps if not set"
    )
    ai_processing_fps: int = Field(
        default=DEFAULT_FPS,
        ge=1,
        le=30,
        description="Frame rate for AI model processing (1-30 FPS). Controls how many frames per second are processed by AI models. Uses default_fps if not set"
    )
    amcrest_fps: int = Field(
        default=DEFAULT_FPS,
        ge=1,
        le=30,
        description="Amcrest RGB camera recording frame rate (1-30 FPS). Overrides recording_fps if set. Uses default_fps if not set"
    )
    realsense_fps: int = Field(
        default=DEFAULT_FPS,
        ge=1,
        le=30,
        description="RealSense depth camera recording frame rate (1-30 FPS). Overrides recording_fps if set. Uses default_fps if not set"
    )
    include_mesh_landmarks: bool = Field(
        default=True,
        description="Whether to include MediaPipe mesh landmarks in AI analysis JSON output"
    )


class SettingsResponse(BaseModel):
    """Response model for settings operations"""
    success: bool
    message: str
    settings: Optional[RecordingSettings] = None


@router.get("/ai-processing", response_model=RecordingSettings)
async def get_ai_processing_settings():
    """
    Get current recording and AI processing settings.
    
    Returns:
        RecordingSettings with current configuration
    """
    try:
        config = load_ai_config()
        return RecordingSettings(
            default_fps=config.get('default_fps', DEFAULT_FPS),
            recording_fps=config['recording_fps'],
            ai_processing_fps=config['ai_processing_fps'],
            amcrest_fps=config['amcrest_fps'],
            realsense_fps=config['realsense_fps'],
            include_mesh_landmarks=config['include_mesh_landmarks']
        )
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to load settings: {str(e)}"
        )


@router.put("/ai-processing", response_model=SettingsResponse)
async def update_ai_processing_settings(settings: RecordingSettings):
    """
    Update recording and AI processing settings.
    
    Args:
        settings: New recording and AI processing settings
        
    Returns:
        SettingsResponse with success status
    """
    try:
        config = {
            'default_fps': settings.default_fps,
            'recording_fps': settings.recording_fps,
            'ai_processing_fps': settings.ai_processing_fps,
            'amcrest_fps': settings.amcrest_fps,
            'realsense_fps': settings.realsense_fps,
            'include_mesh_landmarks': settings.include_mesh_landmarks
        }
        
        success = save_ai_config(config)
        
        if success:
            # Update the FPS in the running camera controllers
            from camera_api import camera_managers
            if 'amcrest' in camera_managers:
                camera_managers['amcrest'].update_fps(settings.amcrest_fps)
                print(f"[Settings] Updated Amcrest camera FPS to {settings.amcrest_fps}")
            if 'realsense' in camera_managers:
                camera_managers['realsense'].update_fps(settings.realsense_fps)
                print(f"[Settings] Updated RealSense camera FPS to {settings.realsense_fps}")
            
            return SettingsResponse(
                success=True,
                message="Settings updated successfully",
                settings=settings
            )
        else:
            raise HTTPException(
                status_code=500,
                detail="Failed to save settings"
            )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to update settings: {str(e)}"
        )


@router.post("/ai-processing/reset", response_model=SettingsResponse)
async def reset_ai_processing_settings():
    """
    Reset recording and AI processing settings to defaults.
    
    Returns:
        SettingsResponse with default settings
    """
    try:
        default_config = {
            'default_fps': DEFAULT_FPS,
            'recording_fps': DEFAULT_FPS,
            'ai_processing_fps': DEFAULT_FPS,
            'amcrest_fps': DEFAULT_FPS,
            'realsense_fps': DEFAULT_FPS,
            'include_mesh_landmarks': True
        }
        
        success = save_ai_config(default_config)
        
        if success:
            # Update the FPS in the running camera controllers
            from camera_api import camera_managers
            if 'amcrest' in camera_managers:
                camera_managers['amcrest'].update_fps(default_config['amcrest_fps'])
                print(f"[Settings] Reset Amcrest camera FPS to {default_config['amcrest_fps']}")
            if 'realsense' in camera_managers:
                camera_managers['realsense'].update_fps(default_config['realsense_fps'])
                print(f"[Settings] Reset RealSense camera FPS to {default_config['realsense_fps']}")
            
            return SettingsResponse(
                success=True,
                message="Settings reset to defaults",
                settings=RecordingSettings(**default_config)
            )
        else:
            raise HTTPException(
                status_code=500,
                detail="Failed to reset settings"
            )
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to reset settings: {str(e)}"
        )

