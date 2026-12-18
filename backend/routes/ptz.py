"""PTZ (Pan-Tilt-Zoom) control API routes for Amcrest camera"""
from fastapi import APIRouter, HTTPException
import traceback

from models import PTZMoveRequest, PTZZoomRequest, PTZFocusRequest, PTZPresetRequest

router = APIRouter()

# This will be set by the main app
camera_managers = {}


def set_camera_managers(managers: dict):
    """Set the camera managers for the routes"""
    global camera_managers
    camera_managers = managers


@router.post("/amcrest/ptz/move")
async def amcrest_ptz_move(request: PTZMoveRequest):
    """
    Move the Amcrest camera in a specified direction for a short duration

    Args:
        direction: One of 'up', 'down', 'left', 'right', 'upleft', 'upright', 'downleft', 'downright'
        speed: Movement speed (1-8, default 4)
        duration: How long to move in seconds (default 0.3 for a short step)
    """
    if "amcrest" not in camera_managers:
        raise HTTPException(status_code=404, detail="Amcrest camera not found")

    manager = camera_managers["amcrest"]

    try:
        success, message = manager.ptz_move(
            request.direction, request.speed, request.duration
        )
        return {"success": success, "message": message}
    except Exception as e:
        print(f"[API] PTZ move error: {e}")
        traceback.print_exc()
        return {"success": False, "message": f"PTZ move error: {str(e)}"}


@router.post("/amcrest/ptz/stop")
async def amcrest_ptz_stop():
    """Stop all PTZ movement on the Amcrest camera"""
    if "amcrest" not in camera_managers:
        raise HTTPException(status_code=404, detail="Amcrest camera not found")

    manager = camera_managers["amcrest"]

    try:
        success, message = manager.ptz_stop()
        return {"success": success, "message": message}
    except Exception as e:
        print(f"[API] PTZ stop error: {e}")
        traceback.print_exc()
        return {"success": False, "message": f"PTZ stop error: {str(e)}"}


@router.post("/amcrest/ptz/zoom")
async def amcrest_ptz_zoom(request: PTZZoomRequest):
    """
    Zoom the Amcrest camera in or out for a short duration

    Args:
        direction: 'in' or 'out'
        speed: Zoom speed (1-8, default 4)
        duration: How long to zoom in seconds (default 0.3 for a short step)
    """
    if "amcrest" not in camera_managers:
        raise HTTPException(status_code=404, detail="Amcrest camera not found")

    manager = camera_managers["amcrest"]

    try:
        success, message = manager.ptz_zoom(
            request.direction, request.speed, request.duration
        )
        return {"success": success, "message": message}
    except Exception as e:
        print(f"[API] PTZ zoom error: {e}")
        traceback.print_exc()
        return {"success": False, "message": f"PTZ zoom error: {str(e)}"}


@router.post("/amcrest/ptz/focus")
async def amcrest_ptz_focus(request: PTZFocusRequest):
    """
    Adjust focus on the Amcrest camera for a short duration

    Args:
        direction: 'near' or 'far'
        speed: Focus speed (1-8, default 4)
        duration: How long to adjust focus in seconds (default 0.3 for a short step)
    """
    if "amcrest" not in camera_managers:
        raise HTTPException(status_code=404, detail="Amcrest camera not found")

    manager = camera_managers["amcrest"]

    try:
        success, message = manager.ptz_focus(
            request.direction, request.speed, request.duration
        )
        return {"success": success, "message": message}
    except Exception as e:
        print(f"[API] PTZ focus error: {e}")
        traceback.print_exc()
        return {"success": False, "message": f"PTZ focus error: {str(e)}"}


@router.post("/amcrest/ptz/preset/goto")
async def amcrest_ptz_goto_preset(request: PTZPresetRequest):
    """
    Move camera to a saved preset position

    Args:
        preset_number: Preset position number (1-255)
    """
    if "amcrest" not in camera_managers:
        raise HTTPException(status_code=404, detail="Amcrest camera not found")

    manager = camera_managers["amcrest"]

    try:
        success, message = manager.ptz_goto_preset(request.preset_number)
        return {"success": success, "message": message}
    except Exception as e:
        print(f"[API] PTZ goto preset error: {e}")
        traceback.print_exc()
        return {"success": False, "message": f"PTZ goto preset error: {str(e)}"}


@router.post("/amcrest/ptz/preset/set")
async def amcrest_ptz_set_preset(request: PTZPresetRequest):
    """
    Save current camera position as a preset

    Args:
        preset_number: Preset position number to save (1-255)
    """
    if "amcrest" not in camera_managers:
        raise HTTPException(status_code=404, detail="Amcrest camera not found")

    manager = camera_managers["amcrest"]

    try:
        success, message = manager.ptz_set_preset(request.preset_number)
        return {"success": success, "message": message}
    except Exception as e:
        print(f"[API] PTZ set preset error: {e}")
        traceback.print_exc()
        return {"success": False, "message": f"PTZ set preset error: {str(e)}"}


@router.post("/amcrest/ptz/preset/clear")
async def amcrest_ptz_clear_preset(request: PTZPresetRequest):
    """
    Clear a saved preset position

    Args:
        preset_number: Preset position number to clear (1-255)
    """
    if "amcrest" not in camera_managers:
        raise HTTPException(status_code=404, detail="Amcrest camera not found")

    manager = camera_managers["amcrest"]

    try:
        success, message = manager.ptz_clear_preset(request.preset_number)
        return {"success": success, "message": message}
    except Exception as e:
        print(f"[API] PTZ clear preset error: {e}")
        traceback.print_exc()
        return {"success": False, "message": f"PTZ clear preset error: {str(e)}"}

