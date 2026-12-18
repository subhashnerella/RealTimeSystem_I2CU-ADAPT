"""
File Transfer API Routes
Handles automatic transmission of recordings to shared drives
"""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Optional
from utils.file_transfer import (
    transfer_date_folder_to_shared_drive,
    get_transfer_status,
    auto_transfer_after_recording
)
from config import get_date_folder

router = APIRouter()


class TransferRequest(BaseModel):
    """Transfer request model"""
    date_folder: Optional[str] = None  # If None, uses today's date


class TransferResponse(BaseModel):
    """Transfer response model"""
    success: bool
    message: str
    transferred_path: Optional[str] = None
    transferred_items: Optional[list] = None
    failed_items: Optional[list] = None


class TransferStatusResponse(BaseModel):
    """Transfer status response model"""
    configured: bool
    shared_drive_path: Optional[str]
    accessible: bool
    local_recordings_path: str
    connection_type: str
    transfer_mode: str


@router.post("/transfer", response_model=TransferResponse)
async def manual_transfer(request: TransferRequest):
    """
    Manually trigger transfer of recordings to shared drive.
    
    Args:
        request: TransferRequest with optional date_folder
        
    Returns:
        TransferResponse with transfer result
    """
    try:
        result = transfer_date_folder_to_shared_drive(request.date_folder)
        
        return TransferResponse(
            success=result['success'],
            message=result['message'],
            transferred_path=result.get('transferred_path'),
            transferred_items=result.get('transferred_items'),
            failed_items=result.get('failed_items')
        )
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Transfer error: {str(e)}"
        )


@router.get("/transfer/status", response_model=TransferStatusResponse)
async def get_transfer_configuration():
    """
    Get current file transfer configuration and status.
    Includes network connection type (Ethernet/WiFi) and transfer mode.
    
    Returns:
        TransferStatusResponse with configuration details
    """
    try:
        status = get_transfer_status()
        
        return TransferStatusResponse(
            configured=status['configured'],
            shared_drive_path=status['shared_drive_path'],
            accessible=status['accessible'],
            local_recordings_path=status['local_recordings_path'],
            connection_type=status['connection_type'],
            transfer_mode=status['transfer_mode']
        )
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to get transfer status: {str(e)}"
        )


@router.post("/transfer/today", response_model=TransferResponse)
async def transfer_today():
    """
    Transfer today's recordings to shared drive.
    
    Returns:
        TransferResponse with transfer result
    """
    try:
        result = auto_transfer_after_recording()
        
        return TransferResponse(
            success=result['success'],
            message=result['message'],
            transferred_path=result.get('transferred_path'),
            transferred_items=result.get('transferred_items'),
            failed_items=result.get('failed_items')
        )
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Transfer error: {str(e)}"
        )

