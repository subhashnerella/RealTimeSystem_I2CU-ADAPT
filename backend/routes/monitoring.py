"""
Monitoring API Routes
Provides comprehensive system status and monitoring endpoints
"""
from fastapi import APIRouter
from typing import Dict, Any, Optional
from utils.status_manager import generate_status, load_status, get_folder_removal_history
from utils.mongodb import get_folder_cleanup_summary_from_mongodb, get_folder_cleanup_records_from_mongodb

router = APIRouter()

# This will be set by the main app
camera_managers = {}


def set_camera_managers(managers: dict):
    """Set the camera managers for the routes"""
    global camera_managers
    camera_managers = managers


@router.get("/monitoring/status")
async def get_monitoring_status() -> Dict[str, Any]:
    """
    Get comprehensive system status including:
    - Settings from settings.json
    - Current patient information
    - All tasks and their status
    - Current recording status (cameras)
    - File transfer history (available via separate endpoint)
    - Folder cleanup history (available via /monitoring/folder-cleanup endpoint)
    - Timestamp of last update
    """
    try:
        # Generate fresh status with current camera managers
        status = generate_status(camera_managers)
        return status
    except Exception as e:
        print(f"[Monitoring] Error generating status: {e}")
        import traceback
        traceback.print_exc()
        # Return cached status if available
        try:
            return load_status()
        except:
            return {
                "error": str(e),
                "timestamp": None
            }


@router.get("/monitoring/status/cached")
async def get_cached_status() -> Dict[str, Any]:
    """
    Get cached system status from MongoDB.
    This is faster than generating fresh status but may be slightly outdated.
    """
    try:
        return load_status()
    except Exception as e:
        print(f"[Monitoring] Error loading cached status: {e}")
        return {
            "error": str(e),
            "timestamp": None
        }


@router.get("/monitoring/folder-cleanup")
async def get_folder_cleanup_history(limit: Optional[int] = None) -> Dict[str, Any]:
    """
    Get folder cleanup history and summary from MongoDB.
    
    Args:
        limit: Optional limit on number of records to return (newest first). If None, returns all records.
    
    Returns:
        Dictionary with 'history' (list of records) and 'summary' (statistics)
    """
    try:
        # Get history records
        if limit:
            records = get_folder_cleanup_records_from_mongodb(limit=limit)
        else:
            records = get_folder_removal_history()
        
        # Get summary statistics
        summary = get_folder_cleanup_summary_from_mongodb()
        
        return {
            "history": records,
            "summary": summary
        }
    except Exception as e:
        print(f"[Monitoring] Error loading folder cleanup history: {e}")
        import traceback
        traceback.print_exc()
        return {
            "error": str(e),
            "history": [],
            "summary": {
                'total_attempts': 0,
                'total_removed': 0,
                'total_failed': 0,
                'last_removal': None,
                'last_attempt': None,
                'retry_transfer_time': None
            }
        }
