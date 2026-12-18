"""
Camera Recording API - Main application entry point

This is the refactored main file that imports from modular components:
- models/: Pydantic schemas and enums
- routes/: API endpoint definitions
- controllers/: Camera controller classes
- utils/: Utility functions
- config.py: Configuration constants
"""

# Fix for Windows BLE (bleak) compatibility
# MUST be set before ANY imports that might use pywin32 or COM
import sys

if sys.platform == 'win32':
    # Set COM threading model to MTA (Multi-Threaded Apartment) for Bleak
    # This must be done BEFORE importing pywin32 or any package that uses it
    # 0 = COINIT_MULTITHREADED (MTA), which is required for Bleak
    sys.coinit_flags = 0
    
    # Set event loop policy for bleak BLE library
    # This must be set before any asyncio operations
    import asyncio
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
import uvicorn
import functools
import os
import traceback
import threading
import zipfile
import time
import signal
from datetime import datetime

# Import models and schemas
from models import CameraResponse, RecordingStatus, CameraStatus

# Import controllers
from controllers import AmcrestCamera, RealSenseCamera, FemtoMegaCamera

# Import config
from config import DEPTH_CAMERA_TYPE, is_inference_only

# Import routes
from routes import cameras_router, preview_router, ptz_router, ai_router
from routes.settings import router as settings_router
from routes.patient import router as patient_router
from routes.transfer import router as transfer_router
from routes.thunderboard import router as thunderboard_router
from routes.monitoring import router as monitoring_router
from routes.users import router as users_router
import routes.cameras as cameras_route
import routes.monitoring as monitoring_route
import routes.preview as preview_route
import routes.ptz as ptz_route

# Import utilities
from utils import get_active_session_username
from utils.task_manager import get_task_manager
from utils.ai_config import get_ai_processing_params
from utils.gt3x_watcher import get_gt3x_watcher
from utils.file_transfer import start_cleanup_scheduler, stop_cleanup_scheduler, start_retry_transfer_scheduler, stop_retry_transfer_scheduler
from utils.file_transfer import start_ethernet_transfer_watcher, stop_ethernet_transfer_watcher
from utils.shared_drive import check_at_startup as check_shared_drive_at_startup
from utils.storage_mode import start_storage_mode_worker, stop_storage_mode_worker
from utils.system_stats import log_system_stats

# Import RabbitMQ receiver
from rabbitMQ.receive import start_rabbitmq_receiver, stop_rabbitmq_receiver

# Import AI processing
from ai.face_pipeline import process_video
from ai.depth_pipeline import process_depth_folder
from utils.depth_frames import is_depth_frame


def _read_git_version():
    """Read the git tag/commit of the code this process was started from"""
    import subprocess
    repo_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    # The service account may not own the clone; without this git refuses it as "dubious ownership"
    safe_dir = repo_dir.replace("\\", "/")

    def run_git(*args):
        result = subprocess.run(
            ["git", "-c", f"safe.directory={safe_dir}", *args], cwd=repo_dir, capture_output=True, text=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return result.stdout.strip() if result.returncode == 0 else None

    try:
        return {
            "commit": run_git("rev-parse", "HEAD") or "unknown",
            "describe": run_git("describe", "--tags", "--always", "--dirty") or "unknown",
        }
    except Exception as e:
        print(f"[API] Could not read git version: {e}")
        return {"commit": "unknown", "describe": "unknown"}


# Captured once at startup so it reflects the code actually loaded, not later checkouts
CODE_VERSION = _read_git_version()


# Initialize FastAPI app
app = FastAPI(title="Camera Recording API", version=CODE_VERSION["describe"])

# Guard to ensure startup sequence only runs once per process
startup_completed = False
shutdown_reason = "unknown"
diagnostics_registered = False


def _safe_print_stack(frame=None, context: str = "stack"):
    """Best-effort stack dump that never raises in service environments."""
    try:
        if frame is not None:
            traceback.print_stack(frame)
        else:
            traceback.print_stack()
    except OSError as e:
        # On Windows services, stdout/stderr handles may be invalid in some envs.
        print(f"[API Diagnostics] Unable to print {context}: {e}")
    except Exception as e:
        print(f"[API Diagnostics] Unexpected error while printing {context}: {e}")


def _record_shutdown_reason(reason: str):
    """Store the most recent shutdown/restart reason for diagnostics."""
    global shutdown_reason
    shutdown_reason = reason
    print(f"[API Diagnostics] Shutdown reason recorded: {reason}")


def _register_restart_diagnostics():
    """
    Register process-level handlers to improve restart diagnostics.
    This captures signal-triggered exits and uncaught exceptions.
    """
    global diagnostics_registered
    if diagnostics_registered:
        return

    diagnostics_registered = True

    def _signal_handler(signum, frame):
        signal_name = signal.Signals(signum).name if hasattr(signal, "Signals") else str(signum)
        _record_shutdown_reason(f"signal:{signal_name}")
        print(f"[API Diagnostics] Received process signal {signal_name} ({signum})")
        _safe_print_stack(frame, context="signal stack")
        raise KeyboardInterrupt(f"Signal received: {signal_name}")

    def _exception_handler(exc_type, exc_value, exc_tb):
        _record_shutdown_reason(f"unhandled_exception:{exc_type.__name__}")
        print("[API Diagnostics] Unhandled exception reached process-level handler")
        traceback.print_exception(exc_type, exc_value, exc_tb)
        # Delegate to Python's default hook as well.
        sys.__excepthook__(exc_type, exc_value, exc_tb)

    try:
        signal.signal(signal.SIGINT, _signal_handler)
        signal.signal(signal.SIGTERM, _signal_handler)
    except Exception as e:
        print(f"[API Diagnostics] Warning: Failed to register signal handlers: {e}")

    sys.excepthook = _exception_handler
    print("[API Diagnostics] Process-level restart diagnostics enabled")

# Global exception handler to prevent service crashes
@app.exception_handler(Exception)
async def global_exception_handler(request, exc):
    """Catch all unhandled exceptions to prevent service crashes"""
    import traceback
    error_msg = f"[API] Unhandled exception in {request.method} {request.url.path}: {exc}"
    print(error_msg)
    print(traceback.format_exc())
    
    # Return error response but don't crash
    from fastapi.responses import JSONResponse
    return JSONResponse(
        status_code=500,
        content={
            "error": "Internal server error",
            "message": str(exc),
            "path": str(request.url.path)
        }
    )


@app.on_event("startup")
async def startup_event():
    """Initialize task manager and other resources on startup"""
    global startup_completed
    if startup_completed:
        print(f"[API] Startup event already completed in this process (PID: {os.getpid()}), skipping")
        return

    _register_restart_diagnostics()
    start_ts = datetime.now().isoformat()
    ppid = os.getppid() if hasattr(os, "getppid") else "unknown"
    print(f"[API Diagnostics] Startup context: time={start_ts}, pid={os.getpid()}, ppid={ppid}, argv={sys.argv}")
    print(f"[API Diagnostics] Previous shutdown reason: {shutdown_reason}")
    print(f"[API] Starting application startup sequence (PID: {os.getpid()})")
    
    # Ensure COM threading is still in MTA mode for Bleak compatibility
    if sys.platform == 'win32':
        try:
            from bleak.backends.winrt.util import uninitialize_sta
            uninitialize_sta()  # Ensure MTA mode for Bleak
        except (ImportError, AttributeError):
            # Bleak's uninitialize_sta might not be available in all versions
            pass

    # Initialize camera managers on startup (but don't connect to cameras)
    # Wrap in try-except to prevent service from failing to start
    try:
        initialize_camera_managers()
    except Exception as e:
        print(f"[API] Error initializing camera managers (service will continue): {e}")
        import traceback
        traceback.print_exc()
        # Continue even if initialization fails - cameras can be initialized later

    # Set camera managers in route modules
    try:
        cameras_route.set_camera_managers(camera_managers)
        preview_route.set_camera_managers(camera_managers)
        ptz_route.set_camera_managers(camera_managers)
        monitoring_route.set_camera_managers(camera_managers)
        
        # Initial status update after startup
        try:
            from utils.status_manager import update_status, start_status_update_scheduler, start_mongodb_upload_scheduler
            update_status(camera_managers)
            print("[API] Initial status created/updated")
            
            # Start background status update scheduler (updates during recording)
            start_status_update_scheduler(camera_managers)
            
            # Start MongoDB upload scheduler (uploads status every 60 seconds)
            start_mongodb_upload_scheduler()
            
            # Upload settings to MongoDB (one-time on service initialization)
            try:
                from utils.mongodb import upload_settings_to_mongodb
                if upload_settings_to_mongodb():
                    print("[API] Settings uploaded to MongoDB system_monitoring collection")
                else:
                    print("[API] Warning: Settings upload to MongoDB failed or skipped")
            except Exception as settings_error:
                print(f"[API] Warning: Could not upload settings to MongoDB: {settings_error}")
                import traceback
                traceback.print_exc()
        except Exception as status_error:
            print(f"[API] Warning: Could not create initial status: {status_error}")
            import traceback
            traceback.print_exc()
    except Exception as e:
        print(f"[API] Error setting camera managers in routes (service will continue): {e}")
        import traceback
        traceback.print_exc()
    
    print("\n" + "=" * 60)
    print("Initializing Task Manager")
    print("=" * 60)
    
    print(f"Task Manager initialized with thread pool")
    print("=" * 60 + "\n")

    # Connect to the shared drive before anything starts transferring,
    # so bad share credentials show up at boot instead of at the first transfer
    print("\n" + "=" * 60)
    print("Checking Shared Drive")
    print("=" * 60)
    try:
        check_shared_drive_at_startup()
        print("=" * 60 + "\n")
    except Exception as e:
        print(f"Warning: Shared drive check failed: {e}")
        import traceback
        traceback.print_exc()
        print("=" * 60 + "\n")

    # Start GT3X file watcher for automatic conversion
    print("\n" + "=" * 60)
    print("Starting GT3X File Watcher")
    print("=" * 60)
    try:
        gt3x_watcher = get_gt3x_watcher()
        gt3x_watcher.start()
        print("GT3X file watcher started successfully")
        print("Monitoring AccelerometerData folder for new .gt3x files")
        print("=" * 60 + "\n")
    except Exception as e:
        print(f"Warning: Failed to start GT3X file watcher: {e}")
        import traceback
        traceback.print_exc()
        print("=" * 60 + "\n")
    
    # Inference-only storage mode: at startup and every 10 minutes, delete each recording whose
    # inference is confirmed in MongoDB and queue inference for recordings that have none
    print("\n" + "=" * 60)
    print("Starting Storage Mode Worker")
    print("=" * 60)
    try:
        start_storage_mode_worker()
        print("=" * 60 + "\n")
    except Exception as e:
        print(f"Warning: Failed to start storage mode worker: {e}")
        import traceback
        traceback.print_exc()
        print("=" * 60 + "\n")

    # Start folder cleanup scheduler
    print("\n" + "=" * 60)
    print("Starting Folder Cleanup Scheduler")
    print("=" * 60)
    try:
        start_cleanup_scheduler()
        print("Folder cleanup scheduler started successfully")
        print("Configuration loaded from settings.json")
        print("=" * 60 + "\n")
    except Exception as e:
        print(f"Warning: Failed to start folder cleanup scheduler: {e}")
        import traceback
        traceback.print_exc()
        print("=" * 60 + "\n")
    
    # Start retry transfer scheduler (transfers missing files 2 hours before cleanup check time)
    print("\n" + "=" * 60)
    print("Starting Retry Transfer Scheduler")
    print("=" * 60)
    try:
        start_retry_transfer_scheduler()
        print("Retry transfer scheduler started successfully")
        print("Configuration loaded from settings.json")
        print("=" * 60 + "\n")
    except Exception as e:
        print(f"Warning: Failed to start retry transfer scheduler: {e}")
        import traceback
        traceback.print_exc()
        print("=" * 60 + "\n")

    # Send missing data soon after the cart is plugged into Ethernet, not only at the nightly retry
    print("\n" + "=" * 60)
    print("Starting Ethernet Transfer Watcher")
    print("=" * 60)
    try:
        start_ethernet_transfer_watcher()
        print("=" * 60 + "\n")
    except Exception as e:
        print(f"Warning: Failed to start Ethernet transfer watcher: {e}")
        import traceback
        traceback.print_exc()
        print("=" * 60 + "\n")

    # Start RabbitMQ receiver
    print("\n" + "=" * 60)
    print("Starting RabbitMQ Receiver")
    print("=" * 60)
    try:
        start_rabbitmq_receiver(camera_managers)
        print("RabbitMQ receiver started successfully")
        print("Listening for camera control commands from ICU system")
        print("=" * 60 + "\n")
    except Exception as e:
        print(f"Warning: Failed to start RabbitMQ receiver: {e}")
        import traceback
        traceback.print_exc()
        print("=" * 60 + "\n")
    
    print(f"[API] Application startup complete (PID: {os.getpid()})")
    print(f"[API] Service is ready to accept requests")
    # Mark startup as completed so re-entrant startup events do nothing
    startup_completed = True


@app.on_event("shutdown")
async def shutdown_event():
    """Cleanup resources on shutdown"""
    global startup_completed
    print(f"\n[API] Received shutdown signal (PID: {os.getpid()}), cleaning up resources...")
    print(f"[API Diagnostics] Shutdown reason: {shutdown_reason}")
    print("\n" + "=" * 60)
    print("Stopping GT3X File Watcher")
    print("=" * 60)
    try:
        gt3x_watcher = get_gt3x_watcher()
        gt3x_watcher.stop()
        print("GT3X file watcher stopped")
    except Exception as e:
        print(f"Error stopping GT3X file watcher: {e}")
    print("=" * 60 + "\n")
    
    print("\n" + "=" * 60)
    print("Stopping Folder Cleanup Scheduler")
    print("=" * 60)
    try:
        stop_cleanup_scheduler()
        print("Folder cleanup scheduler stopped")
    except Exception as e:
        print(f"Error stopping folder cleanup scheduler: {e}")
    print("=" * 60 + "\n")
    
    print("\n" + "=" * 60)
    print("Stopping Retry Transfer Scheduler")
    print("=" * 60)
    try:
        stop_retry_transfer_scheduler()
        print("Retry transfer scheduler stopped")
    except Exception as e:
        print(f"Error stopping retry transfer scheduler: {e}")
    print("=" * 60 + "\n")

    try:
        stop_ethernet_transfer_watcher()
    except Exception as e:
        print(f"Error stopping Ethernet transfer watcher: {e}")

    try:
        stop_storage_mode_worker()
    except Exception as e:
        print(f"Error stopping storage mode worker: {e}")

    print("\n" + "=" * 60)
    print("Stopping RabbitMQ Receiver")
    print("=" * 60)
    try:
        stop_rabbitmq_receiver()
        print("RabbitMQ receiver stopped")
    except Exception as e:
        print(f"Error stopping RabbitMQ receiver: {e}")
    print("=" * 60 + "\n")
    
    print("\n" + "=" * 60)
    print("Shutting down Task Manager")
    print("=" * 60)
    task_manager = get_task_manager()
    task_manager.shutdown(wait=True)
    print("Task Manager shutdown complete")
    print("=" * 60 + "\n")
    
    print(f"[API] Shutdown complete (PID: {os.getpid()})")
    # Clear startup flag so process can be cleanly restarted if needed
    try:
        startup_completed = False
    except Exception:
        pass

# Add CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Global camera managers
camera_managers = {}

# Segments a camera has handed off that are still being zipped, encrypted or queued for AI.
# /busy reports them so deploy/update.ps1 never stops the service in the middle of one.
_segments_finalizing = 0
_segments_finalizing_lock = threading.Lock()


def _track_segment_finalizing(handler):
    """Count a segment handler as in progress (for /busy) while it runs"""
    @functools.wraps(handler)
    def wrapper(*args, **kwargs):
        global _segments_finalizing
        with _segments_finalizing_lock:
            _segments_finalizing += 1
        try:
            return handler(*args, **kwargs)
        finally:
            with _segments_finalizing_lock:
                _segments_finalizing -= 1
    return wrapper


@_track_segment_finalizing
def handle_amcrest_segment_complete(file_path: str):
    """
    Callback function to handle completed RGB video segments.
    Triggers AI processing for each completed segment.
    """
    try:
        print(f"[RGB Auto-Process] Segment completed: {file_path}")
        log_system_stats("RGB", "task_submit_start")
        
        if not os.path.exists(file_path):
            print(f"[RGB Auto-Process] File not found: {file_path}")
            return
        
        # Get AI processing parameters
        ai_params = get_ai_processing_params()
        print(f"[RGB Auto-Process] Using AI config: {ai_params}")
        
        # Get output directory (one level up from video file location)
        output_dir = os.path.join(
            os.path.abspath(os.path.join(os.path.dirname(file_path), os.pardir)),
            'ProcessedOutputs'
        )
        
        # Get task manager and submit AI processing task
        task_manager = get_task_manager()
        task_id = task_manager.create_task(
            process_video,
            file_path,
            output_dir,
            False,  # Don't save annotated video by default
            True,   # Delete source video after processing
            ai_params['include_mesh_landmarks']
        )
        
        print(f"[RGB Auto-Process] Task created: {task_id} for segment: {file_path}")
        log_system_stats("RGB", "task_submit_end")

        if is_inference_only():
            # Inference-only: the video is deleted once its inference is in MongoDB, never kept
            print(f"[RGB Auto-Process] Inference-only mode, not encrypting: {file_path}")
            return

        # Encrypt the segment file after AI processing is queued
        amcrest = camera_managers.get("amcrest")
        if amcrest:
            try:
                # Add file to pending encryption list (will be encrypted in background)
                amcrest.controller.pending_encryption.append(file_path)
                # Trigger encryption
                encrypted_count = amcrest.encrypt_pending_files()
                if encrypted_count > 0:
                    print(f"[RGB Auto-Process] Encrypting {encrypted_count} file(s) in background")
            except Exception as enc_error:
                print(f"[RGB Auto-Process] Warning: Encryption error: {enc_error}")
        
    except Exception as e:
        print(f"[RGB Auto-Process] Error processing segment: {e}")
        log_system_stats("RGB", "task_submit_error")
        traceback.print_exc()


def _depth_zip_is_stale(zip_path: str, folder_path: str, gz_filenames: list) -> bool:
    """
    True if an existing zip was built from a partial snapshot (e.g. auto-transfer zipped
    while recording was still writing) and must be rebuilt to match the current frame files.
    """
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            n_zip = len([n for n in zf.namelist() if n and not n.endswith("/")])
    except Exception as e:
        print(f"[Depth Zip] Cannot read existing zip (will rebuild): {e}")
        return True
    n_gz = len(gz_filenames)
    if n_gz != n_zip:
        print(
            f"[Depth Zip] Stale zip: archive has {n_zip} member(s), folder has {n_gz} frame file(s) — rebuilding"
        )
        return True
    zip_mtime = os.path.getmtime(zip_path)
    try:
        newest_gz = max(
            os.path.getmtime(os.path.join(folder_path, f)) for f in gz_filenames
        )
    except (ValueError, OSError):
        return False
    if newest_gz > zip_mtime + 1.0:
        print(
            "[Depth Zip] Stale zip: frame files newer than zip (likely partial zip created during recording) — rebuilding"
        )
        return True
    return False


def zip_depth_folder_gz_files(folder_path: str):
    """
    Zip all depth frame files (.png, or .gz in older recordings) in a depth recording folder.
    
    Args:
        folder_path: Path to the folder containing the frame files
        
    Returns:
        Path to the created zip file, or None if failed
    """
    try:
        log_system_stats("DepthZip", "start")
        if not os.path.exists(folder_path):
            print(f"[Depth Zip] Folder not found: {folder_path}")
            return None
        
        # Find all frame files in the folder
        gz_files = [
            f for f in os.listdir(folder_path)
            if is_depth_frame(f) and os.path.isfile(os.path.join(folder_path, f))
        ]
        
        if not gz_files:
            print(f"[Depth Zip] No frame files found in {folder_path}")
            return None
        
        # Create zip file name based on folder name
        folder_name = os.path.basename(folder_path)
        zip_filename = f"{folder_name}.zip"
        zip_path = os.path.join(folder_path, zip_filename)
        
        # If zip exists, ensure it matches the current frame files (avoid stale partial zips from file transfer)
        if os.path.exists(zip_path):
            if _depth_zip_is_stale(zip_path, folder_path, gz_files):
                try:
                    os.remove(zip_path)
                    print(f"[Depth Zip] Removed stale zip for rebuild: {zip_path}")
                except Exception as e:
                    print(f"[Depth Zip] Failed to remove stale zip: {e}")
                    return None
            else:
                print(f"[Depth Zip] Zip file already exists and matches folder: {zip_path}")
                log_system_stats("DepthZip", "end_existing")
                return zip_path
        
        print(f"[Depth Zip] Zipping {len(gz_files)} frame files in {folder_path}...")
        
        zip_start_time = time.time()
        
        # Create zip file
        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
            for gz_file in gz_files:
                gz_file_path = os.path.join(folder_path, gz_file)
                try:
                    # Add file to zip (store with just the filename, not full path)
                    zipf.write(gz_file_path, gz_file)
                except Exception as e:
                    print(f"[Depth Zip] Error adding {gz_file} to zip: {e}")
        
        zip_time = time.time() - zip_start_time
        
        # Verify zip file was created
        if os.path.exists(zip_path):
            zip_size = os.path.getsize(zip_path)
            zip_size_mb = zip_size / (1024 * 1024)
            print(f"[Depth Zip] Successfully created zip file: {zip_path}")
            print(f"[Depth Zip] Zip file size: {zip_size_mb:.2f} MB")
            print(f"[Depth Zip] Zipping completed in {zip_time:.2f} seconds")
            log_system_stats("DepthZip", "end")
            return zip_path
        else:
            print(f"[Depth Zip] Error: Zip file was not created")
            log_system_stats("DepthZip", "error_not_created")
            return None
            
    except Exception as e:
        print(f"[Depth Zip] Error zipping folder {folder_path}: {e}")
        log_system_stats("DepthZip", "error")
        traceback.print_exc()
        return None


def _zip_depth_segment(folder_path: str) -> bool:
    """
    Zip a finished depth segment's frame files before its AI processing (blocking).
    Returns False if zipping failed, in which case the segment is not analysed.
    """
    from utils.mongodb import create_operation_task, update_operation_task

    # Create task record in MongoDB for this zip operation
    zip_task_id = create_operation_task('Zip Depth', folder_path)

    try:
        print(f"[Depth Auto-Process] Starting zip operation for: {folder_path}")
        zip_start_time = time.time()
        
        # Perform the actual zipping (blocking - wait for completion)
        zip_path = zip_depth_folder_gz_files(folder_path)
        
        zip_time = time.time() - zip_start_time
        
        if zip_path:
            print(f"[Depth Auto-Process] Depth files zipped successfully: {zip_path}")
            print(f"[Depth Auto-Process] Zip operation completed in {zip_time:.2f} seconds")
            # Update task record with success
            if zip_task_id:
                update_operation_task(zip_task_id, folder_path, success=True, result={'zip_path': zip_path})
            # Frame files are removed after AI processing (in process_depth_folder) to free disk space.
            # The zip is encrypted right away; the AI reads the frames, not the zip (issue #5).
            from utils.encryption import encrypt_file
            if not encrypt_file(zip_path):
                print(f"[Depth Auto-Process] Could not encrypt {zip_path}; the encryption sweep will retry")
        else:
            # Zip failed
            print(f"[Depth Auto-Process] Zip operation failed for: {folder_path}")
            if zip_task_id:
                update_operation_task(zip_task_id, folder_path, success=False, error='Zip operation returned None')
            had_gz = False
            try:
                had_gz = any(
                    is_depth_frame(n)
                    and os.path.isfile(os.path.join(folder_path, n))
                    for n in os.listdir(folder_path)
                )
            except OSError:
                pass
            if had_gz:
                from utils.send_email import notify_error_alert

                notify_error_alert(
                    throttle_key="depth_zip_failed",
                    throttle_seconds=600.0,
                    error_title="Zip Depth failed",
                    error_details=(
                        "zip_depth_folder_gz_files returned None while frame files "
                        f"were present under {folder_path}"
                    ),
                    action_hint=(
                        "Check disk space, folder permissions, and api_output.log "
                        "for [Depth Zip] messages."
                    ),
                    component="camera_api",
                    folder_path=folder_path,
                )
            return False  # Don't proceed with analysis if zip failed
            
    except Exception as e:
        print(f"[Depth Auto-Process] Error during zip operation: {e}")
        traceback.print_exc()
        
        # Update task record with failure
        if zip_task_id:
            update_operation_task(zip_task_id, folder_path, success=False, error=str(e))
        from utils.send_email import notify_error_alert

        notify_error_alert(
            throttle_key="depth_zip_failed",
            throttle_seconds=600.0,
            error_title="Zip Depth raised an exception",
            error_details=str(e),
            action_hint="See traceback in api_output.log.",
            component="camera_api",
            folder_path=folder_path,
        )
        return False  # Don't proceed with analysis if zip failed
    return True


@_track_segment_finalizing
def handle_depth_segment_complete(folder_path: str):
    """
    Callback function to handle completed depth folder segments.
    First zips all frame files, then triggers depth processing for each completed segment.
    Zipping is done first to improve processing performance.
    """
    try:
        print(f"[Depth Auto-Process] Segment completed: {folder_path}")
        log_system_stats("Depth", "task_submit_start")
        
        if not os.path.exists(folder_path):
            print(f"[Depth Auto-Process] Folder not found: {folder_path}")
            return

        # Step 1: Zip all frame files first (synchronously - wait for completion).
        # Inference-only segments are deleted once their inference is in MongoDB: nothing to zip.
        if is_inference_only():
            print(f"[Depth Auto-Process] Inference-only mode, not zipping: {folder_path}")
        elif not _zip_depth_segment(folder_path):
            return
        
        # Step 2: Wait a bit to ensure camera pipeline has fully released CUDA resources
        # This prevents CUDA conflicts when AI processing initializes
        print(f"[Depth Auto-Process] Waiting 2 seconds for CUDA resources to be released...")
        time.sleep(2.0)
        
        # Step 3: Start AI processing task after zip is complete and CUDA resources are released
        # Get output directory (one level up from depth folder location)
        output_dir = os.path.join(
            os.path.abspath(os.path.join(os.path.dirname(folder_path), os.pardir)),
            'ProcessedOutputs'
        )
        
        # Get task manager and submit depth processing task
        task_manager = get_task_manager()
        task_id = task_manager.create_task(
            process_depth_folder,
            folder_path,
            output_dir,
            False  # Don't delete source depth files - preserve them
        )
        
        print(f"[Depth Auto-Process] AI processing task created: {task_id} for folder: {folder_path}")
        print(f"[Depth Auto-Process] Zip completed, starting depth analysis")
        log_system_stats("Depth", "task_submit_end")
        
    except Exception as e:
        print(f"[Depth Auto-Process] Error processing depth segment: {e}")
        log_system_stats("Depth", "task_submit_error")
        traceback.print_exc()


def initialize_camera_managers():
    """Initialize camera manager objects without connecting to cameras"""
    global camera_managers
    
    # Prevent reinitialization if cameras already exist
    if camera_managers and len(camera_managers) > 0:
        print("[API] Camera managers already initialized, skipping reinitialization")
        print(f"[API] Existing cameras: {list(camera_managers.keys())}")
        print("[API] Call stack for reinitialization attempt:")
        _safe_print_stack(context="reinitialization stack")
        return

    print("=" * 60)
    print("Initializing Camera Manager System")
    print("=" * 60)
    print("[API] Call stack for initialization:")
    _safe_print_stack(context="initialization stack")

    # Create depth camera manager based on config
    print(f"\n[1/3] Creating depth camera manager ({DEPTH_CAMERA_TYPE})...")
    if DEPTH_CAMERA_TYPE.lower() == "femtomega":
        depth_camera = FemtoMegaCamera("femtomega", on_segment_complete=handle_depth_segment_complete)
        camera_managers["femtomega"] = depth_camera
        # Also add as "realsense" for API compatibility
        camera_managers["realsense"] = depth_camera
        print("Femto Mega camera manager created (disconnected)")
        print(f"  Auto-processing: Enabled (processes each 15-minute depth segment)")
        print(f"  Note: API will use 'realsense' endpoint for compatibility")
    else:
        # Default to RealSense
        depth_camera = RealSenseCamera("realsense", on_segment_complete=handle_depth_segment_complete)
        camera_managers["realsense"] = depth_camera
    print("RealSense camera manager created (disconnected)")
    print(f"  Auto-processing: Enabled (processes each 15-minute depth segment)")

    # Create Amcrest camera manager (not connected)
    print("\n[2/3] Creating Amcrest camera manager...")
    amcrest = AmcrestCamera("amcrest", on_segment_complete=handle_amcrest_segment_complete)
    camera_managers["amcrest"] = amcrest
    print("Amcrest camera manager created (disconnected)")
    print(f"  Mode: CV2 (Direct RTSP) - OBS disabled for service compatibility")
    print(f"  Auto-processing: Enabled (processes each 15-minute segment)")

    print("\n" + "=" * 60)
    print("Camera Manager System Ready")
    print(f"Active Depth Camera: {DEPTH_CAMERA_TYPE}")
    print("Cameras will connect when requested via API")
    print("=" * 60 + "\n")

# Include routers
app.include_router(cameras_router, tags=["cameras"])
app.include_router(preview_router, tags=["preview"])
app.include_router(ptz_router, tags=["ptz"])
app.include_router(ai_router, tags=["ai"])
app.include_router(settings_router, prefix="/settings", tags=["settings"])
app.include_router(patient_router, prefix="/patient", tags=["patient"])
app.include_router(transfer_router, prefix="/transfer", tags=["transfer"])
app.include_router(thunderboard_router, prefix="/thunderboard", tags=["thunderboard"])
app.include_router(monitoring_router, tags=["monitoring"])
app.include_router(users_router, prefix="/users", tags=["users"])

@app.get("/")
async def root():
    """Root endpoint"""
    return {"message": "Camera Recording API", "version": CODE_VERSION["describe"]}


@app.get("/version")
async def version():
    """Get the git version of the running backend code (used by deploy/update.ps1)"""
    return CODE_VERSION


@app.get("/busy")
async def busy():
    """
    Report what would be lost if the service stopped now (used by deploy/update.ps1):
    active recordings, segments still being finalized, and pending or running AI tasks.
    """
    reasons = []
    seen_managers = set()
    for camera_id, manager in camera_managers.items():
        # femtomega and realsense can be the same manager
        if id(manager) in seen_managers:
            continue
        seen_managers.add(id(manager))
        status = getattr(manager.recording_status, "value", manager.recording_status)
        if status in (RecordingStatus.RECORDING.value, RecordingStatus.PAUSED.value):
            reasons.append(f"{camera_id} is {status}")

    with _segments_finalizing_lock:
        finalizing = _segments_finalizing
    if finalizing:
        reasons.append(f"{finalizing} segment(s) being zipped, encrypted or queued")

    queue = get_task_manager().get_task_queue_status()
    active_tasks = queue["pending_count"] + queue["processing_count"]
    if active_tasks:
        reasons.append(f"{active_tasks} AI task(s) pending or processing")

    return {"busy": bool(reasons), "reasons": reasons}


@app.get("/username")
async def username():
    """Get the active Windows session username"""
    username = get_active_session_username()
    # "" rather than null when nobody is signed in: the UI lowercases it to check access
    return {"username": username or ""}


def main():
    """Main entry point for running the API server"""
    try:
        # Pass the app object directly instead of string to avoid reimport issues
        uvicorn.run(app, host="127.0.0.1", port=8000, log_level="info")
    except KeyboardInterrupt:
        _record_shutdown_reason("keyboard_interrupt")
        print("[API] Received shutdown signal, cleaning up...")
        # Let the shutdown event handle cleanup
    except Exception as e:
        _record_shutdown_reason(f"fatal_exception:{type(e).__name__}")
        print(f"[API] Fatal error during server execution: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
