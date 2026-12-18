"""
Status Manager - Aggregates and saves system status to MongoDB
Tracks all important information about current progress and status
"""
import os
import json
import threading
import time
import uuid
import asyncio
from datetime import datetime
from typing import Dict, Any, Optional

# Session ID for this service instance (generated on first import)
_service_session_id: Optional[str] = None


def get_service_session_id() -> str:
    """Get or generate the service session ID (unique per service start)"""
    global _service_session_id
    if _service_session_id is None:
        _service_session_id = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
        print(f"[StatusManager] Service session ID: {_service_session_id}")
    return _service_session_id


def load_settings() -> Dict[str, Any]:
    """Load settings.json"""
    try:
        current_dir = os.path.dirname(os.path.abspath(__file__))
        backend_dir = os.path.dirname(current_dir)
        settings_path = os.path.join(backend_dir, 'settings.json')
        if os.path.exists(settings_path):
            with open(settings_path, 'r', encoding='utf-8') as f:
                return json.load(f)
    except Exception as e:
        print(f"[StatusManager] Error loading settings: {e}")
    return {}


def load_current_patient() -> Dict[str, Any]:
    """Load the patient records (current patient and history), stored encrypted on this PC"""
    try:
        from utils import patient_store
        return patient_store.load()
    except Exception as e:
        print(f"[StatusManager] Error loading current_patient: {e}")
    return {}


def load_tasks() -> Dict[str, Any]:
    """Load tasks from MongoDB"""
    try:
        from utils.mongodb import get_tasks_from_mongodb
        tasks = get_tasks_from_mongodb()
        if tasks:
            return tasks
        else:
            print(f"[StatusManager] No tasks found in MongoDB")
            return {}
    except Exception as e:
        print(f"[StatusManager] Error loading tasks from MongoDB: {e}")
        import traceback
        traceback.print_exc()
        return {}


def get_accelerometer_processing_status() -> Dict[str, Any]:
    """Get accelerometer-related task status from MongoDB (GT3X→CSV conversion + CSV model pipeline)."""
    try:
        tasks = load_tasks()
        
        # CSV ONNX model pipeline (TaskManager / process_accelerometer_file)
        accel_tasks = {
            task_id: task for task_id, task in tasks.items()
            if task.get('task_type') == 'Accelerometer'
        }
        
        # GT3X → CSV conversion (create_operation_task / update_operation_task in gt3x_watcher)
        gt3x_tasks = {
            task_id: task for task_id, task in tasks.items()
            if task.get('task_type') == 'Accel to CSV'
        }
        
        def _summarize(task_subset: Dict[str, Any]) -> Dict[str, Any]:
            status_counts = {
                'pending': 0,
                'processing': 0,
                'completed': 0,
                'failed': 0
            }
            latest_task = None
            latest_time = None
            for task_id, task in task_subset.items():
                task_status = task.get('status', 'unknown').lower()
                if task_status in status_counts:
                    status_counts[task_status] += 1
                created_at = task.get('created_at')
                if created_at:
                    if latest_time is None or created_at > latest_time:
                        latest_time = created_at
                        latest_task = {
                            'task_id': task_id,
                            'status': task_status,
                            'created_at': created_at,
                            'file_path': task.get('file_path'),
                            'progress': task.get('progress', 0)
                        }
            return {
                'total_tasks': len(task_subset),
                'pending': status_counts['pending'],
                'processing': status_counts['processing'],
                'completed': status_counts['completed'],
                'failed': status_counts['failed'],
                'latest_task': latest_task,
            }
        
        model_summary = _summarize(accel_tasks)
        gt3x_summary = _summarize(gt3x_tasks)
        
        return {
            'enabled': True,
            'total_tasks': model_summary['total_tasks'],
            'pending': model_summary['pending'],
            'processing': model_summary['processing'],
            'completed': model_summary['completed'],
            'failed': model_summary['failed'],
            'latest_task': model_summary['latest_task'],
            'accelerometer_model': model_summary,
            'gt3x_to_csv': gt3x_summary,
            'last_updated': datetime.now().isoformat()
        }
        
    except Exception as e:
        print(f"[StatusManager] Error getting accelerometer status: {e}")
        return {
            'enabled': False,
            'error': str(e)
        }


def get_recording_status(camera_managers: Optional[Dict] = None) -> Dict[str, Any]:
    """Get recording status from camera managers and Thunderboard"""
    recording_status = {
        'cameras': {
            'depth_camera': None,
            'rgb_camera': None
        },
        'thunderboard': None,
        'any_recording': False,
        'any_connected': False
    }
    
    if not camera_managers:
        return recording_status

    from models.enums import RecordingStatus, CameraStatus

    # Track which managers we've already processed (to avoid duplicates)
    processed_managers = set()
        
    # Process cameras in a specific order to prefer femtomega over realsense
    camera_order = ["femtomega", "realsense", "amcrest"]
    
    for camera_id in camera_order:
        if camera_id not in camera_managers:
            continue
        
        manager = camera_managers[camera_id]
        
        # Skip if we've already processed this manager (femtomega and realsense share the same manager)
        if id(manager) in processed_managers:
            continue
        
        try:
            if hasattr(manager, 'get_status'):
                status = manager.get_status()
                
                # Get status values from the response
                connection_status = status.status.value if hasattr(status.status, 'value') else str(status.status)
                recording_status_val = status.recording_status.value if hasattr(status.recording_status, 'value') else str(status.recording_status)
                
                # Get ISO datetime strings from the response (already converted by controller)
                recording_start_time = getattr(status, 'recording_start_time', None)
                paused_at = getattr(status, 'paused_at', None)
                
                # Get Unix timestamps from manager's internal attributes for calculations
                recording_start_time_unix = getattr(manager, 'recording_start_time', None)
                paused_at_unix = getattr(manager, 'paused_at', None)
                total_paused_duration = getattr(manager, 'total_paused_duration', 0)
                
                # Calculate current recording duration in seconds using Unix timestamps
                recording_duration_seconds = 0
                if recording_start_time_unix:
                    import time
                    now = time.time()
                    
                    if recording_status_val == "recording":
                        # Currently recording - calculate elapsed time minus paused duration
                        recording_duration_seconds = max(0, int(now - recording_start_time_unix - total_paused_duration))
                    elif recording_status_val == "paused" and paused_at_unix:
                        # Currently paused - calculate time up to pause moment
                        recording_duration_seconds = max(0, int(paused_at_unix - recording_start_time_unix - total_paused_duration))
                    elif recording_status_val == "stopped":
                        # Stopped - calculate final duration
                        if paused_at_unix:
                            # Use paused_at as end time if available
                            recording_duration_seconds = max(0, int(paused_at_unix - recording_start_time_unix - total_paused_duration))
                        else:
                            # If no paused_at, recording was stopped without pause, duration is 0
                            recording_duration_seconds = 0
                
                # Format duration as HH:MM:SS for readability
                def format_duration(seconds):
                    """Format seconds as HH:MM:SS"""
                    hours = seconds // 3600
                    minutes = (seconds % 3600) // 60
                    secs = seconds % 60
                    return f"{hours:02d}:{minutes:02d}:{secs:02d}"
                
                status_dict = {
                    'camera_id': status.camera_id,
                    'connection_status': connection_status,  # connected/disconnected/error
                    'recording_status': recording_status_val,  # stopped/recording/paused/error
                    'recording_start_time': recording_start_time,  # ISO datetime string
                    'paused_at': paused_at,  # ISO datetime string when paused
                    'total_paused_duration': total_paused_duration,  # Total seconds paused
                    'recording_duration_seconds': recording_duration_seconds,  # Current recording duration in seconds
                    'recording_duration_formatted': format_duration(recording_duration_seconds),  # Formatted as HH:MM:SS
                    'message': getattr(status, 'message', None),
                    # Additional status flags for easy checking
                    'is_connected': connection_status == "connected",
                    'is_recording': recording_status_val == "recording",
                    'is_paused': recording_status_val == "paused",
                    'is_stopped': recording_status_val == "stopped"
                }
                
                # Determine camera type and assign
                if camera_id in ["femtomega", "realsense"]:
                    recording_status['cameras']['depth_camera'] = status_dict
                elif camera_id == "amcrest":
                    recording_status['cameras']['rgb_camera'] = status_dict
                
                # Check if recording
                if hasattr(status, 'recording_status'):
                    if status.recording_status == RecordingStatus.RECORDING:
                        recording_status['any_recording'] = True
                
                # Check if connected
                if hasattr(status, 'status'):
                    if status.status == CameraStatus.CONNECTED:
                        recording_status['any_connected'] = True
                
                # Mark this manager as processed
                processed_managers.add(id(manager))
        except Exception as e:
            print(f"[StatusManager] Error getting status for {camera_id}: {e}")
            error_dict = {
                'camera_id': camera_id,
                'error': str(e)
            }
            if camera_id in ["femtomega", "realsense"]:
                recording_status['cameras']['depth_camera'] = error_dict
            elif camera_id == "amcrest":
                recording_status['cameras']['rgb_camera'] = error_dict
    
    # Get Thunderboard status
    try:
        from routes.thunderboard import get_manager
        thunderboard_manager = get_manager()
        
        if thunderboard_manager:
            # Get Thunderboard status information
            thunderboard_status = {
                'device_id': 'thunderboard',
                'connection_status': 'connected' if thunderboard_manager.is_connected else 'disconnected',
                'streaming_status': 'streaming' if thunderboard_manager.is_streaming else 'stopped',
                'csv_recording': thunderboard_manager.csv_file is not None,
                'csv_file_path': getattr(thunderboard_manager, 'csv_file_path', None),
                'latest_data': thunderboard_manager.get_latest_data() if thunderboard_manager.is_connected else None,
                'message': 'OK' if thunderboard_manager.is_connected else 'Not connected',
                # Additional status flags for easy checking
                'is_connected': thunderboard_manager.is_connected,
                'is_streaming': thunderboard_manager.is_streaming,
                'is_recording': thunderboard_manager.csv_file is not None
            }
            
            recording_status['thunderboard'] = thunderboard_status
            
            # Note: Thunderboard status does NOT affect any_connected or any_recording flags
            # These flags only reflect camera status
    except Exception as e:
        print(f"[StatusManager] Error getting Thunderboard status: {e}")
        # Don't fail if Thunderboard is not available
        recording_status['thunderboard'] = {
            'device_id': 'thunderboard',
            'connection_status': 'error',
            'streaming_status': 'error',
            'message': f'Error: {str(e)}',
            'is_connected': False,
            'is_streaming': False,
            'is_recording': False
        }
    
    return recording_status

def get_local_storage_status() -> Dict[str, Any]:
    """Get local storage status"""
    try:
        import shutil
        # For now, use BASE_RECORDINGS_DIR from config, or default to /recordings
        try:
            from config import BASE_RECORDINGS_DIR
            recordings_path = BASE_RECORDINGS_DIR
        except ImportError:
            recordings_path = "/Error/recordings"
        except Exception:
            recordings_path = "/Error/recordings"

        if not os.path.exists(recordings_path):
            return {
                "path": recordings_path,
                "error": "Path does not exist"
            }
        usage = shutil.disk_usage(recordings_path)
        local_storage = {
            "path": recordings_path,
            "total_GB": round(usage.total / (1024**3), 2),
            "used_GB": round(usage.used / (1024**3), 2),
            "free_GB": round(usage.free / (1024**3), 2),
            "percent_used": round(usage.used / usage.total * 100, 1)
        }
        return local_storage
    except Exception as e:
        print(f"[StatusManager] Error getting local storage status: {e}")
        return {}

def get_task_summary(tasks: Dict[str, Any]) -> Dict[str, Any]:
    """Get summary of tasks"""
    summary = {
        'total': len(tasks),
        'pending': 0,
        'processing': 0,
        'completed': 0,
        'failed': 0,
        'cancelled': 0
    }
    
    for task_id, task in tasks.items():
        status = task.get('status', 'unknown')
        if status == 'pending':
            summary['pending'] += 1
        elif status == 'processing':
            summary['processing'] += 1
        elif status == 'completed':
            summary['completed'] += 1
        elif status == 'failed':
            summary['failed'] += 1
        elif status == 'cancelled':
            summary['cancelled'] += 1
    
    return summary


def get_transfer_history() -> list:
    """Get file transfer history from MongoDB"""
    try:
        transfers = load_file_transfers()
        return transfers.get('history', [])
    except Exception as e:
        print(f"[StatusManager] Error loading transfer history from MongoDB: {e}")
        return []


def get_folder_removal_history() -> list:
    """Get folder removal history from MongoDB (loaded from separate documents)"""
    try:
        from utils.mongodb import get_folder_cleanup_records_from_mongodb
        records = get_folder_cleanup_records_from_mongodb()
        return records
    except Exception as e:
        print(f"[StatusManager] Error loading folder removal history from MongoDB: {e}")
        import traceback
        traceback.print_exc()
        return []


def load_file_transfers() -> Dict[str, Any]:
    """Load file_transfers from MongoDB"""
    try:
        from utils.mongodb import get_file_transfers_from_mongodb
        transfers = get_file_transfers_from_mongodb()
        if transfers:
            return transfers
        else:
            return {
                'history': [],
                'last_transfer': None,
                'total_transfers': 0,
                'successful_transfers': 0,
                'failed_transfers': 0
            }
    except Exception as e:
        print(f"[StatusManager] Error loading file_transfers from MongoDB: {e}")
        import traceback
        traceback.print_exc()
        return {
            'history': [],
            'last_transfer': None,
            'total_transfers': 0,
            'successful_transfers': 0,
            'failed_transfers': 0
        }


def add_transfer_record(transfer_result: Dict[str, Any]):
    """Add a file transfer record to MongoDB"""
    try:
        from utils.mongodb import add_transfer_record_to_mongodb
        add_transfer_record_to_mongodb(transfer_result)
    except Exception as e:
        print(f"[StatusManager] Error adding transfer record: {e}")
        import traceback
        traceback.print_exc()


def add_folder_removal_record(date_folder: str, removal_result: Dict[str, Any]):
    """Add a folder removal record to history (saved as separate document in MongoDB)"""
    print(f"[StatusManager] add_folder_removal_record() called for: {date_folder}, removed: {removal_result.get('removed', False)}")
    try:
        # Save directly to MongoDB as a separate document
        from utils.mongodb import add_folder_cleanup_record_to_mongodb
        success = add_folder_cleanup_record_to_mongodb(date_folder, removal_result)
        
        if success:
            print(f"[StatusManager] Successfully saved folder removal record to MongoDB (date_folder: {date_folder})")
        else:
            print(f"[StatusManager] Failed to save folder removal record to MongoDB")
    except Exception as e:
        print(f"[StatusManager] Error adding folder removal record: {e}")
        import traceback
        traceback.print_exc()


def load_status() -> Dict[str, Any]:
    """Load existing status from MongoDB"""
    try:
        from utils.mongodb import get_status_from_mongodb
        status = get_status_from_mongodb()
        return status if status else {}
    except Exception as e:
        print(f"[StatusManager] Error loading status from MongoDB: {e}")
        import traceback
        traceback.print_exc()
        return {}


def save_status(status: Dict[str, Any]):
    """Save status to MongoDB"""
    try:
        status['last_updated'] = datetime.now().isoformat()
        from utils.mongodb import save_status_to_mongodb
        save_status_to_mongodb(status)
    except Exception as e:
        print(f"[StatusManager] Error saving status to MongoDB: {e}")
        import traceback
        traceback.print_exc()


def generate_status(camera_managers: Optional[Dict] = None) -> Dict[str, Any]:
    """
    Generate complete status by aggregating all important information.
    
    Args:
        camera_managers: Optional dict of camera managers to get recording status
        
    Returns:
        Complete status dictionary
    """
    # Load existing status to preserve history
    status = load_status()
    print(f"[StatusManager] generate_status() called - loaded existing status")
    
    # Get recording status
    new_recording_status = get_recording_status(camera_managers)
    
    # If camera_managers is None, preserve existing camera status but update Thunderboard
    if camera_managers is None and 'recording' in status:
        existing_recording = status.get('recording', {})
        # Preserve existing camera statuses
        if 'cameras' in existing_recording:
            new_recording_status['cameras'] = existing_recording['cameras']
        # Preserve existing any_recording and any_connected flags (camera-only)
        if 'any_recording' in existing_recording:
            new_recording_status['any_recording'] = existing_recording['any_recording']
        if 'any_connected' in existing_recording:
            new_recording_status['any_connected'] = existing_recording['any_connected']
    
    # Get accelerometer processing status
    accel_status = get_accelerometer_processing_status()
    
    # Build complete status (settings, tasks, current_patient, and folder_cleanup are NOT included - they're stored separately)
    # Get local storage status
    local_storage_status = get_local_storage_status()

    # Storage mode (issue #4): inference_only or local_transfer, and the last cleanup's counts
    try:
        from utils.storage_mode import get_storage_status
        storage = get_storage_status()
        storage_mode_status = {
            'mode': storage['mode'],
            'configured_mode': storage['configured_mode'],
            'last_cleanup': storage['last_cleanup'],
        }
    except Exception as storage_error:
        print(f"[StatusManager] Could not read storage mode: {storage_error}")
        storage_mode_status = None

    status.update({
        'timestamp': datetime.now().isoformat(),
        'recording': new_recording_status,
        'accelerometer_processing': accel_status,
        'local_storage': local_storage_status,
        'storage_mode': storage_mode_status,
    })
    
    print(f"[StatusManager] generate_status() complete - folder_cleanup is stored separately in MongoDB")
    return status


def update_status(camera_managers: Optional[Dict] = None):
    """
    Update and save system status to MongoDB.
    Call this at critical steps throughout the system.
    
    Args:
        camera_managers: Optional dict of camera managers to get recording status.
                        If None, will try to use the stored reference from scheduler.
    """
    # If a device disconnects unexpectedly while the system is "supposed to be live"
    # (recording/preview running), try to reconnect once, then write status again.
    #
    # This prevents UI disconnect actions from being immediately undone.
    global _auto_reconnect_last_attempt_time

    try:
        if camera_managers is None:
            camera_managers = get_camera_managers_ref()
        
        status = generate_status(camera_managers)
        save_status(status)

        # Decide whether auto-reconnect is allowed (avoid undoing explicit disconnects)
        from models.enums import CameraStatus, RecordingStatus

        any_preview_or_recording = False
        processed_mgr_ids = set()
        disconnected_camera_mgrs = []
        # Track managers that were expected to be recording/previewing so we can restart after reconnect
        intended_recording_managers = []

        if camera_managers:
            for manager in camera_managers.values():
                if id(manager) in processed_mgr_ids:
                    continue
                processed_mgr_ids.add(id(manager))

                # System should be "live" if recording or preview is active.
                if (
                    getattr(manager, "recording_status", None)
                    in (RecordingStatus.RECORDING, RecordingStatus.PAUSED)
                    or getattr(manager, "preview_active", False)
                ):
                    any_preview_or_recording = True
                    intended_recording_managers.append(manager)

                if getattr(manager, "status", None) in (
                    CameraStatus.DISCONNECTED,
                    CameraStatus.ERROR,
                ):
                    disconnected_camera_mgrs.append(manager)

        # Environment sensor == Thunderboard
        thunderboard_disconnected = False
        try:
            from routes.thunderboard import get_manager as get_thunderboard_manager

            tb_manager = get_thunderboard_manager()
            thunderboard_disconnected = not tb_manager.is_connected
        except Exception as e:
            # If Thunderboard manager isn't available, just skip env reconnect.
            print(f"[StatusManager] Thunderboard reconnect check failed: {e}")

        reconnect_needed = (
            any_preview_or_recording
            and (bool(disconnected_camera_mgrs) or thunderboard_disconnected)
        )

        now = time.time()
        if reconnect_needed and (now - _auto_reconnect_last_attempt_time) >= _auto_reconnect_cooldown_seconds:
            # Only one reconnect attempt at a time (prevents racey connect/disconnect storms)
            if _auto_reconnect_lock.acquire(blocking=False):
                try:
                    _auto_reconnect_last_attempt_time = now

                    # Connect cameras (sync connect() for these managers)
                    for manager in disconnected_camera_mgrs:
                        try:
                            if hasattr(manager, "connect") and callable(manager.connect):
                                manager.connect()
                                print(f"[StatusManager] Camera auto-connected")
                        except Exception as cam_err:
                            print(f"[StatusManager] Camera auto-connect failed: {cam_err}")

                    # Connect Thunderboard (async connect() -> run in a temporary event loop thread)
                    if thunderboard_disconnected:
                        try:
                            from routes.thunderboard import get_manager as get_thunderboard_manager

                            tb_manager = get_thunderboard_manager()
                            if not tb_manager.is_connected:
                                _run_coro_in_thread(tb_manager.connect(), timeout=35)
                                print(f"[StatusManager] Thunderboard auto-connected")
                        except Exception as tb_err:
                            print(f"[StatusManager] Thunderboard auto-connect failed: {tb_err}")

                    # Regenerate status and write again
                    updated_status = generate_status(camera_managers)
                    save_status(updated_status)

                    # If we auto-reconnected devices that were supposed to be recording/previewing,
                    # attempt to start recording on those managers now that they're connected.
                    try:
                        from models.enums import RecordingStatus, CameraStatus
                        for manager in intended_recording_managers:
                            try:
                                # Only attempt if manager is connected now
                                if getattr(manager, 'status', None) == CameraStatus.CONNECTED:
                                    # If not already recording, call start_recording()
                                    if getattr(manager, 'recording_status', None) != RecordingStatus.RECORDING:
                                        if hasattr(manager, 'start_recording') and callable(manager.start_recording):
                                            started = manager.start_recording()
                                            print(f"[StatusManager] Auto-started recording on {getattr(manager, 'camera_id', str(manager))}: {started}")
                            except Exception as start_err:
                                print(f"[StatusManager] Failed to auto-start recording on manager: {start_err}")
                    except Exception as e:
                        print(f"[StatusManager] Auto-start recording exception: {e}")
                finally:
                    _auto_reconnect_lock.release()
    except Exception as e:
        print(f"[StatusManager] Error updating status: {e}")
        import traceback
        traceback.print_exc()


# Globals for auto-reconnect behavior in update_status()
_auto_reconnect_lock = threading.Lock()
_auto_reconnect_last_attempt_time = 0.0
_auto_reconnect_cooldown_seconds = 30.0


def _run_coro_in_thread(coro, timeout: float = 30.0):
    """
    Run an async coroutine to completion from synchronous code.

    Used for ThunderboardManager.connect() since it's async.
    """
    result = {"ok": None, "err": None}

    def _runner():
        local_loop = None
        try:
            local_loop = asyncio.new_event_loop()
            asyncio.set_event_loop(local_loop)
            result["ok"] = local_loop.run_until_complete(
                asyncio.wait_for(coro, timeout=timeout)
            )
        except Exception as e:
            result["err"] = e
        finally:
            if local_loop is not None:
                try:
                    local_loop.close()
                except Exception:
                    pass

    t = threading.Thread(target=_runner, daemon=True, name="ThunderboardReconnect")
    t.start()
    t.join(timeout=timeout + 5)
    return result["ok"]


# Background task for periodic status updates during recording
_status_update_thread = None
_status_update_running = False
_camera_managers_ref = None

# Background task for MongoDB uploads
_mongodb_upload_thread = None
_mongodb_upload_running = False
_last_mongodb_upload_time = 0
_mongodb_upload_debounce_seconds = 5  # Minimum 5 seconds between uploads


def get_camera_managers_ref() -> Optional[Dict]:
    """Get the camera managers reference for status updates"""
    return _camera_managers_ref


def get_last_mongodb_upload_time() -> float:
    """Get last MongoDB upload time (for debouncing)"""
    return _last_mongodb_upload_time


def set_last_mongodb_upload_time(timestamp: float):
    """Set last MongoDB upload time (for debouncing)"""
    global _last_mongodb_upload_time
    _last_mongodb_upload_time = timestamp


def get_mongodb_upload_debounce_seconds() -> int:
    """Get MongoDB upload debounce interval"""
    return _mongodb_upload_debounce_seconds


def _status_update_worker():
    """Background worker that periodically updates status when cameras are recording"""
    global _status_update_running, _camera_managers_ref
    
    update_interval = 5  # Update every 5 seconds when recording
    
    while _status_update_running:
        try:
            # Check if any camera is recording
            any_recording = False
            if _camera_managers_ref:
                from models.enums import RecordingStatus
                for manager in _camera_managers_ref.values():
                    if hasattr(manager, 'recording_status'):
                        if manager.recording_status == RecordingStatus.RECORDING:
                            any_recording = True
                            break
            
            # Only update if recording is active (to avoid unnecessary file writes)
            if any_recording:
                update_status(_camera_managers_ref)
            
            # Sleep for update interval
            time.sleep(update_interval)
        except Exception as e:
            print(f"[StatusManager] Error in status update worker: {e}")
            time.sleep(update_interval)


def start_status_update_scheduler(camera_managers: Optional[Dict] = None):
    """
    Start the background status update scheduler.
    Updates status in MongoDB periodically when cameras are recording.
    
    Args:
        camera_managers: Optional dict of camera managers to monitor
    """
    global _status_update_thread, _status_update_running, _camera_managers_ref
    
    if _status_update_running:
        print("[StatusManager] Status update scheduler is already running")
        return
    
    _camera_managers_ref = camera_managers
    _status_update_running = True
    _status_update_thread = threading.Thread(
        target=_status_update_worker,
        daemon=True,
        name="StatusUpdateScheduler"
    )
    _status_update_thread.start()
    print("[StatusManager] Status update scheduler started")


def stop_status_update_scheduler():
    """Stop the status update scheduler"""
    global _status_update_running
    
    if not _status_update_running:
        return
    
    _status_update_running = False
    print("[StatusManager] Status update scheduler stopped")


def set_camera_managers_for_scheduler(camera_managers: Optional[Dict] = None):
    """Update the camera managers reference for the scheduler"""
    global _camera_managers_ref
    _camera_managers_ref = camera_managers


def _mongodb_upload_worker():
    """Background worker that periodically uploads status to MongoDB every 60 seconds"""
    global _mongodb_upload_running, _last_mongodb_upload_time
    
    upload_interval = 60  # Upload every 60 seconds
    
    while _mongodb_upload_running:
        try:
            current_time = time.time()
            time_since_last_upload = current_time - _last_mongodb_upload_time
            
            if time_since_last_upload >= _mongodb_upload_debounce_seconds:
                from utils.mongodb import upload_status_json_to_mongodb
                upload_status_json_to_mongodb()
                _last_mongodb_upload_time = current_time

            # The patient records too: an upload that failed when the patient was changed (MongoDB
            # unreachable) is repeated here instead of leaving the dashboard out of date
            try:
                from utils.mongodb import upload_current_patient_to_mongodb
                upload_current_patient_to_mongodb()
            except Exception as patient_error:
                print(f"[StatusManager] Error uploading patient records: {patient_error}")
            
            time.sleep(upload_interval)
        except Exception as e:
            print(f"[StatusManager] Error in MongoDB upload worker: {e}")
            time.sleep(upload_interval)


def start_mongodb_upload_scheduler():
    """Start the background MongoDB upload scheduler"""
    global _mongodb_upload_thread, _mongodb_upload_running
    
    if _mongodb_upload_running:
        print("[StatusManager] MongoDB upload scheduler is already running")
        return
    
    _mongodb_upload_running = True
    _mongodb_upload_thread = threading.Thread(
        target=_mongodb_upload_worker,
        daemon=True,
        name="MongoDBUploadScheduler"
    )
    _mongodb_upload_thread.start()
    print("[StatusManager] MongoDB upload scheduler started")


def stop_mongodb_upload_scheduler():
    """Stop the MongoDB upload scheduler"""
    global _mongodb_upload_running
    
    if not _mongodb_upload_running:
        return
    
    _mongodb_upload_running = False
    print("[StatusManager] MongoDB upload scheduler stopped")

