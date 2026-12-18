"""
File watcher service for automatically converting GT3X files to CSV
Monitors the AccelerometerData folder and converts new .gt3x files automatically
"""
import os
import re
import time
import threading
import logging
from pathlib import Path
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler, FileSystemEvent

from config import BASE_RECORDINGS_DIR, SHARED_DRIVE_PATH
from utils.accelerometer import convert_gt3x_to_csv
from utils.file_transfer import copy_file_if_different, is_shared_drive_accessible, get_connection_type

logger = logging.getLogger(__name__)


class GT3XFileHandler(FileSystemEventHandler):
    """Handler for GT3X file events"""
    
    def __init__(self):
        super().__init__()
        self.processing_files = set()  # Track files being processed to avoid duplicates
        self.processing_lock = threading.Lock()
    
    def _handle_gt3x_file(self, file_path: Path):
        """Common handler for GT3X file events"""
        # Only process .gt3x files
        if file_path.suffix.lower() != '.gt3x':
            return
        
        # Only process files in AccelerometerData folders
        # Check if the file is in an AccelerometerData subfolder
        path_parts = file_path.parts
        if 'AccelerometerData' not in path_parts:
            return
        
        # Check if file is already being processed
        with self.processing_lock:
            if str(file_path) in self.processing_files:
                print(f"[GT3X Watcher] File already being processed: {file_path}")
                return
            self.processing_files.add(str(file_path))
        
        # Process in a separate thread to avoid blocking
        thread = threading.Thread(
            target=self._process_gt3x_file,
            args=(file_path,),
            daemon=True
        )
        thread.start()
    
    def on_created(self, event: FileSystemEvent):
        """Called when a file or directory is created"""
        if event.is_directory:
            # Check if a new date folder or AccelerometerData folder was created
            created_path = Path(event.src_path)
            base_path = Path(BASE_RECORDINGS_DIR)
            
            print(f"[GT3X Watcher] Directory created event: {created_path}")
            
            # If it's a date folder (direct child of base), check for AccelerometerData
            if created_path.parent == base_path:
                accel_folder = created_path / "AccelerometerData"
                if accel_folder.exists() and accel_folder.is_dir():
                    # Watch the new AccelerometerData folder
                    if hasattr(self, 'watcher') and self.watcher:
                        print(f"[GT3X Watcher] New date folder detected, watching AccelerometerData: {accel_folder}")
                        self.watcher._watch_accelerometer_folder(str(accel_folder))
            # If it's an AccelerometerData folder (date_folder/AccelerometerData), start watching it
            elif created_path.name == "AccelerometerData" and created_path.parent.parent == base_path:
                if hasattr(self, 'watcher') and self.watcher:
                    print(f"[GT3X Watcher] New AccelerometerData folder detected: {created_path}")
                    self.watcher._watch_accelerometer_folder(str(created_path))
            return
        
        file_path = Path(event.src_path)
        # Only log and process if it's in an AccelerometerData folder
        if 'AccelerometerData' in file_path.parts:
            print(f"[GT3X Watcher] File created event: {file_path}")
        self._handle_gt3x_file(file_path)
    
    def on_moved(self, event: FileSystemEvent):
        """Called when a file is moved or renamed (common for downloads)"""
        if event.is_directory:
            return
        
        # event.dest_path is the final location after move
        file_path = Path(event.dest_path)
        # Only log and process if it's in an AccelerometerData folder
        if 'AccelerometerData' in file_path.parts:
            print(f"[GT3X Watcher] File moved event: {event.src_path} -> {file_path}")
        self._handle_gt3x_file(file_path)
    
    def on_modified(self, event: FileSystemEvent):
        """Called when a file is modified (sometimes triggered during file creation)"""
        if event.is_directory:
            return
        
        file_path = Path(event.src_path)
        # Only log and process if it's in an AccelerometerData folder
        if 'AccelerometerData' in file_path.parts and file_path.suffix.lower() == '.gt3x':
            # Only log, don't process on modified (to avoid duplicate processing)
            # Modified events can fire multiple times during file creation
            print(f"[GT3X Watcher] File modified event (ignoring, will process on created/moved): {file_path}")
    
    def _process_gt3x_file(self, file_path: Path):
        """Process a GT3X file (called in separate thread)"""
        mongo_task_id = None
        try:
            # Wait a bit for file to be fully written (in case it's still downloading)
            # Check file size stability
            print(f"[GT3X Watcher] Detected new GT3X file: {file_path}")
            
            # Wait for file to be stable (not being written to)
            stable_wait_time = 2  # seconds
            max_wait_time = 30  # maximum wait time in seconds
            wait_interval = 0.5  # check every 0.5 seconds
            
            previous_size = 0
            stable_count = 0
            required_stable_checks = int(stable_wait_time / wait_interval)  # 4 checks
            
            start_time = time.time()
            
            while time.time() - start_time < max_wait_time:
                if not file_path.exists():
                    logger.warning(f"File disappeared: {file_path}")
                    return
                
                try:
                    current_size = file_path.stat().st_size
                    if current_size == previous_size:
                        stable_count += 1
                        if stable_count >= required_stable_checks:
                            break  # File size is stable
                    else:
                        stable_count = 0
                        previous_size = current_size
                except (OSError, PermissionError) as e:
                    # File might be locked, wait and retry
                    logger.debug(f"File access error (may be locked): {e}")
                
                time.sleep(wait_interval)
            
            if time.time() - start_time >= max_wait_time:
                logger.warning(f"File {file_path} did not stabilize within {max_wait_time} seconds, attempting conversion anyway")
            
            # Generate output CSV path (same directory, same name with .csv extension)
            output_csv_path = file_path.with_suffix('.csv')
            
            # Check if CSV already exists (skip if already converted)
            if output_csv_path.exists():
                print(f"[GT3X Watcher] CSV file already exists: {output_csv_path}, skipping conversion")
                return
            
            # MongoDB operation task (same pattern as Zip Depth / Zip RGB in camera_api)
            try:
                from utils.mongodb import create_operation_task, update_operation_task
                mongo_task_id = create_operation_task(
                    'Accel to CSV',
                    str(file_path),
                    additional_data={'output_csv_path': str(output_csv_path)},
                )
            except Exception as mongo_err:
                logger.warning(f"[GT3X Watcher] Could not create MongoDB task for GT3X conversion: {mongo_err}")
            
            # Convert Accelerometer Raw Data GT3X to CSV
            print(f"[GT3X Watcher] Starting conversion: {file_path} -> {output_csv_path}")
            success = convert_gt3x_to_csv(str(file_path), str(output_csv_path))
            
            if mongo_task_id:
                try:
                    from utils.mongodb import update_operation_task
                    if success:
                        update_operation_task(
                            mongo_task_id,
                            str(file_path),
                            True,
                            result={'output_csv_path': str(output_csv_path)},
                        )
                    else:
                        update_operation_task(
                            mongo_task_id,
                            str(file_path),
                            False,
                            error='Accel to CSV conversion failed',
                        )
                except Exception as mongo_err:
                    logger.warning(f"[GT3X Watcher] Could not update MongoDB task for GT3X conversion: {mongo_err}")
            
            if success:
                print(f"[GT3X Watcher] OK Successfully converted {file_path.name} to CSV")
                
                # Note: CSV and AI outputs will be transferred together after AI processing completes
                # This ensures all related files are transferred as a complete set
                
                # Auto-trigger accelerometer processing if enabled
                self._trigger_accelerometer_processing(output_csv_path)
            else:
                print(f"[GT3X Watcher] FAIL Failed to convert {file_path.name} to CSV")
        
        except Exception as e:
            if mongo_task_id:
                try:
                    from utils.mongodb import update_operation_task
                    update_operation_task(mongo_task_id, str(file_path), False, error=str(e))
                except Exception:
                    pass
            logger.error(f"Error processing GT3X file {file_path}: {e}", exc_info=True)
        
        finally:
            # Remove from processing set
            with self.processing_lock:
                self.processing_files.discard(str(file_path))
    
    def _trigger_accelerometer_processing(self, csv_file_path: Path):
        """Trigger accelerometer processing after CSV conversion"""
        try:
            print(f"[GT3X Watcher] Auto-triggering accelerometer processing for: {csv_file_path}")
            
            # Import here to avoid circular dependencies
            from utils.task_manager import get_task_manager
            from ai.accelerometer_pipeline import process_accelerometer_file
            
            # Get task manager
            task_manager = get_task_manager()
            
            # Submit processing task with default settings
            task_id = task_manager.create_task(
                process_accelerometer_file,
                str(csv_file_path)
            )
            
            if task_id:
                print(f"[GT3X Watcher] Accelerometer processing task created: {task_id}")
            else:
                print(f"[GT3X Watcher] Task already exists for this file")
                
        except Exception as e:
            print(f"[GT3X Watcher] ERROR: {e}")
            import traceback
            traceback.print_exc()
    
    def _transfer_csv_to_shared_drive(self, csv_file_path: Path):
        """Transfer all files in AccelerometerData folder to shared drive (only on Ethernet)"""
        # Check connection type - only transfer on Ethernet
        connection_type = get_connection_type()
        connection_type_lower = connection_type.lower() if connection_type else ""
        
        if 'wifi' in connection_type_lower:
            print(f"[GT3X Watcher] WiFi detected - skipping accelerometer data transfer to save bandwidth")
            return
        
        if not SHARED_DRIVE_PATH:
            print(f"[GT3X Watcher] Shared drive not configured, skipping transfer")
            return
        
        if not is_shared_drive_accessible(SHARED_DRIVE_PATH):
            print(f"[GT3X Watcher] Shared drive not accessible: {SHARED_DRIVE_PATH}, skipping transfer")
            return
        
        try:
            # Get the AccelerometerData folder containing the CSV file
            accel_folder = csv_file_path.parent
            
            # Extract date folder from CSV file path
            # Path structure: BASE_RECORDINGS_DIR/MM-DD-YYYY/AccelerometerData/filename.csv
            csv_str = str(csv_file_path)
            base_str = str(BASE_RECORDINGS_DIR)
            
            # Remove base directory from path to get relative path
            if csv_str.startswith(base_str):
                relative_path = csv_str[len(base_str):].lstrip(os.sep)
                # Split and get the first part (date folder)
                path_parts = relative_path.split(os.sep)
                if len(path_parts) >= 1:
                    date_folder = path_parts[0]
                else:
                    # Fallback: try to find MM-DD-YYYY pattern in full path
                    date_pattern = re.compile(r'\d{2}-\d{2}-\d{4}')
                    match = date_pattern.search(csv_str)
                    if match:
                        date_folder = match.group()
                    else:
                        print(f"[GT3X Watcher] Could not extract date folder from path: {csv_file_path}")
                        return
            else:
                # Fallback: try to find MM-DD-YYYY pattern in full path
                date_pattern = re.compile(r'\d{2}-\d{2}-\d{4}')
                match = date_pattern.search(csv_str)
                if match:
                    date_folder = match.group()
                else:
                    print(f"[GT3X Watcher] Could not extract date folder from path: {csv_file_path}")
                    return
            
            # Build destination path on shared drive
            # Structure: SHARED_DRIVE_PATH/MM-DD-YYYY/AccelerometerData/
            shared_accel_folder = os.path.join(SHARED_DRIVE_PATH, date_folder, "AccelerometerData")
            os.makedirs(shared_accel_folder, exist_ok=True)
            
            # Transfer all files in the AccelerometerData folder
            print(f"[GT3X Watcher] Transferring all files from AccelerometerData folder to shared drive: {accel_folder}")
            files_transferred = 0
            files_skipped = 0
            files_failed = 0
            
            # Get all files in the AccelerometerData folder
            for file_path in accel_folder.iterdir():
                if file_path.is_file():
                    shared_file_path = os.path.join(shared_accel_folder, file_path.name)
                    
                    try:
                        was_copied = copy_file_if_different(str(file_path), shared_file_path)
                        if was_copied:
                            files_transferred += 1
                            print(f"[GT3X Watcher] OK Transferred: {file_path.name}")
                        else:
                            files_skipped += 1
                    except Exception as e:
                        files_failed += 1
                        print(f"[GT3X Watcher] FAIL Failed to transfer {file_path.name}: {e}")
            
            if files_failed == 0:
                print(f"[GT3X Watcher] OK Transfer complete: {files_transferred} file(s) transferred, {files_skipped} already up-to-date")
            else:
                print(f"[GT3X Watcher] Transfer completed with errors: {files_transferred} transferred, {files_skipped} up-to-date, {files_failed} failed")
        
        except Exception as e:
            print(f"[GT3X Watcher] Error transferring files to shared drive: {e}")
            import traceback
            traceback.print_exc()


class GT3XWatcher:
    """File watcher service for GT3X files"""
    
    def __init__(self):
        self.observer = None
        self.is_running = False
        self.watched_path = None
        self.watched_accel_folders = set()  # Track which AccelerometerData folders we're watching
    
    def start(self):
        """Start the file watcher"""
        if self.is_running:
            print("[GT3X Watcher] Warning: GT3X watcher is already running")
            return
        
        try:
            base_path = BASE_RECORDINGS_DIR
            
            if not os.path.exists(base_path):
                print(f"[GT3X Watcher] Warning: Base recordings folder does not exist: {base_path}")
                print(f"[GT3X Watcher] Creating folder: {base_path}")
                os.makedirs(base_path, exist_ok=True)
            
            # Create observer and event handler
            self.event_handler = GT3XFileHandler()
            self.event_handler.watcher = self  # Give handler reference to watcher for dynamic watching
            self.observer = Observer()
            
            # Watch base folder non-recursively for new date folders
            self.observer.schedule(self.event_handler, base_path, recursive=False)
            
            # Start observer in a separate thread FIRST (before watching existing folders)
            self.observer.start()
            self.is_running = True
            self.watched_path = base_path
            
            # Find all existing date folders and watch their AccelerometerData subfolders
            # This must be done AFTER starting the observer
            self._watch_existing_date_folders(base_path)
            
            print(f"[GT3X Watcher] Started, monitoring date folders and their AccelerometerData subfolders: {base_path}")
            print(f"[GT3X Watcher] Watching {len(self.watched_accel_folders)} AccelerometerData folder(s)")
            
            # Check for existing unconverted files in all date folders
            self._check_existing_files(base_path)
        
        except Exception as e:
            print(f"[GT3X Watcher] Error: Failed to start GT3X watcher: {e}")
            import traceback
            traceback.print_exc()
            self.is_running = False
    
    def _watch_existing_date_folders(self, base_path: str):
        """Find all date folders and watch their AccelerometerData subfolders"""
        try:
            base_folder = Path(base_path)
            if not base_folder.exists():
                return
            
            # Find all date folders (direct children of base_path)
            for item in base_folder.iterdir():
                if item.is_dir():
                    # Check if this date folder has an AccelerometerData subfolder
                    accel_folder = item / "AccelerometerData"
                    if accel_folder.exists() and accel_folder.is_dir():
                        self._watch_accelerometer_folder(str(accel_folder))
        except Exception as e:
            print(f"[GT3X Watcher] Error watching existing date folders: {e}")
            import traceback
            traceback.print_exc()
    
    def _watch_accelerometer_folder(self, accel_folder_path: str):
        """Watch a specific AccelerometerData folder"""
        # Normalize path to handle Windows path differences
        normalized_path = os.path.normpath(accel_folder_path)
        
        # Check both normalized and original path
        if normalized_path in self.watched_accel_folders or accel_folder_path in self.watched_accel_folders:
            print(f"[GT3X Watcher] Already watching AccelerometerData folder: {accel_folder_path}")
            return  # Already watching
        
        try:
            if not os.path.exists(normalized_path):
                print(f"[GT3X Watcher] Warning: AccelerometerData folder does not exist: {normalized_path}")
                return
            
            if self.observer:
                # Check if observer is running, but also allow scheduling before start (for initial setup)
                # The observer can have watches scheduled before it's started
                if not self.is_running:
                    print(f"[GT3X Watcher] Warning: Observer not running yet, but scheduling watch for: {normalized_path}")
                
                self.observer.schedule(self.event_handler, normalized_path, recursive=False)
                self.watched_accel_folders.add(normalized_path)
                print(f"[GT3X Watcher] OK Now watching AccelerometerData folder: {normalized_path}")
            else:
                print(f"[GT3X Watcher] Error: Observer not initialized, cannot watch: {normalized_path}")
        except Exception as e:
            print(f"[GT3X Watcher] Error watching AccelerometerData folder {normalized_path}: {e}")
            import traceback
            traceback.print_exc()
    
    def _check_existing_files(self, base_path: str):
        """Check for existing GT3X files in AccelerometerData folders (only at date folder level)"""
        try:
            base_folder = Path(base_path)
            if not base_folder.exists():
                return
            
            # Only check AccelerometerData folders directly under date folders (not recursively)
            accelerometer_folders = []
            for date_folder in base_folder.iterdir():
                if date_folder.is_dir():
                    accel_folder = date_folder / "AccelerometerData"
                    if accel_folder.exists() and accel_folder.is_dir():
                        accelerometer_folders.append(accel_folder)
            
            if not accelerometer_folders:
                print(f"[GT3X Watcher] No AccelerometerData folders found in date folders under {base_path}")
                return
            
            total_unconverted = 0
            for accel_folder in accelerometer_folders:
                # Find all .gt3x files in this AccelerometerData folder
                gt3x_files = list(accel_folder.glob("*.gt3x"))
                if gt3x_files:
                    unconverted = []
                    for gt3x_file in gt3x_files:
                        csv_file = gt3x_file.with_suffix('.csv')
                        if not csv_file.exists():
                            unconverted.append(gt3x_file)
                    
                    if unconverted:
                        total_unconverted += len(unconverted)
                        print(f"[GT3X Watcher] Found {len(unconverted)} unconverted file(s) in {accel_folder}")
                        for gt3x_file in unconverted:
                            print(f"[GT3X Watcher] Processing existing file: {gt3x_file.name}")
                            # Process it using the same event handler
                            if hasattr(self, 'event_handler'):
                                self.event_handler._handle_gt3x_file(gt3x_file)
            
            if total_unconverted > 0:
                print(f"[GT3X Watcher] Total unconverted files found: {total_unconverted}")
            else:
                print(f"[GT3X Watcher] All existing GT3X files are already converted")
        except Exception as e:
            print(f"[GT3X Watcher] Error checking existing files: {e}")
            import traceback
            traceback.print_exc()
    
    def stop(self):
        """Stop the file watcher"""
        if not self.is_running:
            return
        
        try:
            if self.observer:
                self.observer.stop()
                self.observer.join(timeout=5)
            self.is_running = False
            self.watched_path = None
            print("[GT3X Watcher] GT3X file watcher stopped")
        
        except Exception as e:
            print(f"[GT3X Watcher] Error stopping GT3X watcher: {e}")
            import traceback
            traceback.print_exc()


# Global watcher instance
_gt3x_watcher = None


def get_gt3x_watcher():
    """Get the global GT3X watcher instance"""
    global _gt3x_watcher
    if _gt3x_watcher is None:
        _gt3x_watcher = GT3XWatcher()
    return _gt3x_watcher

