"""Preview streaming API routes"""
from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
import cv2
import numpy as np
import time
import traceback

router = APIRouter()

# This will be set by the main app
camera_managers = {}


def set_camera_managers(managers: dict):
    """Set the camera managers for the routes"""
    global camera_managers
    camera_managers = managers


@router.get("/preview/{camera_id}")
async def preview_camera(camera_id: str):
    """Stream preview from a specific camera"""
    try:
        if camera_id not in camera_managers:
            raise HTTPException(status_code=404, detail=f"Camera {camera_id} not found")

        manager = camera_managers[camera_id]

        # Start preview if not already active
        if not manager.preview_active:
            try:
                success = manager.start_preview()
                if not success:
                    raise HTTPException(
                        status_code=500,
                        detail=f"Failed to start preview: {manager.last_error}",
                    )
            except Exception as e:
                print(f"[API] Error starting preview for streaming {camera_id}: {e}")
                traceback.print_exc()
                raise HTTPException(
                    status_code=500,
                    detail=f"Exception while starting preview: {str(e)}",
                )

        def generate_frames():
            """Generator function to stream frames"""
            try:
                while True:
                    try:
                        frame = manager.get_frame()
                        if frame is not None:
                            # Validate frame before encoding
                            if frame.ndim != 3 or frame.shape[2] != 3:
                                print(f"[API] Invalid frame shape for {camera_id}: {frame.shape}")
                                time.sleep(0.033)
                                continue
                            
                            if frame.dtype != np.uint8:
                                frame = frame.astype(np.uint8)
                            
                            # Encode frame as JPEG
                            ret, buffer = cv2.imencode(
                                ".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85]
                            )
                            if ret:
                                # Yield frame in multipart format
                                yield (
                                    b"--frame\r\n"
                                    b"Content-Type: image/jpeg\r\n\r\n"
                                    + buffer.tobytes()
                                    + b"\r\n"
                                )
                            else:
                                print(f"[API] Failed to encode frame for {camera_id}")
                    except Exception as frame_error:
                        print(
                            f"[API] Frame generation error for {camera_id}: {frame_error}"
                        )
                        import traceback
                        traceback.print_exc()
                        # Continue streaming even if one frame fails
                        pass

                    time.sleep(0.033)  # ~30 FPS
            except GeneratorExit:
                # Client disconnected
                print(f"[API] Preview stream closed for {camera_id}")
            except Exception as e:
                print(f"[API] Preview streaming error for {camera_id}: {e}")
                traceback.print_exc()

        return StreamingResponse(
            generate_frames(), media_type="multipart/x-mixed-replace; boundary=frame"
        )
    except HTTPException:
        raise
    except Exception as e:
        print(f"[API] Unexpected error in preview_camera endpoint: {e}")
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"API error: {str(e)}")


@router.post("/preview/start/{camera_id}")
async def start_preview(camera_id: str):
    """Explicitly start preview for a specific camera"""
    try:
        if camera_id not in camera_managers:
            raise HTTPException(status_code=404, detail=f"Camera {camera_id} not found")

        manager = camera_managers[camera_id]

        try:
            success = manager.start_preview()
        except Exception as e:
            print(f"[API] Error starting preview for {camera_id}: {e}")
            traceback.print_exc()
            return {
                "success": False,
                "message": f"Exception while starting preview: {str(e)}",
            }

        if success:
            return {
                "success": True,
                "message": f"Preview started for camera {camera_id}",
            }
        else:
            return {
                "success": False,
                "message": f"Failed to start preview for camera {camera_id}: {manager.last_error}",
            }
    except HTTPException:
        raise
    except Exception as e:
        print(f"[API] Unexpected error in start_preview endpoint: {e}")
        traceback.print_exc()
        return {"success": False, "message": f"API error: {str(e)}"}


@router.post("/preview/stop/{camera_id}")
async def stop_preview(camera_id: str):
    """Stop preview for a specific camera"""
    try:
        if camera_id not in camera_managers:
            raise HTTPException(status_code=404, detail=f"Camera {camera_id} not found")

        manager = camera_managers[camera_id]

        try:
            manager.stop_preview()
        except Exception as e:
            print(f"[API] Error stopping preview for {camera_id}: {e}")
            traceback.print_exc()
            # Still return success since stop should be idempotent
            return {
                "success": True,
                "message": f"Preview stop attempted (with errors): {str(e)}",
            }

        return {"success": True, "message": f"Preview stopped for camera {camera_id}"}
    except HTTPException:
        raise
    except Exception as e:
        print(f"[API] Unexpected error in stop_preview endpoint: {e}")
        traceback.print_exc()
        return {
            "success": True,
            "message": f"Preview stop attempted (API error): {str(e)}",
        }

