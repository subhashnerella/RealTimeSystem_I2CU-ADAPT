"""
Thunderboard Sense 2 API routes
Handles connection, data reading, streaming, and CSV recording
"""
from fastapi import APIRouter, HTTPException
from typing import Dict, Optional
from pydantic import BaseModel
import traceback
import os

from utils.thunderboard_manager import ThunderboardManager
from config import get_thunderboard_mac_address, get_thunderboard_update_interval
from utils.status_manager import update_status

router = APIRouter()

# Global manager instance
thunderboard_manager: Optional[ThunderboardManager] = None


# Response models
class ThunderboardDataResponse(BaseModel):
    """Response model for sensor data"""
    success: bool
    data: Optional[Dict] = None
    message: str


class ThunderboardStatusResponse(BaseModel):
    """Response model for Thunderboard status"""
    connected: bool
    streaming: bool
    csv_recording: bool
    csv_file_path: Optional[str] = None
    latest_data: Optional[Dict] = None
    message: str


class ThunderboardConnectionResponse(BaseModel):
    """Response model for connection operations"""
    success: bool
    message: str
    connected: bool


def get_manager() -> ThunderboardManager:
    """Get or create the Thunderboard manager instance"""
    global thunderboard_manager
    
    if thunderboard_manager is None:
        mac_address = get_thunderboard_mac_address()
        update_interval = get_thunderboard_update_interval()
        thunderboard_manager = ThunderboardManager(mac_address, update_interval)
    
    return thunderboard_manager


@router.get("/status", response_model=ThunderboardStatusResponse)
async def get_thunderboard_status():
    """Get current status of the Thunderboard connection and streaming"""
    try:
        manager = get_manager()
        
        # Check if connection is still active (detects unplugged devices)
        if manager.is_connected:
            is_still_connected = manager.check_connection()
            if not is_still_connected:
                # Connection was lost - stop streaming if active
                if manager.is_streaming:
                    try:
                        await manager.stop_streaming()
                    except Exception as stream_err:
                        print(f"[Thunderboard] Error stopping stream after disconnection: {stream_err}")
        
        csv_file_path = None
        if manager.is_streaming and manager.csv_file_path:
            csv_file_path = manager.csv_file_path
        
        latest_data = None
        if manager.is_connected:
            latest_data = manager.get_latest_data()
        
        return ThunderboardStatusResponse(
            connected=manager.is_connected,
            streaming=manager.is_streaming,
            csv_recording=manager.csv_file is not None,
            csv_file_path=csv_file_path,
            latest_data=latest_data,
            message="Status retrieved successfully"
        )
    except Exception as e:
        print(f"[Thunderboard] Error getting status: {e}")
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Error getting status: {str(e)}")


@router.post("/connect", response_model=ThunderboardConnectionResponse)
async def connect_thunderboard():
    """Connect to the Thunderboard Sense 2 device"""
    try:
        manager = get_manager()
        
        if manager.is_connected:
            # Update status even if already connected
            try:
                update_status()
            except Exception as status_error:
                print(f"[Thunderboard] Warning: Could not update status: {status_error}")
            
            return ThunderboardConnectionResponse(
                success=True,
                message="Already connected to Thunderboard",
                connected=True
            )
        
        try:
            success = await manager.connect()
        except Exception as e:
            print("[Thunderboard] connect exception type=%s repr=%r", type(e), e)
            import traceback
            traceback.print_exc()
            raise

        
        # Update status after connection attempt (success or failure)
        try:
            update_status()
        except Exception as status_error:
            print(f"[Thunderboard] Warning: Could not update status after connect: {status_error}")
        
        if success:
            return ThunderboardConnectionResponse(
                success=True,
                message="Successfully connected to Thunderboard Sense 2",
                connected=True
            )
        else:
            return ThunderboardConnectionResponse(
                success=False,
                message="Failed to connect to Thunderboard. Make sure the device is powered on and in range.",
                connected=False
            )
    except Exception as e:
        print(f"[Thunderboard] Error connecting: {e}")
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Connection error: {str(e)}")


@router.post("/disconnect", response_model=ThunderboardConnectionResponse)
async def disconnect_thunderboard():
    """Disconnect from the Thunderboard Sense 2 device"""
    try:
        manager = get_manager()
        
        if not manager.is_connected:
            return ThunderboardConnectionResponse(
                success=True,
                message="Already disconnected",
                connected=False
            )
        
        await manager.disconnect()
        
        # Update status
        try:
            update_status()
        except Exception as status_error:
            print(f"[Thunderboard] Warning: Could not update status after disconnect: {status_error}")
        
        return ThunderboardConnectionResponse(
            success=True,
            message="Disconnected from Thunderboard",
            connected=False
        )
    except Exception as e:
        print(f"[Thunderboard] Error disconnecting: {e}")
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Disconnect error: {str(e)}")


@router.get("/read", response_model=ThunderboardDataResponse)
async def read_thunderboard_data():
    """Read sensor data once from the Thunderboard"""
    try:
        manager = get_manager()
        
        if not manager.is_connected:
            return ThunderboardDataResponse(
                success=False,
                data=None,
                message="Not connected to Thunderboard. Call /connect first."
            )
        
        data = await manager.read_once()
        
        if data:
            # Update latest data
            with manager._lock:
                manager.latest_data = data
            
            return ThunderboardDataResponse(
                success=True,
                data=data,
                message="Data read successfully"
            )
        else:
            return ThunderboardDataResponse(
                success=False,
                data=None,
                message="Failed to read data from Thunderboard"
            )
    except Exception as e:
        print(f"[Thunderboard] Error reading data: {e}")
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Read error: {str(e)}")


@router.post("/start-streaming", response_model=ThunderboardStatusResponse)
async def start_streaming(save_to_csv: bool = True):
    """
    Start streaming sensor data from the Thunderboard
    
    Args:
        save_to_csv: If True, save data to CSV file (default: True)
    """
    try:
        manager = get_manager()
        
        if not manager.is_connected:
            raise HTTPException(
                status_code=400,
                detail="Not connected to Thunderboard. Call /connect first."
            )
        
        if manager.is_streaming:
            return ThunderboardStatusResponse(
                connected=True,
                streaming=True,
                csv_recording=manager.csv_file is not None,
                csv_file_path=manager.csv_file_path,
                latest_data=manager.get_latest_data(),
                message="Already streaming"
            )
        
        success = await manager.start_streaming(save_to_csv=save_to_csv)
        
        # Update status
        try:
            update_status()
        except Exception as status_error:
            print(f"[Thunderboard] Warning: Could not update status after start streaming: {status_error}")
        
        if success:
            return ThunderboardStatusResponse(
                connected=True,
                streaming=True,
                csv_recording=manager.csv_file is not None,
                csv_file_path=manager.csv_file_path,
                latest_data=manager.get_latest_data(),
                message="Streaming started successfully"
            )
        else:
            raise HTTPException(
                status_code=500,
                detail="Failed to start streaming"
            )
    except HTTPException:
        raise
    except Exception as e:
        print(f"[Thunderboard Recording] Error starting streaming: {e}")
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Streaming error: {str(e)}")


@router.post("/stop-streaming", response_model=ThunderboardStatusResponse)
async def stop_streaming():
    """Stop streaming sensor data from the Thunderboard"""
    try:
        manager = get_manager()
        
        if not manager.is_streaming:
            return ThunderboardStatusResponse(
                connected=manager.is_connected,
                streaming=False,
                csv_recording=False,
                csv_file_path=None,
                latest_data=manager.get_latest_data(),
                message="Not currently streaming"
            )
        
        await manager.stop_streaming()
        
        # Update status
        try:
            update_status()
        except Exception as status_error:
            print(f"[Thunderboard] Warning: Could not update status after stop streaming: {status_error}")
        
        return ThunderboardStatusResponse(
            connected=manager.is_connected,
            streaming=False,
            csv_recording=False,
            csv_file_path=None,
            latest_data=manager.get_latest_data(),
            message="Streaming stopped successfully"
        )
    except Exception as e:
        print(f"[Thunderboard Recording] Error stopping streaming: {e}")
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Stop streaming error: {str(e)}")


@router.get("/latest", response_model=ThunderboardDataResponse)
async def get_latest_data():
    """Get the most recently received sensor data"""
    try:
        manager = get_manager()
        
        if not manager.is_connected:
            return ThunderboardDataResponse(
                success=False,
                data=None,
                message="Not connected to Thunderboard"
            )
        
        latest = manager.get_latest_data()
        
        if latest:
            return ThunderboardDataResponse(
                success=True,
                data=latest,
                message="Latest data retrieved successfully"
            )
        else:
            return ThunderboardDataResponse(
                success=False,
                data=None,
                message="No data available yet. Start streaming to receive data."
            )
    except Exception as e:
        print(f"[Thunderboard] Error getting latest data: {e}")
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Error: {str(e)}")

