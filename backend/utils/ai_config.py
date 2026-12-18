"""
Recording and AI Configuration Management
Handles reading and writing camera recording and AI processing settings from/to settings.json
"""
import json
import os
from typing import Optional, Dict, Any
from config import load_settings, SETTINGS_FILE

# Path to the settings file (in the backend directory)
CONFIG_FILE = SETTINGS_FILE

# Default FPS constant - can be overridden by config file
DEFAULT_FPS = 1

DEFAULT_CONFIG = {
    "default_fps": DEFAULT_FPS,
    "recording_fps": DEFAULT_FPS,
    "ai_processing_fps": DEFAULT_FPS,
    "amcrest_fps": DEFAULT_FPS,
    "realsense_fps": DEFAULT_FPS,
    "include_mesh_landmarks": True,
    "description": {
        "default_fps": "Default frame rate used for all cameras when not explicitly set (1-30 FPS)",
        "recording_fps": "Unified recording frame rate for both cameras (1-30 FPS). Uses default_fps if not set",
        "ai_processing_fps": "Frame rate for AI model processing (1-30 FPS). Controls how many frames per second are processed by AI models. Uses default_fps if not set",
        "amcrest_fps": "Recording frame rate for Amcrest RGB camera (1-30 FPS). Overrides recording_fps if set. Uses default_fps if not set",
        "realsense_fps": "Recording frame rate for RealSense depth camera (1-30 FPS). Overrides recording_fps if set. Uses default_fps if not set",
        "include_mesh_landmarks": "Whether to include MediaPipe mesh landmarks in AI JSON output (true/false)"
    }
}


def load_ai_config() -> Dict[str, Any]:
    """
    Load recording and AI configuration from settings.json file.
    Returns default config if file doesn't exist or is invalid.
    
    Returns:
        dict: Configuration dictionary with keys:
            - recording_fps (int): Unified recording FPS for both cameras
            - ai_processing_fps (int): FPS for AI model processing
            - amcrest_fps (int): RGB camera recording FPS
            - realsense_fps (int): Depth camera recording FPS
            - include_mesh_landmarks (bool): Include mesh landmarks in AI output
    """
    try:
        settings = load_settings()
        ai_config = settings.get('ai_processing', {})
        
        # Get default_fps from config, fallback to DEFAULT_FPS constant
        default_fps = ai_config.get('default_fps', DEFAULT_FPS)
        # Get recording_fps (unified setting), fallback to default_fps
        recording_fps = ai_config.get('recording_fps', default_fps)
        # Get ai_processing_fps, fallback to default_fps
        ai_processing_fps = ai_config.get('ai_processing_fps', default_fps)
        # Individual camera FPS can override the unified setting
        return {
            'recording_fps': recording_fps,
            'ai_processing_fps': ai_processing_fps,
            'amcrest_fps': ai_config.get('amcrest_fps', recording_fps),
            'realsense_fps': ai_config.get('realsense_fps', default_fps),
            'include_mesh_landmarks': ai_config.get('include_mesh_landmarks', True)
        }
    except Exception as e:
        print(f"Error loading AI config: {e}")
        return {
            'recording_fps': DEFAULT_CONFIG['recording_fps'],
            'ai_processing_fps': DEFAULT_CONFIG['ai_processing_fps'],
            'amcrest_fps': DEFAULT_CONFIG['amcrest_fps'],
            'realsense_fps': DEFAULT_CONFIG['realsense_fps'],
            'include_mesh_landmarks': DEFAULT_CONFIG['include_mesh_landmarks']
        }


def save_ai_config(config: Dict[str, Any]) -> bool:
    """
    Save recording and AI configuration to settings.json file.
    
    Args:
        config: Dictionary with configuration values
        
    Returns:
        bool: True if successful, False otherwise
    """
    try:
        # Get default_fps from config or use constant
        default_fps = config.get('default_fps', DEFAULT_FPS)
        # Validate FPS ranges
        recording_fps = config.get('recording_fps', default_fps)
        ai_processing_fps = config.get('ai_processing_fps', default_fps)
        amcrest_fps = config.get('amcrest_fps', recording_fps)
        realsense_fps = config.get('realsense_fps', default_fps)
        
        # Validate default_fps range
        if not isinstance(default_fps, int) or default_fps < 1 or default_fps > 30:
            raise ValueError("default_fps must be between 1 and 30 FPS")
        
        if not isinstance(recording_fps, int) or recording_fps < 1 or recording_fps > 30:
            raise ValueError("recording_fps must be between 1 and 30 FPS")
        if not isinstance(ai_processing_fps, int) or ai_processing_fps < 1 or ai_processing_fps > 30:
            raise ValueError("ai_processing_fps must be between 1 and 30 FPS")
        if not isinstance(amcrest_fps, int) or amcrest_fps < 1 or amcrest_fps > 30:
            raise ValueError("amcrest_fps must be between 1 and 30 FPS")
        if not isinstance(realsense_fps, int) or realsense_fps < 1 or realsense_fps > 30:
            raise ValueError("realsense_fps must be between 1 and 30 FPS")
        
        # Load existing settings
        settings = load_settings()
        
        # Prepare AI processing config with description
        ai_processing_config = {
            'default_fps': default_fps,
            'recording_fps': recording_fps,
            'ai_processing_fps': ai_processing_fps,
            'amcrest_fps': amcrest_fps,
            'realsense_fps': realsense_fps,
            'include_mesh_landmarks': config.get('include_mesh_landmarks', True),
            'description': DEFAULT_CONFIG['description']
        }
        
        # Update the ai_processing section in settings
        settings['ai_processing'] = ai_processing_config
        
        # Write entire settings file
        with open(CONFIG_FILE, 'w', encoding='utf-8') as f:
            json.dump(settings, f, indent=2, ensure_ascii=False)
        
        # Reload settings cache
        from config import reload_settings
        reload_settings()
        
        print(f"AI processing config saved to: {CONFIG_FILE}")
        return True
    except Exception as e:
        print(f"Error saving AI config: {e}")
        return False


def get_ai_processing_params() -> Dict[str, Any]:
    """
    Get AI processing parameters for use in process_video function.
    
    Returns:
        dict: Parameters ready to pass to process_video:
            - include_mesh_landmarks (bool)
    """
    config = load_ai_config()
    return {
        'include_mesh_landmarks': config['include_mesh_landmarks']
    }

def get_amcrest_fps() -> int:
    """
    Get the configured Amcrest camera recording FPS.
    
    Returns:
        int: Recording FPS for Amcrest camera (1-30)
    """
    config = load_ai_config()
    # load_ai_config() already handles fallback logic
    return config.get('amcrest_fps', DEFAULT_FPS)

def get_realsense_fps() -> int:
    """
    Get the configured RealSense camera recording FPS.
    
    Returns:
        int: Recording FPS for RealSense camera (1-30)
    """
    config = load_ai_config()
    # load_ai_config() already handles fallback logic
    fps = config.get('realsense_fps', DEFAULT_FPS)
    print(f"[Config] get_realsense_fps() returning: {fps}")
    return fps

def get_ai_processing_fps() -> int:
    """
    Get the configured AI processing FPS.
    
    Returns:
        int: FPS for AI model processing (1-30)
    """
    config = load_ai_config()
    return config.get('ai_processing_fps', DEFAULT_FPS)

