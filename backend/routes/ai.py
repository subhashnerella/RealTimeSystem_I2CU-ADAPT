from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Optional
from ai.face_pipeline import process_video
from ai.accelerometer_pipeline import process_accelerometer_file
from utils.task_manager import get_task_manager

router = APIRouter()


class ProcessVideoRequest(BaseModel):
    video_file_path: str
    output_dir: Optional[str] = None
    save_video: bool = False
    include_mesh_landmarks: bool = True


class ProcessAccelRequest(BaseModel):
    csv_file_path: str
    output_dir: Optional[str] = None


class TaskResponse(BaseModel):
    task_id: str
    status: str
    message: str


@router.post("/process", response_model=TaskResponse)
async def process_video_file(request: ProcessVideoRequest):
    """
    Process a video file with face detection, mesh landmarks, and AU analysis.
    This endpoint submits the task to a background thread pool and returns immediately.
    Processes all frames in the video.
    
    Args:
        request: ProcessVideoRequest with:
            - video_file_path: Path to the input video file
            - output_dir: Optional directory for output files (defaults to same as input)
            - save_video: Whether to save the processed video with annotations (default: False)
            - include_mesh_landmarks: Whether to include mesh landmarks in JSON output (default: True)
    
    Returns:
        TaskResponse with:
            - task_id: Unique identifier for the task
            - status: Current status of the task
            - message: Informational message
    """
    try:
        # Get task manager instance
        task_manager = get_task_manager()
        
        # Submit task to background thread pool
        task_id = task_manager.create_task(
            process_video,
            request.video_file_path,
            request.output_dir,
            request.save_video,
            True,  # delete_source (default behavior)
            request.include_mesh_landmarks
        )
        
        return TaskResponse(
            task_id=task_id,
            status="pending",
            message=f"Video processing task submitted successfully. Use task_id to check status."
        )
    except Exception as e:
        print(f"Error submitting video processing task: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Error submitting task: {str(e)}")


@router.get("/task/{task_id}")
async def get_task_status(task_id: str):
    """
    Get the status of a video processing task.
    
    Args:
        task_id: Unique identifier for the task
        
    Returns:
        dict with task status information including:
            - id: Task ID
            - status: pending, processing, completed, or failed
            - created_at: When the task was created
            - started_at: When processing started
            - completed_at: When processing completed
            - processing_time_seconds: Time taken to process (in seconds), null if not completed
            - result: Processing results (if completed)
            - error: Error message (if failed)
    """
    task_manager = get_task_manager()
    task_status = task_manager.get_task_status(task_id)
    
    if task_status is None:
        raise HTTPException(status_code=404, detail=f"Task {task_id} not found")
    
    return task_status


@router.get("/task/{task_id}/result")
async def get_task_result(task_id: str):
    """
    Get the result of a completed video processing task.
    
    Args:
        task_id: Unique identifier for the task
        
    Returns:
        dict with:
            - output_data_file: Path to JSON file with mesh landmarks and AU labels
            - output_video: Path to processed video (if save_video=True)
            - frame_count: Total frames processed
            - faces_detected: Number of frames with detected faces
    """
    task_manager = get_task_manager()
    task_status = task_manager.get_task_status(task_id)
    
    if task_status is None:
        raise HTTPException(status_code=404, detail=f"Task {task_id} not found")
    
    if task_status['status'] == 'pending' or task_status['status'] == 'processing':
        raise HTTPException(
            status_code=400, 
            detail=f"Task is still {task_status['status']}. Please wait for completion."
        )
    
    if task_status['status'] == 'failed':
        raise HTTPException(
            status_code=500,
            detail=f"Task failed: {task_status.get('error', 'Unknown error')}"
        )
    
    result = task_manager.get_task_result(task_id)
    return result


@router.get("/tasks")
async def get_all_tasks():
    """
    Get all tasks and their statuses.
    
    Returns:
        dict: Dictionary of all tasks with their statuses, including:
            - id: Task ID
            - status: pending, processing, completed, or failed
            - created_at: When the task was created
            - started_at: When processing started
            - completed_at: When processing completed
            - processing_time_seconds: Time taken to process (in seconds), null if not completed
            - result: Processing results (if completed)
            - error: Error message (if failed)
            - progress: Task progress percentage (0-100)
            - queue_status: Diagnostic information about task queue
    """
    task_manager = get_task_manager()
    tasks = task_manager.get_all_tasks()
    queue_status = task_manager.get_task_queue_status()
    
    return {
        'tasks': tasks,
        'queue_status': queue_status
    }


@router.delete("/task/{task_id}")
async def cancel_task(task_id: str):
    """
    Attempt to cancel a pending task.
    
    Args:
        task_id: Unique identifier for the task
        
    Returns:
        dict with cancellation status
    """
    task_manager = get_task_manager()
    cancelled = task_manager.cancel_task(task_id)
    
    if cancelled:
        return {"message": f"Task {task_id} cancelled successfully"}
    else:
        return {"message": f"Task {task_id} could not be cancelled (may already be running or completed)"}


@router.post("/process-accel", response_model=TaskResponse)
async def process_accelerometer(request: ProcessAccelRequest):
    """
    Process accelerometer CSV file for sleep/wake prediction.
    
    Args:
        request: ProcessAccelRequest with:
            - csv_file_path: Path to CSV file
            - output_dir: Optional output directory
    
    Returns:
        TaskResponse with task_id, status, and message
    """
    try:
        task_manager = get_task_manager()
        
        task_id = task_manager.create_task(
            process_accelerometer_file,
            request.csv_file_path,
            request.output_dir
        )
        
        return TaskResponse(
            task_id=task_id,
            status="pending",
            message=f"Accelerometer processing task submitted successfully"
        )
    except Exception as e:
        print(f"Error submitting accelerometer task: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Error: {str(e)}")