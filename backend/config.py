"""
Configuration settings for the camera recording system
All settings are loaded from settings.json for easy configuration across different PCs
"""
import os
import json
from datetime import datetime
from typing import Optional, Dict, Any

# Settings file path
SETTINGS_FILE = os.path.join(os.path.dirname(__file__), "settings.json")

# Project shared drive (UF Health AHC). It also holds other studies' data, so each cart
# writes only into its own folder, named by recording.shared_drive_folder in settings.json.
SHARED_DRIVE_ROOT = r"\\fileserver.example.org\files\dom\share"

# Storage modes (issue #4), set by storage.mode in settings.json or from the UI's Settings page.
# Both modes record into the same dated folders under base_recordings_dir.
#   inference_only (default): every recording on this PC, including ones made before the switch,
#       is deleted once its inference is confirmed in MongoDB. Nothing goes to the shared drive.
#       Follows UF Health IT's rule not to keep data on the cart.
#   local_transfer: recordings are kept on this PC and copied to the shared drive
STORAGE_MODE_LOCAL_TRANSFER = "local_transfer"
STORAGE_MODE_INFERENCE_ONLY = "inference_only"
STORAGE_MODES = (STORAGE_MODE_INFERENCE_ONLY, STORAGE_MODE_LOCAL_TRANSFER)

# Cache for settings
_settings_cache: Optional[Dict[str, Any]] = None


def load_settings() -> Dict[str, Any]:
    """Load settings from settings.json file with defaults"""
    global _settings_cache
    
    if _settings_cache is not None:
        return _settings_cache
    
    # Default settings (used if settings.json doesn't exist or is missing fields)
    default_settings = {
        "gpg": {
            "password": ""
        },
        "recording": {
            "base_recordings_dir": r"C:\Users\Public\IhealApplications\localRecordings\2025_1112 I2CU_CART6",
            # This cart's folder under SHARED_DRIVE_ROOT (e.g. "2021_1013 I2CU_CART5").
            # Empty disables transfers. shared_drive_path, if set, overrides it with a full path.
            "shared_drive_folder": "",
            "shared_drive_path": "",
            "segment_duration": 300,  # 5 minutes in seconds
            "reconnect_delay": 5
        },
        "storage": {
            "mode": STORAGE_MODE_INFERENCE_ONLY
        },
        "shared_drive": {
            # Share account used to log in to the shared drive (e.g. "DOMAIN\\svc-account").
            # Leave username empty to access the share as the service's own Windows account.
            "username": "",
            "password": "",
            # DPAPI-encrypted alternative to password: python -m utils.shared_drive encrypt
            "password_encrypted": ""
        },
        "amcrest": {
            "camera_url": "",
            "camera_ip": "192.168.1.2",
            "camera_user": "admin",
            "camera_password": "",
            "use_obs": False
        },
        "depth_camera": {
            "type": "femtomega",
            "width": 1024,
            "height": 768
        },
        "thunderboard": {
            "mac_address": "04:CD:15:73:07:8B",
            "update_interval": 1.0
        },
        "mongodb": {
            "enabled": False,
            "connection_string": "mongodb://localhost:27017/",
            "database_name": "i2cu_recordings",
            "icu_cart_id": "CART6",
            # Key that encrypts patient information before it is uploaded (base64, 32 bytes).
            # The same on every cart and on the monitoring dashboard. Make one with:
            #   python -m utils.patient_crypto generate-key
            "patient_data_key": "",
            "collections": {
                "rgb_processed": "rgb_processed_outputs",
                "depth_processed": "depth_processed_outputs",
                "accelerometer": "accelerometer_data",
                "environment": "environment_data",
                "monitoring": "system_monitoring",
                "users": "users"
            }
        },
        "ai_processing": {
            "default_fps": 10,
            "recording_fps": 10,
            "amcrest_fps": 10,
            "realsense_fps": 1,  # depth: the rate the AI uses (issue #1)
            "include_mesh_landmarks": True
        },
        "folder_cleanup": {
            "enabled": True,
            "check_frequency_minutes": 1440,
            "check_time": "00:00",
            "retry_transfer_time": "22:00",
            "removal_delay_seconds": 86400,
            "verify_content_hash": False,
            "skip_hash_for_files_larger_mb": 100
        },
        "rabbitmq": {
            "host": "10.0.0.10",
            "port": 5672,
            "username": "CART2",
            "password": "",
            "queue_name": "CART2_queue",
            "preview_depth_queue_name": "CART2_preview_depth_queue",
            "preview_rgb_queue_name": "CART2_preview_rgb_queue",
            "callback_queue_name": "CART2_callback_queue",
            "reconnect_delay": 5,
            # Encrypted connection. Needs a TLS listener on the RabbitMQ server (usually port 5671)
            "tls": {
                "enabled": False,
                "ca_file": "",          # CA certificate of the server, if not a public one
                "server_hostname": ""   # name on the server's certificate, if not host
            },
            # A dashboard preview stops unless renewed within this many seconds
            "preview_lease_seconds": 120,
            # Unread preview frames and command replies expire on the server after this long
            "preview_message_ttl_ms": 5000,
            "callback_message_ttl_ms": 60000
        }
    }
    
    if not os.path.exists(SETTINGS_FILE):
        print(f"[Config] Settings file not found: {SETTINGS_FILE}")
        print(f"[Config] Using default settings")
        _settings_cache = default_settings
        return _settings_cache
    
    try:
        # utf-8-sig also accepts files saved as "UTF-8 with BOM" by some editors
        with open(SETTINGS_FILE, 'r', encoding='utf-8-sig') as f:
            loaded_settings = json.load(f)

        # Merge with defaults to ensure all required fields exist
        _settings_cache = _merge_settings(default_settings, loaded_settings)

        print(f"[Config] Loaded settings from {SETTINGS_FILE}")
        _warn_unfilled_placeholders(loaded_settings)
        return _settings_cache
        
    except json.JSONDecodeError as e:
        print(f"[Config] Error parsing settings.json: {e}")
        print(f"[Config] Using default settings")
        _settings_cache = default_settings
        return _settings_cache
    except Exception as e:
        print(f"[Config] Error loading settings: {e}")
        print(f"[Config] Using default settings")
        _settings_cache = default_settings
        return _settings_cache


def _warn_unfilled_placeholders(loaded: Dict[str, Any]) -> None:
    """Warn about values still left as placeholders from settings.template.json"""
    unfilled = []

    def walk(node: Dict[str, Any], prefix: str) -> None:
        for key, value in node.items():
            if key == "_help":
                continue
            if isinstance(value, dict):
                walk(value, f"{prefix}{key}.")
            elif isinstance(value, str) and ("CHANGE_ME" in value or "CARTID" in value):
                unfilled.append(prefix + key)

    walk(loaded, "")
    if unfilled:
        print("[Config] " + "=" * 60)
        print("[Config] WARNING: settings.json still has placeholder values. Fill these in, then restart:")
        for key in unfilled:
            print(f"[Config]   {key}")
        print("[Config] " + "=" * 60)


def _merge_settings(default: Dict[str, Any], loaded: Dict[str, Any]) -> Dict[str, Any]:
    """Merge loaded settings with defaults, ensuring all required fields exist"""
    merged = default.copy()
    
    for key, value in loaded.items():
        if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
            # Recursively merge nested dictionaries
            merged[key] = _merge_settings(merged[key], value)
        else:
            # Override with loaded value
            merged[key] = value
    
    return merged


def reload_settings():
    """Force reload of settings from file (clears cache)"""
    global _settings_cache
    _settings_cache = None
    return load_settings()


# Getter functions for all settings (for backward compatibility and easy access)

def get_gpg_password() -> str:
    """Get GPG encryption password"""
    settings = load_settings()
    return settings.get("gpg", {}).get("password", "")


def get_base_recordings_dir() -> str:
    """Get base recordings directory"""
    settings = load_settings()
    return settings.get("recording", {}).get("base_recordings_dir", r"C:\Users\Public\IhealApplications\localRecordings")


def get_configured_storage_mode() -> str:
    """storage.mode as set in settings.json: 'inference_only' (default) or 'local_transfer'"""
    mode = (load_settings().get("storage", {}) or {}).get("mode", STORAGE_MODE_INFERENCE_ONLY)
    if mode not in STORAGE_MODES:
        print(f"[Config] Unknown storage.mode '{mode}', using '{STORAGE_MODE_INFERENCE_ONLY}'")
        return STORAGE_MODE_INFERENCE_ONLY
    return mode


def get_storage_mode() -> str:
    """
    The storage mode in effect. Inference-only deletes recordings once their inference is in
    MongoDB, so with MongoDB disabled nothing could ever be deleted or transferred; the cart then
    keeps and transfers recordings (local_transfer) until MongoDB is enabled.
    """
    mode = get_configured_storage_mode()
    mongodb_enabled = (load_settings().get("mongodb", {}) or {}).get("enabled", False)
    if mode == STORAGE_MODE_INFERENCE_ONLY and not mongodb_enabled:
        return STORAGE_MODE_LOCAL_TRANSFER
    return mode


def is_inference_only() -> bool:
    return get_storage_mode() == STORAGE_MODE_INFERENCE_ONLY


def get_shared_drive_path() -> Optional[str]:
    """Get this cart's folder on the shared drive (returns None if not set)"""
    recording = load_settings().get("recording", {})
    path = recording.get("shared_drive_path")
    if path:
        return path
    folder = (recording.get("shared_drive_folder") or "").strip().strip("\\/")
    return os.path.join(SHARED_DRIVE_ROOT, folder) if folder else None


def get_shared_drive_auth() -> Dict[str, Any]:
    """Get shared drive share-account settings (username, password, password_encrypted)"""
    settings = load_settings()
    return settings.get("shared_drive", {}) or {}


def get_segment_duration() -> int:
    """Get segment duration in seconds"""
    settings = load_settings()
    return settings.get("recording", {}).get("segment_duration", 300)


def get_reconnect_delay() -> int:
    """Get reconnect delay in seconds"""
    settings = load_settings()
    return settings.get("recording", {}).get("reconnect_delay", 5)


def get_amcrest_camera_url() -> str:
    """Get Amcrest camera RTSP URL"""
    settings = load_settings()
    return settings.get("amcrest", {}).get("camera_url", "")


def get_amcrest_camera_ip() -> str:
    """Get Amcrest camera IP address"""
    settings = load_settings()
    return settings.get("amcrest", {}).get("camera_ip", "192.168.1.2")


def get_amcrest_camera_user() -> str:
    """Get Amcrest camera username"""
    settings = load_settings()
    return settings.get("amcrest", {}).get("camera_user", "admin")


def get_amcrest_camera_password() -> str:
    """Get Amcrest camera password"""
    settings = load_settings()
    return settings.get("amcrest", {}).get("camera_password", "")


def get_use_obs_for_amcrest() -> bool:
    """Get whether to use OBS for Amcrest (must be False for Windows service)"""
    settings = load_settings()
    return settings.get("amcrest", {}).get("use_obs", False)


def get_depth_camera_type() -> str:
    """Get depth camera type ('realsense' or 'femtomega')"""
    settings = load_settings()
    return settings.get("depth_camera", {}).get("type", "femtomega")


def get_realsense_width() -> int:
    """Get depth camera width (applies to both RealSense and FemtoMega)"""
    settings = load_settings()
    # Support both old "realsense_width" and new "width" for backward compatibility
    depth_camera = settings.get("depth_camera", {})
    return depth_camera.get("width") or depth_camera.get("realsense_width", 1024)


def get_realsense_height() -> int:
    """Get depth camera height (applies to both RealSense and FemtoMega)"""
    settings = load_settings()
    # Support both old "realsense_height" and new "height" for backward compatibility
    depth_camera = settings.get("depth_camera", {})
    return depth_camera.get("height") or depth_camera.get("realsense_height", 768)


def get_thunderboard_mac_address() -> str:
    """Get Thunderboard MAC address from settings.json"""
    settings = load_settings()
    return settings.get("thunderboard", {}).get("mac_address", "04:CD:15:73:07:8B")


def get_thunderboard_update_interval() -> float:
    """Get Thunderboard update interval from settings.json"""
    settings = load_settings()
    return settings.get("thunderboard", {}).get("update_interval", 1.0)


def get_folder_cleanup_enabled() -> bool:
    """Get whether folder cleanup is enabled"""
    settings = load_settings()
    return settings.get("folder_cleanup", {}).get("enabled", True)


def get_folder_cleanup_frequency_minutes() -> int:
    """Get folder cleanup check frequency in minutes"""
    settings = load_settings()
    return settings.get("folder_cleanup", {}).get("check_frequency_minutes", 1440)


def get_folder_cleanup_check_time() -> str:
    """Get folder cleanup check time in HH:MM format"""
    settings = load_settings()
    return settings.get("folder_cleanup", {}).get("check_time", "00:00")


def get_folder_cleanup_removal_delay_seconds() -> int:
    """Get number of seconds to wait after folders are identical before removing"""
    settings = load_settings()
    return settings.get("folder_cleanup", {}).get("removal_delay_seconds", 86400)


def get_folder_cleanup_verify_content_hash() -> bool:
    """Get whether to verify file content using hash (slower but more thorough)"""
    settings = load_settings()
    return settings.get("folder_cleanup", {}).get("verify_content_hash", False)


def get_folder_cleanup_skip_hash_for_files_larger_mb() -> int:
    """Get file size threshold in MB above which to skip hash calculation"""
    settings = load_settings()
    return settings.get("folder_cleanup", {}).get("skip_hash_for_files_larger_mb", 100)


def get_folder_cleanup_max_days_to_check() -> int:
    """Get maximum number of days to check (only folders from the last N days will be checked)"""
    settings = load_settings()
    return settings.get("folder_cleanup", {}).get("max_days_to_check", 5)


def get_folder_cleanup_retry_transfer_time() -> str:
    """Get retry transfer time in HH:MM format"""
    settings = load_settings()
    return settings.get("folder_cleanup", {}).get("retry_transfer_time", "22:00")


# Initialize settings on module load (must be before module-level variables)
load_settings()

# Module-level variables for backward compatibility (they call the getters)
# These maintain compatibility with existing imports
# Note: These are evaluated at import time, so settings must be loaded first
GPG_PASSWORD = get_gpg_password()
USE_OBS_FOR_AMCREST = get_use_obs_for_amcrest()
BASE_RECORDINGS_DIR = get_base_recordings_dir()
SHARED_DRIVE_PATH = get_shared_drive_path()
AMCREST_CAMERA_URL = get_amcrest_camera_url()
AMCREST_CAMERA_IP = get_amcrest_camera_ip()
AMCREST_CAMERA_USER = get_amcrest_camera_user()
AMCREST_CAMERA_PASSWORD = get_amcrest_camera_password()
SEGMENT_DURATION = get_segment_duration()
RECONNECT_DELAY = get_reconnect_delay()
REALSENSE_WIDTH = get_realsense_width()
REALSENSE_HEIGHT = get_realsense_height()
DEPTH_CAMERA_TYPE = get_depth_camera_type()


def get_date_folder():
    """Get the current date folder in MM-DD-YYYY format"""
    return datetime.now().strftime("%m-%d-%Y")


def get_recording_paths():
    """
    Get the current date-based recording paths for all data types.
    Checks if the current date folder exists and creates it if needed.
    
    Returns:
        dict with keys: 'rgb', 'depth', 'processed_outputs', 'accelerometer', 'environment_data'
    """
    date_folder = get_date_folder()
    base_dir = get_base_recordings_dir()
    date_path = os.path.join(base_dir, date_folder)
    
    paths = {
        'rgb': os.path.join(date_path, 'RGB'),
        'depth': os.path.join(date_path, 'Depth'),
        'processed_outputs': os.path.join(date_path, 'ProcessedOutputs'),
        'accelerometer': os.path.join(date_path, 'AccelerometerData'),
        'environment_data': os.path.join(date_path, 'EnvironmentData')
    }
    
    # Check if the date folder exists, create it if it doesn't
    if not os.path.exists(date_path):
        print(f"[Config] Creating new date folder: {date_path}")
        # Create subdirectories if they don't exist
        for path in paths.values():
            os.makedirs(path, exist_ok=True)
    elif not os.path.isdir(date_path):
        # Path exists but is not a directory - this shouldn't happen, but handle it
        print(f"[Config] Warning: {date_path} exists but is not a directory")
        for path in paths.values():
            os.makedirs(path, exist_ok=True)
    
    print(f"[Config] Date folder: {date_path}")
    return paths
