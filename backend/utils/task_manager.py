"""
Task Manager for handling background AI processing tasks using thread pools.
"""

import uuid
import os
import time
import json
import threading
import multiprocessing as mp
import traceback
from concurrent.futures import ThreadPoolExecutor
from collections import deque
from typing import Dict, Any, Optional
from datetime import datetime
from enum import Enum

from config import STORAGE_MODE_INFERENCE_ONLY, get_storage_mode


class TaskStatus(Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


def _gpu_worker_entry(result_queue, func, args, kwargs):
    """
    Entry point for a dedicated GPU worker process.
    Sends either {"ok": True, "result": ...} or {"ok": False, "error": ...}.
    """
    try:
        result = func(*args, **kwargs)
        result_queue.put({"ok": True, "result": result})
    except Exception:
        result_queue.put({"ok": False, "error": traceback.format_exc()})


class TaskManager:
    """
    Manages background tasks using a thread pool executor.
    Allows FastAPI to continue serving requests while CPU-intensive tasks run in background.
    
    Note: Defaults to max_workers=1 to serialize GPU task processing.
    Higher values may still trigger CUDA stream capture conflicts depending on models/drivers.
    """
    
    def __init__(self, max_workers: int = 1):
        """
        Initialize task manager with thread pool.
        
        Args:
            max_workers: Maximum number of concurrent workers (default: 1)
        """
        self.executor = ThreadPoolExecutor(max_workers=max_workers)
        self.tasks: Dict[str, Dict[str, Any]] = {}
        # Track files being processed to prevent duplicates
        self.processing_files: set = set()  # Set of file paths currently being processed
        # RLock (reentrant lock) for thread-safe MongoDB operations
        # RLock allows the same thread to acquire the lock multiple times
        self._file_lock = threading.RLock()
        self._queue_lock = threading.RLock()
        self._gpu_queue_cv = threading.Condition(self._queue_lock)
        self._shutdown_event = threading.Event()
        self._newest_gpu_queue = []  # LIFO: newest tasks are popped first
        self._older_gpu_queue = deque()  # FIFO for recycled/older tasks
        self._gpu_newest_streak = 0  # After 4 newest, schedule 1 older when available
        self._gpu_timeout_seconds = 10 * 60
        self._current_gpu_worker_pid = None
        self._current_gpu_task_id = None
        self._gpu_dispatcher = threading.Thread(
            target=self._gpu_dispatch_loop,
            daemon=True,
            name="GPU-Task-Dispatcher"
        )
        self._gpu_dispatcher.start()
    
    def _get_file_path_from_args(self, func, *args, **kwargs) -> Optional[str]:
        """
        Extract file path from function arguments for duplicate detection.
        For process_video, the first argument is the video file path.
        """
        if func.__name__ == 'process_video' and len(args) > 0:
            return os.path.abspath(args[0]) if isinstance(args[0], str) else None
        elif func.__name__ == 'process_depth_folder' and len(args) > 0:
            return os.path.abspath(args[0]) if isinstance(args[0], str) else None
        elif func.__name__ == 'process_accelerometer_file' and len(args) > 0:
            return os.path.abspath(args[0]) if isinstance(args[0], str) else None
        return None
    
    def create_task(self, func, *args, **kwargs) -> str:
        """
        Create a new background task.
        Prevents duplicate tasks for the same file (e.g., same video file).
        
        Args:
            func: Function to execute in background
            *args: Positional arguments for the function
            **kwargs: Keyword arguments for the function
            
        Returns:
            task_id: Unique identifier for the task, or None if duplicate detected
        """
        # Check for duplicate file processing
        file_path = self._get_file_path_from_args(func, *args, **kwargs)
        if file_path and file_path in self.processing_files:
            # Check if there's an existing task for this file
            for task_id, task in self.tasks.items():
                task_file_path = task.get('file_path')
                if task_file_path == file_path and task['status'] in [TaskStatus.PENDING.value, TaskStatus.PROCESSING.value]:
                    print(f"[TaskManager] Duplicate task detected for file: {file_path}")
                    print(f"[TaskManager] Existing task {task_id} is {task['status']}, skipping duplicate creation")
                    return task_id  # Return existing task ID instead of creating duplicate
        
        task_id = str(uuid.uuid4())
        
        # Store task metadata
        self.tasks[task_id] = {
            'id': task_id,
            'status': TaskStatus.PENDING.value,
            'created_at': datetime.now().isoformat(),
            'started_at': None,
            'completed_at': None,
            'result': None,
            'error': None,
            'progress': 0,
            'file_path': file_path,  # Store file path for duplicate detection
            'task_type': None,  # Set to RGB / Depth / Accelerometer when execution starts
            # Mode the data was recorded in (switching is refused while recording), so a task
            # still running after a switch finishes under that mode (issue #4)
            'storage_mode': get_storage_mode(),
            'func': func,
            'args': args,
            'kwargs': kwargs,
        }
        
        # Add to processing files set if file path exists
        if file_path:
            self.processing_files.add(file_path)
        
        task_type = self._determine_task_type(func.__name__)
        self.tasks[task_id]['task_type'] = task_type
        
        if self._is_gpu_priority_task(func.__name__, file_path):
            # GPU queue policy:
            # - New submissions go to newest queue (LIFO).
            # - Dispatcher schedules 4 newest, then 1 older when available.
            with self._gpu_queue_cv:
                self._newest_gpu_queue.append(task_id)
                self.tasks[task_id]['queue_bucket'] = 'newest'
                self._gpu_queue_cv.notify()
            print(f"[TaskManager] Enqueued GPU task {task_id} in newest queue ({func.__name__})")
        else:
            # Non-GPU tasks keep the default executor path.
            print(f"[TaskManager] Submitting non-GPU task {task_id} ({func.__name__}) to executor...")
            future = self.executor.submit(self._execute_task, task_id, file_path, func, *args, **kwargs)
            self.tasks[task_id]['future'] = future
        
        # Check if executor is blocked
        pending_count = sum(1 for t in self.tasks.values() if t.get('status') == TaskStatus.PENDING.value)
        processing_count = sum(1 for t in self.tasks.values() if t.get('status') == TaskStatus.PROCESSING.value)
        active_threads = threading.active_count()
        print(f"[TaskManager] Task submitted. Pending: {pending_count}, Processing: {processing_count}, Active threads: {active_threads}")
        
        # Save task to MongoDB immediately when submitted (PENDING state)
        self._save_task_to_mongodb(task_id, file_path, task_type)
        
        return task_id

    def _is_gpu_priority_task(self, func_name: str, file_path: Optional[str]) -> bool:
        """
        GPU queue policy applies to RGB/depth analysis tasks only.
        Explicitly excludes zip-depth style inputs.
        """
        if func_name == "process_video":
            return True
        if func_name == "process_depth_folder":
            if isinstance(file_path, str) and file_path.lower().endswith(".zip"):
                return False
            return True
        return False

    def _gpu_dispatch_loop(self):
        """Dispatch GPU tasks with newest-first + 4:1 fairness."""
        while not self._shutdown_event.is_set():
            with self._gpu_queue_cv:
                while (
                    not self._newest_gpu_queue
                    and not self._older_gpu_queue
                    and not self._shutdown_event.is_set()
                ):
                    self._gpu_queue_cv.wait(timeout=1.0)
                if self._shutdown_event.is_set():
                    break
                task_id = self._select_next_gpu_task_locked()

            if not task_id:
                continue

            task = self.tasks.get(task_id)
            if not task or task.get('status') != TaskStatus.PENDING.value:
                continue

            self._execute_gpu_task(task_id)

    def _select_next_gpu_task_locked(self) -> Optional[str]:
        """
        Choose next GPU task:
        - Prefer newest queue.
        - After 4 newest picks, run 1 older if available.
        """
        if self._gpu_newest_streak >= 4 and self._older_gpu_queue:
            self._gpu_newest_streak = 0
            return self._older_gpu_queue.popleft()

        if self._newest_gpu_queue:
            self._gpu_newest_streak += 1
            return self._newest_gpu_queue.pop()

        if self._older_gpu_queue:
            self._gpu_newest_streak = 0
            return self._older_gpu_queue.popleft()

        return None

    def _execute_gpu_task(self, task_id: str):
        """Run a GPU task in its own worker process with timeout watchdog."""
        task = self.tasks.get(task_id)
        if not task:
            return

        func = task.get('func')
        args = task.get('args', ())
        kwargs = task.get('kwargs', {})
        file_path = task.get('file_path')
        task_type = task.get('task_type') or self._determine_task_type(getattr(func, "__name__", ""))

        try:
            self.tasks[task_id]['status'] = TaskStatus.PROCESSING.value
            self.tasks[task_id]['started_at'] = datetime.now().isoformat()
            self.tasks[task_id]['queue_bucket'] = None
            self._save_task_to_mongodb(task_id, file_path, task_type)

            result_queue = mp.Queue()
            worker = mp.Process(
                target=_gpu_worker_entry,
                args=(result_queue, func, args, kwargs),
                daemon=True,
                name=f"GPUWorker-{task_id[:8]}"
            )
            worker.start()
            self._current_gpu_worker_pid = worker.pid
            self._current_gpu_task_id = task_id

            worker.join(timeout=self._gpu_timeout_seconds)

            if worker.is_alive():
                # Kill stuck worker and recycle task into older queue.
                print(
                    f"[TaskManager] GPU task {task_id} exceeded {self._gpu_timeout_seconds}s. "
                    f"Terminating worker PID {worker.pid} and re-queuing as older task."
                )
                worker.terminate()
                worker.join(timeout=5.0)
                if worker.is_alive():
                    worker.kill()
                    worker.join(timeout=5.0)

                self.tasks[task_id]['status'] = TaskStatus.PENDING.value
                self.tasks[task_id]['started_at'] = None
                self.tasks[task_id]['error'] = (
                    f"GPU worker timeout after {self._gpu_timeout_seconds} seconds; task re-queued to older queue."
                )
                self.tasks[task_id]['gpu_timeout_count'] = self.tasks[task_id].get('gpu_timeout_count', 0) + 1
                with self._gpu_queue_cv:
                    self._older_gpu_queue.append(task_id)
                    self.tasks[task_id]['queue_bucket'] = 'older'
                    self._gpu_queue_cv.notify()
                self._save_task_to_mongodb(task_id, file_path, task_type)
                return

            message = None
            try:
                if not result_queue.empty():
                    message = result_queue.get_nowait()
            except Exception:
                message = None

            if worker.exitcode != 0 and not message:
                raise RuntimeError(f"GPU worker process exited with code {worker.exitcode}")
            if not message:
                raise RuntimeError("GPU worker finished without returning a result payload")
            if not message.get("ok"):
                raise RuntimeError(message.get("error", "Unknown GPU worker failure"))

            result = message.get("result")
            self._mark_task_completed(task_id, task_type, file_path, result)

        except Exception as e:
            self._mark_task_failed(task_id, task_type, file_path, e)
        finally:
            self._current_gpu_worker_pid = None
            self._current_gpu_task_id = None

    def _mark_task_completed(self, task_id: str, task_type: str, file_path: str, result: Any):
        """Shared completion flow for both thread and process execution paths."""
        self.tasks[task_id]['status'] = TaskStatus.COMPLETED.value
        self.tasks[task_id]['completed_at'] = datetime.now().isoformat()
        self.tasks[task_id]['result'] = result
        self.tasks[task_id]['progress'] = 100

        if task_type == "RGB" and isinstance(result, dict) and 'frames_analyzed' in result:
            self.tasks[task_id]['frames_analyzed'] = result['frames_analyzed']

        processing_time = self._calculate_processing_time(self.tasks[task_id])
        if processing_time is not None:
            print(f"\n[{task_type} Processing] Task completed!")
            print(f"  Task ID: {task_id}")
            print(f"  Processing time: {processing_time:.2f} seconds ({processing_time/60:.2f} minutes)")
        else:
            print(f"\n[{task_type} Processing] Task completed!")
            print(f"  Task ID: {task_id}")

        self._save_task_to_mongodb(task_id, file_path, task_type)

        task_file_path = self.tasks[task_id].get('file_path')
        if task_file_path and task_file_path in self.processing_files:
            self.processing_files.remove(task_file_path)

        try:
            from utils.status_manager import update_status
            update_status()
        except Exception as status_error:
            print(f"[TaskManager] Warning: Could not update status after task completion: {status_error}")

        try:
            removed = self.cleanup_old_tasks(max_age_hours=24)
            if removed > 0:
                print(f"[TaskManager] Cleaned up {removed} old task record(s)")
        except Exception as cleanup_error:
            print(f"[TaskManager] Warning: Cleanup of old tasks failed: {cleanup_error}")

        # Inference-only recordings are deleted and their inference kept only in MongoDB (issue #4)
        if self._finalize_if_inference_only(task_id, file_path, result):
            return

        if task_type == "RGB":
            transfer_items = ["RGB", "ProcessedOutputs"]
        elif task_type == "Depth":
            transfer_items = ["Depth", "ProcessedOutputs"]
        elif task_type == "Accelerometer":
            transfer_items = ["AccelerometerData"]
        else:
            transfer_items = ["RGB", "Depth", "ProcessedOutputs", "AccelerometerData", "EnvironmentData"]

        transfer_thread = threading.Thread(
            target=self._check_and_trigger_auto_transfer,
            args=(task_id, transfer_items),
            daemon=True,
            name=f"AutoTransfer-{task_id[:8]}"
        )
        transfer_thread.start()
        print(f"[TaskManager] Auto-transfer started in background thread for task {task_id}")

    def _mark_task_failed(self, task_id: str, task_type: str, file_path: str, error: Exception):
        """Shared failure flow for both thread and process execution paths."""
        self.tasks[task_id]['status'] = TaskStatus.FAILED.value
        self.tasks[task_id]['completed_at'] = datetime.now().isoformat()
        self.tasks[task_id]['error'] = str(error)

        processing_time = self._calculate_processing_time(self.tasks[task_id])
        if processing_time is not None:
            print(f"\n[{task_type} Processing] Task failed!")
            print(f"  Task ID: {task_id}")
            print(f"  Processing time before failure: {processing_time:.2f} seconds")
            print(f"  Error: {str(error)}")
        else:
            print(f"\n[{task_type} Processing] Task failed!")
            print(f"  Task ID: {task_id}")
            print(f"  Error: {str(error)}")

        self._save_task_to_mongodb(task_id, file_path, task_type)

        task_file_path = self.tasks[task_id].get('file_path')
        if task_file_path and task_file_path in self.processing_files:
            self.processing_files.remove(task_file_path)

        try:
            from utils.status_manager import update_status
            update_status()
        except Exception as status_error:
            print(f"[TaskManager] Warning: Could not update status after task failure: {status_error}")

        try:
            removed = self.cleanup_old_tasks(max_age_hours=24)
            if removed > 0:
                print(f"[TaskManager] Cleaned up {removed} old task record(s)")
        except Exception as cleanup_error:
            print(f"[TaskManager] Warning: Cleanup of old tasks failed: {cleanup_error}")

        # A failed inference-only segment is deleted too: in that mode nothing is kept for later
        self._finalize_if_inference_only(task_id, file_path, None)

    def _finalize_if_inference_only(self, task_id: str, file_path: str, result: Any) -> bool:
        """
        For a task created in inference-only mode: once its inference is confirmed in MongoDB,
        delete the inference file and the recording (or just the recording if the AI produced
        nothing). Runs in the background so the next GPU task is not held up. Returns False
        (nothing done) for tasks created in local_transfer mode.
        """
        task = self.tasks.get(task_id) or {}
        if task.get('storage_mode') != STORAGE_MODE_INFERENCE_ONLY or not file_path:
            return False

        from utils.storage_mode import finalize_task
        threading.Thread(
            target=finalize_task,
            args=(file_path, result),
            daemon=True,
            name=f"InferenceOnly-{task_id[:8]}",
        ).start()
        print(f"[TaskManager] Inference-only task {task_id}: recording is deleted once its inference is in MongoDB")
        return True

    def _execute_task(self, task_id: str, file_path: str, func, *args, **kwargs):
        """
        Execute task and update its status.
        
        Args:
            task_id: Unique task identifier
            file_path: Path to the file/folder being processed
            func: Function to execute
            *args: Positional arguments
            **kwargs: Keyword arguments
        """
        try:
            # Determine task type
            task_type = self._determine_task_type(func.__name__)
            
            thread_name = threading.current_thread().name
            print(f"[TaskManager] [{thread_name}] Starting execution of task {task_id} ({task_type})...")
            
            # Update status to processing IMMEDIATELY (before any work)
            self.tasks[task_id]['status'] = TaskStatus.PROCESSING.value
            self.tasks[task_id]['started_at'] = datetime.now().isoformat()
            self.tasks[task_id]['task_type'] = task_type
            print(f"[TaskManager] [{thread_name}] Task {task_id} status updated to PROCESSING")
            
            # Save task to MongoDB when it starts processing
            self._save_task_to_mongodb(task_id, file_path, task_type)
            
            # Execute the function
            result = func(*args, **kwargs)
            self._mark_task_completed(task_id, task_type, file_path, result)
            
        except Exception as e:
            # Handle errors
            task_type = self._determine_task_type(func.__name__)
            self._mark_task_failed(task_id, task_type, file_path, e)
    
    def _check_file_stability(self, file_path: str, stability_delay: float = 2.0, check_interval: float = 0.5) -> bool:
        """
        Check if a file is stable (not being modified) before transfer.
        
        Args:
            file_path: Path to file to check
            stability_delay: Time in seconds to wait for file stability
            check_interval: Interval between checks in seconds
            
        Returns:
            True if file is stable, False otherwise
        """
        if not os.path.exists(file_path):
            return False
        
        try:
            initial_size = os.path.getsize(file_path)
            initial_mtime = os.path.getmtime(file_path)
            
            # Wait for stability_delay seconds, checking periodically
            checks = int(stability_delay / check_interval)
            for _ in range(checks):
                time.sleep(check_interval)
                if not os.path.exists(file_path):
                    return False
                
                current_size = os.path.getsize(file_path)
                current_mtime = os.path.getmtime(file_path)
                
                # If file size or modification time changed, it's still being written
                if current_size != initial_size or current_mtime != initial_mtime:
                    # Reset and wait again
                    initial_size = current_size
                    initial_mtime = current_mtime
                    continue
            
            # File is stable
            return True
        except Exception as e:
            print(f"[TaskManager] Error checking file stability for {file_path}: {e}")
            # If we can't check, assume it's stable after the delay
            return True
    
    def _get_output_files_from_tasks(self) -> list:
        """
        Get list of output files from completed tasks.
        
        Returns:
            List of output file paths from completed tasks
        """
        output_files = []
        for task in self.tasks.values():
            if task['status'] == TaskStatus.COMPLETED.value and task.get('result'):
                result = task['result']
                # Check for output_data_file in result (both RGB and depth pipelines return this)
                if isinstance(result, dict) and 'output_data_file' in result:
                    output_file = result['output_data_file']
                    if output_file and os.path.exists(output_file):
                        output_files.append(output_file)
        return output_files
    
    def _check_and_trigger_auto_transfer(self, completed_task_id: str = None, transfer_items:list[str]=None):
        """
        Trigger auto-transfer after an AI processing task completes.
        Transfers files incrementally - only new/modified files will be copied.
        This is called after each task completes, allowing continuous transfer during recording.
        
        Args:
            completed_task_id: ID of the task that just completed (optional, for logging)
        """
        try:
            # Get output file from the completed task (if task_id provided)
            output_file = None
            if completed_task_id and completed_task_id in self.tasks:
                task = self.tasks[completed_task_id]
                if task['status'] == TaskStatus.COMPLETED.value and task.get('result'):
                    result = task.get('result')
                    if isinstance(result, dict) and 'output_data_file' in result:
                        output_file = result['output_data_file']
            
            # Wait for file stability before triggering transfer
            if output_file and os.path.exists(output_file):
                print(f"[TaskManager] Task {completed_task_id} completed. Checking file stability for: {output_file}")
                if not self._check_file_stability(output_file, stability_delay=3.0):
                    print(f"[TaskManager] Warning: File {output_file} may not be stable, proceeding anyway")
                else:
                    print(f"[TaskManager] Output file is stable: {output_file}")
            else:
                # No specific output file found, wait a bit to ensure file operations complete
                print(f"[TaskManager] Task {completed_task_id} completed. Waiting 2 seconds before transfer...")
                time.sleep(2.0)
            
            # Store-and-transfer mode encrypts everything kept on the cart; only .gpg files are
            # transferred (issue #5)
            finished_task = self.tasks.get(completed_task_id) or {}
            try:
                from utils.encryption import encrypt_task_outputs
                encrypt_task_outputs(finished_task.get('task_type'), finished_task.get('file_path'),
                                     finished_task.get('result'))
            except Exception as encryption_error:
                print(f"[TaskManager] Encrypting outputs of task {completed_task_id} failed "
                      f"(the encryption sweep will retry): {encryption_error}")

            # Incremental transfer for RGB/Depth/ProcessedOutputs/etc., but skip AccelerometerData here:
            # that folder can be multi-GB; re-copying it after every task kept MongoDB stuck in "transferring".
            print(f"[TaskManager] Triggering incremental auto-transfer after task {completed_task_id} completion...")
            from utils.file_transfer import (
                auto_transfer_after_recording,
                transfer_accelerometer_data_folder,
                _extract_date_folder_from_path,
            )
            auto_transfer_after_recording(
                output_file=output_file,
                transfer_items=transfer_items,
            )
            task = self.tasks.get(completed_task_id) or {}
            if task.get('task_type') == 'Accelerometer':
                date_for_accel = _extract_date_folder_from_path(output_file)
                if not date_for_accel:
                    date_for_accel = _extract_date_folder_from_path(task.get('file_path'))
                if date_for_accel:
                    print(
                        f"[TaskManager] Syncing AccelerometerData for {date_for_accel} "
                        f"after accelerometer task {completed_task_id}..."
                    )
                    transfer_accelerometer_data_folder(date_for_accel)
                else:
                    print(
                        f"[TaskManager] Could not resolve date folder for accelerometer sync "
                        f"(task {completed_task_id})"
                    )
        except Exception as e:
            print(f"[TaskManager] Auto-transfer check failed: {e}")
            import traceback
            traceback.print_exc()
    
    def _determine_task_type(self, func_name: str) -> str:
        """
        Determine task type from function name
        
        Args:
            func_name: Name of the function being executed
        
        Returns:
            Task type string: "RGB", "Depth", "Accelerometer", or "Unknown"
        """
        if func_name == 'process_video':
            return "RGB"
        elif func_name == 'process_depth_folder':
            return "Depth"
        elif func_name == 'process_accelerometer_file':
            return "Accelerometer"
        else:
            return "Unknown"
    
    def _save_task_to_mongodb(self, task_id: str, file_path: str, task_type: str):
        """
        Save individual task to MongoDB.
        Uses thread lock to prevent race conditions during concurrent writes.
        
        Args:
            task_id: Unique task identifier
            file_path: Path to the file/folder being processed
            task_type: Type of task (RGB, Depth, Accelerometer, or Unknown)
        """
        with self._file_lock:
            try:
                task_status = self.get_task_status(task_id)
                if task_status is None:
                    print(f"[TaskManager] Warning: Could not get task status for {task_id}")
                    return
                
                task_status['task_type'] = task_type
                
                from utils.mongodb import save_task_to_mongodb
                save_task_to_mongodb(task_id, file_path, task_status)
                
            except Exception as e:
                print(f"[TaskManager] Error saving task to MongoDB for {task_id}: {e}")
                import traceback
                traceback.print_exc()
    
    def _calculate_processing_time(self, task: Dict[str, Any]) -> Optional[float]:
        """
        Calculate processing time in seconds from started_at to completed_at.
        
        Args:
            task: Task dictionary with timestamp fields
            
        Returns:
            Processing time in seconds, or None if timestamps are not available
        """
        if task.get('started_at') and task.get('completed_at'):
            try:
                started = datetime.fromisoformat(task['started_at'])
                completed = datetime.fromisoformat(task['completed_at'])
                return (completed - started).total_seconds()
            except Exception:
                return None
        return None
    
    def get_task_status(self, task_id: str) -> Optional[Dict[str, Any]]:
        """
        Get status of a task.
        
        Args:
            task_id: Unique task identifier
            
        Returns:
            Task status dictionary or None if task not found
        """
        if task_id not in self.tasks:
            return None
        
        task = self.tasks[task_id].copy()
        # Remove internal objects from response (not serializable)
        task.pop('future', None)
        task.pop('func', None)
        task.pop('args', None)
        task.pop('kwargs', None)
        
        # Add processing time calculation
        task['processing_time_seconds'] = self._calculate_processing_time(task)
        
        # frames_analyzed is already included if it was set during task completion
        # (it's extracted from result for RGB tasks)
        
        return task
    
    def get_task_result(self, task_id: str) -> Optional[Any]:
        """
        Get result of a completed task.
        
        Args:
            task_id: Unique task identifier
            
        Returns:
            Task result or None if not completed or not found
        """
        if task_id not in self.tasks:
            return None
        
        task = self.tasks[task_id]
        if task['status'] == TaskStatus.COMPLETED.value:
            return task['result']
        
        return None
    
    def cancel_task(self, task_id: str) -> bool:
        """
        Attempt to cancel a pending task.
        
        Args:
            task_id: Unique task identifier
            
        Returns:
            True if task was cancelled, False otherwise
        """
        if task_id not in self.tasks:
            return False
        
        task = self.tasks[task_id]
        if task['status'] != TaskStatus.PENDING.value:
            return False

        removed_from_queue = False
        with self._gpu_queue_cv:
            if task_id in self._newest_gpu_queue:
                self._newest_gpu_queue.remove(task_id)
                removed_from_queue = True
            else:
                try:
                    self._older_gpu_queue.remove(task_id)
                    removed_from_queue = True
                except ValueError:
                    removed_from_queue = False

        if removed_from_queue:
            task['status'] = 'cancelled'
            task['completed_at'] = datetime.now().isoformat()
            # A cancelled inference-only segment is deleted, like a failed one
            self._finalize_if_inference_only(task_id, task.get('file_path'), None)
            return True

        if 'future' in task and task['status'] == TaskStatus.PENDING.value:
            cancelled = task['future'].cancel()
            if cancelled:
                task['status'] = 'cancelled'
                task['completed_at'] = datetime.now().isoformat()
                self._finalize_if_inference_only(task_id, task.get('file_path'), None)
            return cancelled
        
        return False
    
    def cleanup_old_tasks(self, max_age_hours: int = 24):
        """
        Clean up old completed/failed tasks.
        
        Args:
            max_age_hours: Maximum age of tasks to keep (in hours)
        """
        current_time = datetime.now()
        tasks_to_remove = []
        
        for task_id, task in self.tasks.items():
            if task['status'] in [TaskStatus.COMPLETED.value, TaskStatus.FAILED.value, 'cancelled']:
                created_at = datetime.fromisoformat(task['created_at'])
                age_hours = (current_time - created_at).total_seconds() / 3600
                
                if age_hours > max_age_hours:
                    tasks_to_remove.append(task_id)
        
        for task_id in tasks_to_remove:
            del self.tasks[task_id]
        
        return len(tasks_to_remove)
    
    def get_all_tasks(self) -> Dict[str, Dict[str, Any]]:
        """
        Get all tasks (without future objects).
        
        Returns:
            Dictionary of all tasks
        """
        tasks = {}
        for task_id, task in self.tasks.items():
            task_copy = task.copy()
            task_copy.pop('future', None)
            task_copy.pop('func', None)
            task_copy.pop('args', None)
            task_copy.pop('kwargs', None)
            
            # Add processing time calculation
            task_copy['processing_time_seconds'] = self._calculate_processing_time(task)
            
            # Add diagnostic info for pending tasks
            if task.get('status') == TaskStatus.PENDING.value:
                if 'future' in task:
                    future = task['future']
                    if future.done():
                        try:
                            future.result()
                        except Exception as e:
                            task_copy['pending_error'] = f"Future completed with error: {str(e)}"
                created_at = datetime.fromisoformat(task['created_at'])
                pending_time = (datetime.now() - created_at).total_seconds()
                task_copy['pending_time_seconds'] = pending_time
                if pending_time > 60:
                    task_copy['pending_warning'] = f"Task has been pending for {pending_time:.1f} seconds - may be blocked by another task"
            
            tasks[task_id] = task_copy
        
        return tasks
    
    def get_task_queue_status(self) -> Dict[str, Any]:
        """
        Get diagnostic information about the task queue.
        Helps identify if tasks are stuck or blocked.
        
        Returns:
            Dictionary with queue status information
        """
        pending_tasks = [t for t in self.tasks.values() if t.get('status') == TaskStatus.PENDING.value]
        processing_tasks = [t for t in self.tasks.values() if t.get('status') == TaskStatus.PROCESSING.value]
        
        # Check for stuck processing tasks (running for more than 1 hour)
        stuck_tasks = []
        for task in processing_tasks:
            if task.get('started_at'):
                started_at = datetime.fromisoformat(task['started_at'])
                running_time = (datetime.now() - started_at).total_seconds()
                if running_time > 3600:  # More than 1 hour
                    stuck_tasks.append({
                        'task_id': task.get('id'),
                        'running_time_seconds': running_time,
                        'file_path': task.get('file_path')
                    })
        
        # Check pending tasks age
        old_pending = []
        for task in pending_tasks:
            created_at = datetime.fromisoformat(task['created_at'])
            pending_time = (datetime.now() - created_at).total_seconds()
            if pending_time > 300:  # More than 5 minutes
                old_pending.append({
                    'task_id': task.get('id'),
                    'pending_time_seconds': pending_time,
                    'file_path': task.get('file_path')
                })
        
        return {
            'total_tasks': len(self.tasks),
            'pending_count': len(pending_tasks),
            'processing_count': len(processing_tasks),
            'stuck_processing_tasks': stuck_tasks,
            'old_pending_tasks': old_pending,
            'executor_max_workers': self.executor._max_workers,
            'gpu_newest_queue_count': len(self._newest_gpu_queue),
            'gpu_older_queue_count': len(self._older_gpu_queue),
            'gpu_newest_streak': self._gpu_newest_streak,
            'gpu_timeout_seconds': self._gpu_timeout_seconds,
            'current_gpu_worker_pid': self._current_gpu_worker_pid,
            'current_gpu_task_id': self._current_gpu_task_id,
            'warning': 'Tasks may be blocked by a long-running task' if (stuck_tasks or (processing_tasks and pending_tasks)) else None
        }
    
    def shutdown(self, wait: bool = True):
        """
        Shutdown the thread pool executor.
        
        Args:
            wait: Whether to wait for pending tasks to complete
        """
        self._shutdown_event.set()
        with self._gpu_queue_cv:
            self._gpu_queue_cv.notify_all()
        if self._gpu_dispatcher.is_alive():
            self._gpu_dispatcher.join(timeout=5.0 if wait else 0.1)
        self.executor.shutdown(wait=wait)


# Global task manager instance
task_manager = None


def get_task_manager() -> TaskManager:
    """
    Get or create the global task manager instance.
    
    Returns:
        TaskManager instance with max_workers=1 for serialized GPU AI tasks.
    """
    global task_manager
    if task_manager is None:
        task_manager = TaskManager(max_workers=1)
    return task_manager

