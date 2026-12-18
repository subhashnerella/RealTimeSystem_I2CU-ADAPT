"""Camera control API routes"""
from fastapi import APIRouter, HTTPException
from typing import Dict
import traceback
import os

from models import (
    CameraResponse,
    RecordingResponse,
    StatusResponse,
    RecordingStatus,
    CameraStatus,
)
from utils.task_manager import get_task_manager
from ai.face_pipeline import process_video
from utils.ai_config import get_ai_processing_params
from utils.status_manager import update_status, set_camera_managers_for_scheduler

router = APIRouter()

# This will be set by the main app
camera_managers = {}


def set_camera_managers(managers: dict):
    """Set the camera managers for the routes"""
    global camera_managers
    camera_managers = managers
    # Update the status scheduler's reference to camera managers
    try:
        set_camera_managers_for_scheduler(camera_managers)
    except Exception as e:
        print(f"[Cameras] Warning: Could not update status scheduler camera managers: {e}")


def is_any_camera_recording() -> bool:
    """Check if any camera is currently recording"""
    for manager in camera_managers.values():
        if hasattr(manager, 'recording_status'):
            if manager.recording_status == RecordingStatus.RECORDING:
                return True
    return False


def is_any_camera_connected() -> bool:
    """Check if any camera is currently connected"""
    for manager in camera_managers.values():
        if hasattr(manager, 'status'):
            if manager.status == CameraStatus.CONNECTED:
                return True
    return False


def are_both_cameras_connected() -> bool:
    """Check if both RGB (amcrest) and depth (realsense) cameras are connected"""
    amcrest_connected = False
    depth_connected = False
    
    # Check RGB camera (amcrest)
    if "amcrest" in camera_managers:
        manager = camera_managers["amcrest"]
        if hasattr(manager, 'status') and manager.status == CameraStatus.CONNECTED:
            amcrest_connected = True
    
    # Check depth camera (realsense or femtomega)
    if "realsense" in camera_managers:
        manager = camera_managers["realsense"]
        if hasattr(manager, 'status') and manager.status == CameraStatus.CONNECTED:
            depth_connected = True
    elif "femtomega" in camera_managers:
        manager = camera_managers["femtomega"]
        if hasattr(manager, 'status') and manager.status == CameraStatus.CONNECTED:
            depth_connected = True
    
    return amcrest_connected and depth_connected


@router.get("/status", response_model=StatusResponse)
async def get_status():
    """Get status of all cameras, grouped by type (depth_camera and rgb_camera)"""
    cameras = {
        "depth_camera": None,
        "rgb_camera": None
    }
    
    # Track which managers we've already processed (to avoid duplicates)
    processed_managers = set()
    
    # Process cameras in a specific order to prefer femtomega over realsense
    # when both point to the same manager
    camera_order = ["femtomega", "realsense", "amcrest"]
    
    # Process cameras in preferred order
    for camera_id in camera_order:
        if camera_id not in camera_managers:
            continue
        
        manager = camera_managers[camera_id]
        
        # Skip if we've already processed this manager (femtomega and realsense share the same manager)
        if id(manager) in processed_managers:
            continue
        
        try:
            status = manager.get_status()
            
            # Always include cameras (connected or not) so frontend knows they exist
            # Determine camera type
            if camera_id in ["femtomega", "realsense"]:
                # Depth camera
                cameras["depth_camera"] = status
            elif camera_id == "amcrest":
                # RGB camera
                cameras["rgb_camera"] = status
            
            # Mark this manager as processed
            processed_managers.add(id(manager))
        except Exception as e:
            print(f"[API] Error getting status for {camera_id}: {e}")
            traceback.print_exc()
            # Return error status for cameras that fail to get status
            error_status = CameraResponse(
                camera_id=camera_id,
                status=CameraStatus.ERROR,
                recording_status=RecordingStatus.ERROR,
                message=f"Status error: {str(e)}",
            )
            if camera_id in ["femtomega", "realsense"]:
                cameras["depth_camera"] = error_status
            elif camera_id == "amcrest":
                cameras["rgb_camera"] = error_status
    
    return StatusResponse(cameras=cameras)


@router.get("/status/{camera_id}", response_model=CameraResponse)
async def get_camera_status(camera_id: str):
    """Get status of a specific camera"""
    try:
        if camera_id not in camera_managers:
            raise HTTPException(status_code=404, detail=f"Camera {camera_id} not found")

        return camera_managers[camera_id].get_status()
    except HTTPException:
        raise
    except Exception as e:
        print(f"[API] Error getting status for {camera_id}: {e}")
        traceback.print_exc()
        return CameraResponse(
            camera_id=camera_id,
            status=CameraStatus.ERROR,
            recording_status=RecordingStatus.ERROR,
            message=f"Status error: {str(e)}",
        )


@router.post("/start/{camera_id}", response_model=RecordingResponse)
async def start_recording(camera_id: str):
    """Start recording from a specific camera"""
    try:
        if camera_id not in camera_managers:
            raise HTTPException(status_code=404, detail=f"Camera {camera_id} not found")

        manager = camera_managers[camera_id]

        # Execute start_recording in a try-catch to prevent API crashes
        try:
            success = manager.start_recording()
        except Exception as e:
            print(f"[API] Error starting recording for {camera_id}: {e}")
            traceback.print_exc()
            return RecordingResponse(
                success=False,
                message=f"Exception while starting recording: {str(e)}",
                recording_status=RecordingStatus.ERROR,
            )

        if success:
            # Update status
            try:
                update_status(camera_managers)
            except Exception as status_error:
                print(f"[API] Warning: Could not update status after start recording: {status_error}")
            
            return RecordingResponse(
                success=True,
                message=f"Recording started for camera {camera_id}",
                recording_status=manager.recording_status,
            )
        else:
            # Update status even on failure
            try:
                update_status(camera_managers)
            except Exception as status_error:
                print(f"[API] Warning: Could not update status after failed start recording: {status_error}")
            
            return RecordingResponse(
                success=False,
                message=f"Failed to start recording for camera {camera_id}: {manager.last_error}",
                recording_status=manager.recording_status,
            )
    except HTTPException:
        raise
    except Exception as e:
        # Catch all other exceptions to keep API alive
        print(f"[API] Unexpected error in start_recording endpoint: {e}")
        traceback.print_exc()
        return RecordingResponse(
            success=False,
            message=f"API error: {str(e)}",
            recording_status=RecordingStatus.ERROR,
        )


@router.post("/pause/{camera_id}", response_model=RecordingResponse)
async def pause_recording(camera_id: str):
    """Pause recording from a specific camera"""
    try:
        if camera_id not in camera_managers:
            raise HTTPException(status_code=404, detail=f"Camera {camera_id} not found")

        manager = camera_managers[camera_id]

        try:
            manager.pause_recording()
        except Exception as e:
            print(f"[API] Error pausing recording for {camera_id}: {e}")
            traceback.print_exc()
            return RecordingResponse(
                success=False,
                message=f"Exception while pausing recording: {str(e)}",
                recording_status=(
                    manager.recording_status
                    if hasattr(manager, "recording_status")
                    else RecordingStatus.ERROR
                ),
            )

        # Update status
        try:
            update_status(camera_managers)
        except Exception as status_error:
            print(f"[API] Warning: Could not update status after pause recording: {status_error}")
        
        return RecordingResponse(
            success=True,
            message=f"Recording paused for camera {camera_id}",
            recording_status=manager.recording_status,
        )
    except HTTPException:
        raise
    except Exception as e:
        print(f"[API] Unexpected error in pause_recording endpoint: {e}")
        traceback.print_exc()
        return RecordingResponse(
            success=False,
            message=f"API error: {str(e)}",
            recording_status=RecordingStatus.ERROR,
        )


@router.post("/resume/{camera_id}", response_model=RecordingResponse)
async def resume_recording(camera_id: str):
    """Resume recording from a specific camera"""
    try:
        if camera_id not in camera_managers:
            raise HTTPException(status_code=404, detail=f"Camera {camera_id} not found")

        manager = camera_managers[camera_id]

        try:
            manager.resume_recording()
        except Exception as e:
            print(f"[API] Error resuming recording for {camera_id}: {e}")
            traceback.print_exc()
            return RecordingResponse(
                success=False,
                message=f"Exception while resuming recording: {str(e)}",
                recording_status=(
                    manager.recording_status
                    if hasattr(manager, "recording_status")
                    else RecordingStatus.ERROR
                ),
            )

        # Update status
        try:
            update_status(camera_managers)
        except Exception as status_error:
            print(f"[API] Warning: Could not update status after resume recording: {status_error}")
        
        return RecordingResponse(
            success=True,
            message=f"Recording resumed for camera {camera_id}",
            recording_status=manager.recording_status,
        )
    except HTTPException:
        raise
    except Exception as e:
        print(f"[API] Unexpected error in resume_recording endpoint: {e}")
        traceback.print_exc()
        return RecordingResponse(
            success=False,
            message=f"API error: {str(e)}",
            recording_status=RecordingStatus.ERROR,
        )


@router.post("/stop/{camera_id}", response_model=RecordingResponse)
async def stop_recording(camera_id: str, auto_process: bool = False):
    """
    Stop recording from a specific camera
    
    Args:
        camera_id: ID of the camera to stop
        auto_process: Automatically trigger AI processing for RGB recordings (default: False)
                     Note: AI processing now happens automatically every 15 minutes during recording
    """
    try:
        if camera_id not in camera_managers:
            raise HTTPException(status_code=404, detail=f"Camera {camera_id} not found")

        manager = camera_managers[camera_id]
        recorded_files = []
        ai_task_id = None

        try:
            # Stop recording and get list of recorded files
            if camera_id == "amcrest":
                # Amcrest camera returns list of recorded files
                recorded_files = manager.stop_recording()
                print(f"[API] Recording stopped. Recorded files: {recorded_files}")
            else:
                # Other cameras (like RealSense) don't return files
                manager.stop_recording()
                recorded_files = []
        except Exception as e:
            print(f"[API] Error stopping recording for {camera_id}: {e}")
            traceback.print_exc()
            # Still return success since we want to ensure recording stops
            return RecordingResponse(
                success=True,
                message=f"Recording stop attempted (with errors): {str(e)}",
                recording_status=RecordingStatus.STOPPED,
            )

        # Note: AI processing now happens automatically every 15 minutes during recording
        # This auto_process parameter is kept for backward compatibility or manual processing
        print(f"[API] Auto-process check: auto_process={auto_process}, camera={camera_id}, files={len(recorded_files) if recorded_files else 0}")
        print(f"[API] Note: Segments are auto-processed every 15 minutes during recording")
        
        if auto_process and camera_id == "amcrest" and recorded_files:
            try:
                task_manager = get_task_manager()
                
                # Process ALL recorded files (not just the last one)
                ai_task_ids = []
                print(f"[API] Processing {len(recorded_files)} recorded file(s)")
                
                # Get AI processing parameters from config (once, for all files)
                ai_params = get_ai_processing_params()
                print(f"[API] Using AI config: {ai_params}")
                
                for file_path in recorded_files:
                    if file_path and os.path.exists(file_path):
                        print(f"[API] Auto-triggering AI processing for: {file_path}")
                        
                        # Get output directory (one level up from video file location)
                        output_dir = os.path.join(os.path.abspath(os.path.join(os.path.dirname(file_path), os.pardir)), 'ProcessedOutputs')
                        
                        # Submit AI processing task (processes all recorded frames)
                        task_id = task_manager.create_task(
                            process_video,
                            file_path,
                            output_dir,
                            False,  # Don't save annotated video by default
                            True,   # Delete source video after processing
                            ai_params['include_mesh_landmarks']
                        )
                        
                        ai_task_ids.append(task_id)
                        print(f"[API] AI processing task created: {task_id}")
                    else:
                        print(f"[API] Recorded file not found or doesn't exist: {file_path}")
                
                # Set ai_task_id to the first task (for backward compatibility)
                if ai_task_ids:
                    ai_task_id = ai_task_ids[0]
                    print(f"[API] Total AI tasks created: {len(ai_task_ids)}")
                
                # Now that AI processing is started, encrypt the pending files
                # (This happens in background while AI processes the files)
                try:
                    encrypted_count = manager.encrypt_pending_files()
                    if encrypted_count > 0:
                        print(f"[API] Encrypting {encrypted_count} file(s) in background")
                except Exception as enc_error:
                    print(f"[API] Warning: Encryption error: {enc_error}")
                    # Don't fail if encryption fails
            except Exception as ai_error:
                print(f"[API] Error triggering AI processing: {ai_error}")
                traceback.print_exc()
                # Don't fail the stop operation if AI processing fails

        response_message = f"Recording stopped for camera {camera_id}"
        if ai_task_id:
            response_message += f" - AI processing started (task: {ai_task_id})"
        elif auto_process and camera_id == "amcrest":
            response_message += " - No AI processing (no files or files not ready)"

        # Update status
        try:
            update_status(camera_managers)
        except Exception as status_error:
            print(f"[API] Warning: Could not update status after stop recording: {status_error}")

        return RecordingResponse(
            success=True,
            message=response_message,
            recording_status=manager.recording_status,
            ai_task_id=ai_task_id,
            recorded_files=recorded_files if recorded_files else None,
        )
    except HTTPException:
        raise
    except Exception as e:
        print(f"[API] Unexpected error in stop_recording endpoint: {e}")
        traceback.print_exc()
        return RecordingResponse(
            success=True,
            message=f"Recording stop attempted (API error): {str(e)}",
            recording_status=RecordingStatus.STOPPED,
        )


@router.post("/start-all", response_model=Dict[str, RecordingResponse])
async def start_all_recording():
    """Start recording from all cameras"""
    results = {}
    for camera_id, manager in camera_managers.items():
        try:
            success = manager.start_recording()
            results[camera_id] = RecordingResponse(
                success=success,
                message=f"Recording {'started' if success else 'failed'} for camera {camera_id}",
                recording_status=manager.recording_status,
            )
        except Exception as e:
            print(f"[API] Error starting recording for {camera_id} in start-all: {e}")
            traceback.print_exc()
            results[camera_id] = RecordingResponse(
                success=False,
                message=f"Exception: {str(e)}",
                recording_status=RecordingStatus.ERROR,
            )

    return results


@router.post("/stop-all", response_model=Dict[str, RecordingResponse])
async def stop_all_recording(auto_process: bool = False):
    """
    Stop recording from all cameras
    
    Args:
        auto_process: Automatically trigger AI processing for RGB recordings (default: False)
                     Note: AI processing now happens automatically every 15 minutes during recording
    """
    results = {}
    for camera_id, manager in camera_managers.items():
        try:
            recorded_files = []
            ai_task_id = None
            
            # Stop recording and get list of recorded files
            if camera_id == "amcrest":
                recorded_files = manager.stop_recording()
            else:
                manager.stop_recording()
            
            # Automatically trigger AI processing for RGB recordings if enabled
            if auto_process and camera_id == "amcrest" and recorded_files:
                try:
                    task_manager = get_task_manager()
                    
                    # Process ALL recorded files (not just the last one)
                    ai_task_ids = []
                    print(f"[API] Processing {len(recorded_files)} recorded file(s) for {camera_id}")
                    
                    # Get AI processing parameters from config (once, for all files)
                    ai_params = get_ai_processing_params()
                    print(f"[API] Using AI config: {ai_params}")
                    
                    for file_path in recorded_files:
                        if file_path and os.path.exists(file_path):
                            print(f"[API] Auto-triggering AI processing for: {file_path}")
                            # Get output directory (one level up from video file location)
                            output_dir = os.path.join(os.path.abspath(os.path.join(os.path.dirname(file_path), os.pardir)), 'ProcessedOutputs')
                            
                            task_id = task_manager.create_task(
                                process_video,
                                file_path,
                                output_dir,
                                False,  # Don't save annotated video by default
                                True,   # Delete source video after processing
                                ai_params['include_mesh_landmarks']
                            )
                            
                            ai_task_ids.append(task_id)
                            print(f"[API] AI processing task created: {task_id}")
                        else:
                            print(f"[API] Recorded file not found or doesn't exist: {file_path}")
                    
                    # Set ai_task_id to the first task (for backward compatibility)
                    if ai_task_ids:
                        ai_task_id = ai_task_ids[0]
                        print(f"[API] Total AI tasks created: {len(ai_task_ids)}")
                    
                    # Encrypt pending files after ALL AI tasks are submitted
                    try:
                        encrypted_count = manager.encrypt_pending_files()
                        if encrypted_count > 0:
                            print(f"[API] Encrypting {encrypted_count} file(s) in background")
                    except Exception as enc_error:
                        print(f"[API] Warning: Encryption error: {enc_error}")
                except Exception as ai_error:
                    print(f"[API] Error triggering AI processing for {camera_id}: {ai_error}")
                    traceback.print_exc()
            
            message = f"Recording stopped for camera {camera_id}"
            if ai_task_id:
                message += f" - AI processing started (task: {ai_task_id})"
            
            results[camera_id] = RecordingResponse(
                success=True,
                message=message,
                recording_status=manager.recording_status,
                ai_task_id=ai_task_id,
                recorded_files=recorded_files if recorded_files else None,
            )
        except Exception as e:
            print(f"[API] Error stopping recording for {camera_id} in stop-all: {e}")
            traceback.print_exc()
            results[camera_id] = RecordingResponse(
                success=True,
                message=f"Stop attempted (with errors): {str(e)}",
                recording_status=RecordingStatus.STOPPED,
            )

    return results


@router.post("/connect/{camera_id}")
async def connect_camera(camera_id: str):
    """Connect to a specific camera"""
    try:
        if camera_id not in camera_managers:
            raise HTTPException(status_code=404, detail=f"Camera {camera_id} not found")

        manager = camera_managers[camera_id]

        try:
            success = manager.connect()
        except Exception as e:
            print(f"[API] Error connecting camera {camera_id}: {e}")
            traceback.print_exc()
            return {
                "success": False,
                "message": f"Exception while connecting: {str(e)}",
            }

        if success:
            # Update status with current system state
            try:
                update_status(camera_managers)
            except Exception as status_error:
                print(f"[API] Warning: Could not update status after connect: {status_error}")
            
            return {
                "success": True,
                "message": f"Camera {camera_id} connected successfully",
            }
        else:
            # Update status even on failure to show current state
            try:
                update_status(camera_managers)
            except Exception as status_error:
                print(f"[API] Warning: Could not update status after failed connect: {status_error}")
            
            return {
                "success": False,
                "message": f"Failed to connect camera {camera_id}: {manager.last_error}",
            }
    except HTTPException:
        raise
    except Exception as e:
        print(f"[API] Unexpected error in connect_camera endpoint: {e}")
        traceback.print_exc()
        return {"success": False, "message": f"API error: {str(e)}"}


@router.post("/disconnect/{camera_id}")
async def disconnect_camera(camera_id: str):
    """Disconnect from a specific camera"""
    try:
        if camera_id not in camera_managers:
            raise HTTPException(status_code=404, detail=f"Camera {camera_id} not found")

        manager = camera_managers[camera_id]

        try:
            manager.disconnect()
        except Exception as e:
            print(f"[API] Error disconnecting camera {camera_id}: {e}")
            traceback.print_exc()
            # Still return success since disconnect should be idempotent
            return {
                "success": True,
                "message": f"Camera {camera_id} disconnect attempted (with errors): {str(e)}",
            }

        # Update status with current system state
        try:
            update_status(camera_managers)
        except Exception as status_error:
            print(f"[API] Warning: Could not update status after disconnect: {status_error}")

        return {"success": True, "message": f"Camera {camera_id} disconnected"}
    except HTTPException:
        raise
    except Exception as e:
        print(f"[API] Unexpected error in disconnect_camera endpoint: {e}")
        traceback.print_exc()
        return {
            "success": True,
            "message": f"Disconnect attempted (API error): {str(e)}",
        }


@router.get("/amcrest/mode")
async def get_amcrest_mode():
    """Get the current recording mode for Amcrest camera (CV2 only - OBS disabled)"""
    if "amcrest" not in camera_managers:
        raise HTTPException(status_code=404, detail="Amcrest camera not found")

    return {
        "mode": "CV2",
        "description": "Using CV2 direct RTSP recording (OBS disabled for Windows service compatibility)",
    }

