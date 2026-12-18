"""
Utility for transferring recording files to shared drives
"""
import os
import shutil
import time
import hashlib
import json
import threading
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
try:
    import psutil
except ImportError:
    psutil = None
    print("[File Transfer] Warning: psutil not installed. Network type detection disabled.")
import socket

from config import (
    BASE_RECORDINGS_DIR, SHARED_DRIVE_PATH, get_date_folder,
    get_folder_cleanup_enabled, get_folder_cleanup_frequency_minutes,
    get_folder_cleanup_check_time, get_folder_cleanup_removal_delay_seconds,
    get_folder_cleanup_verify_content_hash, get_folder_cleanup_skip_hash_for_files_larger_mb,
    get_folder_cleanup_max_days_to_check, get_folder_cleanup_retry_transfer_time,
    is_inference_only,
)
from utils.shared_drive import ensure_connected as ensure_shared_drive_connected

# Prevent overlapping auto-transfers for the same date/items combination.
# Overlaps caused long-running duplicate jobs and queue buildup.
_active_auto_transfer_keys = set()
_active_auto_transfer_lock = threading.Lock()


def _is_rgb_file_being_processed(file_path: str) -> bool:
    """
    Return True if the RGB .flv file is currently pending/processing in TaskManager.
    This prevents transfer cleanup from deleting files before AI can open them.
    """
    try:
        from utils.task_manager import get_task_manager, TaskStatus
        manager = get_task_manager()
        abs_path = os.path.abspath(file_path)
        for task in manager.tasks.values():
            if (
                task.get('file_path') == abs_path
                and task.get('status') in [TaskStatus.PENDING.value, TaskStatus.PROCESSING.value]
            ):
                return True
    except Exception as e:
        # Fail open: if task manager check fails, keep current behavior and log warning
        print(f"[File Transfer] Warning: Could not check task state for {file_path}: {e}")
    return False


def copy_file_if_different(src, dst):
    """
    Copy a file only if it doesn't exist or has been modified.
    Returns True if file was copied, False if skipped (already exists).
    """
    # If destination doesn't exist, copy it
    if not os.path.exists(dst):
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
        return True
    
    # If destination exists, check if source is newer or different size
    try:
        src_stat = os.stat(src)
        dst_stat = os.stat(dst)
        
        # Copy if source is newer or different size
        if src_stat.st_mtime > dst_stat.st_mtime or src_stat.st_size != dst_stat.st_size:
            shutil.copy2(src, dst)
            return True
        
        # File already exists and is identical
        return False
    except (OSError, IOError) as e:
        # File might be locked or still being written - log and skip for now
        # The retry logic in copy_directory_incremental will handle this
        print(f"[File Transfer] Warning: Could not stat file {src}: {e}")
        raise


def copy_file_if_different_with_retry(src, dst, max_retries=3, retry_delay=2):
    """
    Copy a file only if changed, with retry logic for transient failures.
    Returns (success, copied, skipped).
    """
    for attempt in range(max_retries):
        try:
            copied = copy_file_if_different(src, dst)
            return True, copied, not copied
        except (OSError, IOError, PermissionError) as e:
            # Errno 22 (Invalid argument) is usually not transient for this path.
            if getattr(e, 'errno', None) == 22:
                print(f"[File Transfer] Invalid file/path argument for {src}: {e}")
                return False, False, False

            if attempt < max_retries - 1:
                wait_s = retry_delay * (attempt + 1)
                print(f"[File Transfer] Attempt {attempt + 1} failed for {os.path.basename(src)}: {e}. Retrying in {wait_s}s...")
                time.sleep(wait_s)
            else:
                print(f"[File Transfer] Failed to copy {os.path.basename(src)} after {max_retries} attempts: {e}")
                return False, False, False
        except Exception as e:
            if attempt < max_retries - 1:
                time.sleep(retry_delay)
            else:
                print(f"[File Transfer] Failed to copy {os.path.basename(src)} after {max_retries} attempts: {e}")
                return False, False, False

    return False, False, False


def copy_directory_incremental(src, dst, max_retries=3, retry_delay=2, only_encrypted=False):
    """
    Copy directory incrementally - only copies new or modified files.
    With only_encrypted, copies only .gpg files (issue #5).
    Returns (success, copied_count, skipped_count, failed_count, transferred_files)
    """
    copied = 0
    skipped = 0
    failed = 0
    transferred_files = []
    # Create destination directory if it doesn't exist
    os.makedirs(dst, exist_ok=True)
    
    # Walk through all files in source directory
    for root, dirs, files in os.walk(src):
        # Calculate relative path from source
        rel_path = os.path.relpath(root, src)
        dst_dir = os.path.join(dst, rel_path) if rel_path != '.' else dst
        
        # Create subdirectories in destination
        os.makedirs(dst_dir, exist_ok=True)
        
        # Sort files to ensure consistent processing order (important for last file)
        files = sorted(files)
        
        # Copy each file
        for filename in files:
            if only_encrypted and not filename.endswith('.gpg'):
                continue
            src_file = os.path.join(root, filename)
            dst_file = os.path.join(dst_dir, filename)

            # Skip if source file doesn't exist (might have been deleted)
            if not os.path.exists(src_file):
                print(f"[File Transfer] Warning: Source file does not exist: {src_file}")
                continue
            
            success, was_copied, was_skipped = copy_file_if_different_with_retry(
                src_file, dst_file, max_retries=max_retries, retry_delay=retry_delay
            )
            if success and was_copied:
                copied += 1
                transferred_files.append(src_file)
            elif success and was_skipped:
                skipped += 1
            else:
                failed += 1
    
    return (failed == 0, copied, skipped, failed, transferred_files)


def copy_with_retry(src, dst, max_retries=3, retry_delay=2):
    """Copy a file or directory with retry logic (legacy wrapper)"""
    for attempt in range(max_retries):
        try:
            if os.path.isfile(src):
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)
            elif os.path.isdir(src):
                # Use incremental copy for directories
                success, copied, skipped, failed = copy_directory_incremental(src, dst, max_retries, retry_delay)
                return success
            return True
        except Exception as e:
            if attempt < max_retries - 1:
                print(f"[File Transfer] Attempt {attempt + 1} failed: {e}. Retrying in {retry_delay}s...")
                time.sleep(retry_delay)
            else:
                print(f"[File Transfer] Failed after {max_retries} attempts: {e}")
                return False
    return False


def is_shared_drive_accessible(shared_path):
    """Check if the shared drive is accessible, authenticating with the share account if needed"""
    if not shared_path:
        return False

    try:
        # Connects to a UNC share with the shared_drive credentials when it is not yet reachable
        return ensure_shared_drive_connected(shared_path)
    except Exception as e:
        print(f"[File Transfer] Shared drive not accessible: {e}")
        return False

def get_active_interface_name():
    """
    Finds the name of the network interface currently used for internet access.
    
    Returns:
        str or None: The name of the active interface, or None if not found.
    """
    try:
        # Connect to an external host (Google's DNS) to find the local IP
        # used for the connection
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        local_ip = s.getsockname()[0]
        s.close()
    except socket.error:
        # No internet connection or host unreachable
        return None

    # Iterate over all network interfaces
    all_interfaces = psutil.net_if_addrs()
    for if_name, if_addrs in all_interfaces.items():
        for addr in if_addrs:
            # Check if the address is an IPv4 address and matches our local IP
            if addr.family == socket.AF_INET and addr.address == local_ip:
                # Check if the interface is up and running
                if_stats = psutil.net_if_stats().get(if_name)
                if if_stats and if_stats.isup:
                    return if_name
    return None

def get_connection_type():
    """
    Determines if the active internet connection is Ethernet or Wi-Fi.

    Returns:
        str: "ethernet", "wifi", or "unknown"
    """
    if_name = get_active_interface_name()

    if if_name is None:
        return "no connection"

    # Check name patterns for connection type
    # These are common patterns, but might not cover all possible driver names
    if_name_lower = if_name.lower()
    
    # Windows-specific names
    if "ethernet" in if_name_lower:
        return "ethernet"
    if "wi-fi" in if_name_lower or "wifi" in if_name_lower:
        return "wifi"
    
    # Linux-specific names
    if if_name_lower.startswith("eth") or if_name_lower.startswith("enp"):
        return "ethernet"
    if if_name_lower.startswith("wlan") or if_name_lower.startswith("wlp"):
        return "wifi"
        
    # macOS-specific names (Wi-Fi is often 'en0' or 'en1')
    # This is less reliable, as 'en0' can also be Ethernet on some Macs
    # A more robust macOS check would involve subprocess calls to `networksetup`
    if if_name_lower.startswith("en"):
        # On modern macOS, en0 is often Wi-Fi.
        # This is a heuristic.
        print(f"Warning: Interface '{if_name}' on macOS could be Wi-Fi or Ethernet.")
        # We'll default to Wi-Fi for 'en0' as it's common, but this isn't guaranteed.
        return "wifi / ethernet (macOS 'en' interface)"

    return "unknown"

def transfer_date_folder_to_shared_drive(date_folder=None, force_full=False, transfer_items=None):
    """
    Transfer a date folder to the shared drive.
    - Ethernet: Transfers complete folder (RGB, Depth, ProcessedOutputs, etc.)
    - WiFi: Transfers only ProcessedOutputs (to save bandwidth)
    
    Note:
    - Only encrypted (.gpg) files are transferred (issue #5). The day folder is swept for
      finished plain files first (utils/encryption.py), so they go encrypted.
    - For RGB folder, only .flv.gpg files are transferred,
      regardless of network connection type. Other files in RGB folder are ignored.
    - For ProcessedOutputs folder, only .json.gpg files are transferred.
    - For Depth folder, only .zip.gpg files are transferred.
    
    Args:
        date_folder: Date folder name (e.g., '10-28-2025'). If None, uses today's date.
        force_full: If True, transfer everything regardless of connection type.
        transfer_items: Optional list of items to transfer. If None, transfers all items.
    
    Returns:
        dict with 'success', 'message', 'transferred_path', 'connection_type' keys
    """
    # Check if shared drive is configured
    if not SHARED_DRIVE_PATH:
        return {
            'success': False,
            'message': 'Shared drive path not configured',
            'transferred_path': None
        }
    
    # Check if shared drive is accessible
    if not is_shared_drive_accessible(SHARED_DRIVE_PATH):
        return {
            'success': False,
            'message': f'Shared drive not accessible: {SHARED_DRIVE_PATH}',
            'transferred_path': None
        }
    
    # Detect network connection type
    connection_type = get_connection_type()
    connection_type_lower = connection_type.lower() if connection_type else ""
    print(f"[File Transfer] Connection type: {connection_type}")
    
    # Determine what to transfer based on connection type
    # For ethernet or unknown connection types, transfer specific folders: RGB, Depth, ProcessedOutputs, AccelerometerData, EnvironmentData
    if force_full or 'ethernet' in connection_type_lower:
        transfer_mode = 'full'
        folders_to_transfer = transfer_items or ['RGB', 'Depth', 'ProcessedOutputs', 'AccelerometerData', 'EnvironmentData']
        print("[File Transfer] Mode: Full transfer (Ethernet) - transferring: RGB, Depth, ProcessedOutputs, AccelerometerData, EnvironmentData")
    elif 'wifi' in connection_type_lower:
        transfer_mode = 'processed_only'
        folders_to_transfer = ['ProcessedOutputs']
        print("[File Transfer] Mode: WiFi detected - transferring ProcessedOutputs only")
    else:
        # Unknown connection type - default to full transfer to be safe
        transfer_mode = 'full'
        folders_to_transfer = transfer_items or ['RGB', 'Depth', 'ProcessedOutputs', 'AccelerometerData', 'EnvironmentData']
        print("[File Transfer] Mode: Unknown connection - defaulting to full transfer (RGB, Depth, ProcessedOutputs, AccelerometerData, EnvironmentData)")
    
    # Get the date folder to transfer
    if not date_folder:
        date_folder = get_date_folder()
    
    source_path = os.path.join(BASE_RECORDINGS_DIR, date_folder)
    
    # Check if source exists
    if not os.path.exists(source_path):
        return {
            'success': False,
            'message': f'Source folder does not exist: {source_path}',
            'transferred_path': None,
            'connection_type': connection_type
        }
    
    # Encrypt finished plain files first: only .gpg files are transferred (issue #5)
    try:
        from utils.encryption import encrypt_day_folder
        encrypt_day_folder(source_path)
    except Exception as e:
        print(f"[File Transfer] Warning: encrypting {source_path} before transfer failed: {e}")

    # Destination path on shared drive
    destination_path = os.path.join(SHARED_DRIVE_PATH, date_folder)

    print(f"[File Transfer] Starting transfer of {date_folder}")
    print(f"[File Transfer] Source: {source_path}")
    print(f"[File Transfer] Destination: {destination_path}")
    
    # Create transfer record in MongoDB with status "transferring"
    transfer_id = None
    try:
        from utils.mongodb import create_transfer_record_in_mongodb
        transfer_id = create_transfer_record_in_mongodb({
            'date_folder': date_folder,
            'status': 'transferring',
            'connection_type': connection_type,
            'transfer_mode': transfer_mode,
            'transferred_path': destination_path,
            'transferred_items': folders_to_transfer,
        })
        if transfer_id:
            print(f"[File Transfer] Created transfer record in MongoDB (id: {transfer_id}, status: transferring)")
    except Exception as e:
        print(f"[File Transfer] Warning: Could not create transfer record in MongoDB: {e}")
    
    # Record transfer start time
    transfer_start_time = time.time()
    
    try:
        # Get list of items in source folder
        all_items = os.listdir(source_path)
        if not all_items:
            return {
                'success': False,
                'message': 'Source folder is empty',
                'transferred_path': None,
                'connection_type': connection_type
            }
        
        # Filter items based on transfer mode
        if folders_to_transfer:
            items_to_transfer = [item for item in all_items if item in folders_to_transfer]
            if not items_to_transfer:
                return {
                    'success': False,
                    'message': f'No ProcessedOutputs folder found in {source_path}',
                    'transferred_path': None,
                    'connection_type': connection_type
                }
            print(f"[File Transfer] Filtered transfer mode: Only transferring {folders_to_transfer}")
        else:
            items_to_transfer = all_items
            print(f"[File Transfer] Full transfer mode: Transferring all {len(items_to_transfer)} folder(s): {', '.join(items_to_transfer)}")
        
        # Create destination folder if it doesn't exist
        os.makedirs(destination_path, exist_ok=True)
        
        # Transfer each subfolder
        transferred_items = []
        transferred_files = []
        failed_items = []
        total_copied = 0
        total_skipped = 0
        
        for item in items_to_transfer:
            item_source = os.path.join(source_path, item)
            item_dest = os.path.join(destination_path, item)
            
            print(f"[File Transfer] Transferring {item}...")
            
            if os.path.isdir(item_source):
                # Special handling for RGB folder: only transfer .flv.gpg files
                if item == 'RGB':
                    print(f"[File Transfer] RGB folder detected - only transferring .flv.gpg files")
                    os.makedirs(item_dest, exist_ok=True)
                    
                    # Find all .flv.gpg files in RGB folder
                    rgb_copied = 0
                    rgb_skipped = 0
                    rgb_failed = 0
                    
                    try:
                        for filename in os.listdir(item_source):
                            if filename.endswith('.flv.gpg'):
                                src_file = os.path.join(item_source, filename)
                                dst_file = os.path.join(item_dest, filename)
                                
                                try:
                                    success, was_copied, was_skipped = copy_file_if_different_with_retry(
                                        src_file, dst_file
                                    )
                                    if success and was_copied:
                                        rgb_copied += 1
                                        transferred_files.append(src_file)
                                    elif success and was_skipped:
                                        rgb_skipped += 1
                                    else:
                                        rgb_failed += 1
                                except Exception as e:
                                    print(f"[File Transfer] [{filename}] Failed to copy {filename}: {e}")
                                    rgb_failed += 1
                        
                        total_copied += rgb_copied
                        total_skipped += rgb_skipped
                        
                        # After transferring .flv.gpg files, remove .json and .flv files from RGB folder
                        json_deleted = 0
                        flv_deleted = 0
                        try:
                            for filename in os.listdir(item_source):
                                file_path = os.path.join(item_source, filename)
                                if filename.endswith('.json'):
                                    # Do not delete if this .json is still queued/running for AI.
                                    if _is_rgb_file_being_processed(file_path.replace('.json', '.flv')):
                                        print(f"[File Transfer] Skipped deleting .json file (AI task pending/processing): {filename}")
                                        continue
                                    try:
                                        os.remove(file_path)
                                        json_deleted += 1
                                        print(f"[File Transfer] Deleted .json file: {filename}")
                                    except Exception as e:
                                        print(f"[File Transfer] Failed to delete .json file {filename}: {e}")
                                elif filename.endswith('.flv') and not filename.endswith('.flv.gpg'):
                                    # Only remove the .flv file if a corresponding .flv.gpg exists
                                    flv_gpg_name = filename + '.gpg'
                                    flv_gpg_path = os.path.join(item_source, flv_gpg_name)
                                    if os.path.exists(flv_gpg_path):
                                        # Do not delete if this .flv is still queued/running for AI.
                                        if _is_rgb_file_being_processed(file_path):
                                            print(f"[File Transfer] Skipped deleting .flv file (AI task pending/processing): {filename}")
                                            continue
                                        try:
                                            os.remove(file_path)
                                            flv_deleted += 1
                                            print(f"[File Transfer] Deleted .flv file: {filename}")
                                        except Exception as e:
                                            print(f"[File Transfer] Failed to delete .flv file {filename}: {e}")
                                    else:
                                        print(f"[File Transfer] Skipped deleting .flv file (no corresponding .flv.gpg): {filename}")
                            if json_deleted > 0 or flv_deleted > 0:
                                print(f"[File Transfer] Cleaned up RGB folder: {json_deleted} .json file(s) and {flv_deleted} .flv file(s) removed")
                        except Exception as e:
                            print(f"[File Transfer] Error cleaning up RGB folder (removing .json/.flv files): {e}")
                        
                        if rgb_copied > 0:
                            transferred_items.append(item)
                            print(f"[File Transfer] [OK] {item}: {rgb_copied} .flv.gpg files transferred, {rgb_skipped} already up-to-date")
                        elif rgb_failed > 0:
                            failed_items.append(item)
                            print(f"[File Transfer] [FAIL] {item} transfer failed: {rgb_failed} file(s) failed")
                    except Exception as e:
                        print(f"[File Transfer] Error processing RGB folder: {e}")
                        failed_items.append(item)
                elif item == 'Depth':
                    # Special handling for Depth folder: only transfer encrypted .zip.gpg files (no extraction)
                    print(f"[File Transfer] Depth folder detected - transferring .zip.gpg files")
                    os.makedirs(item_dest, exist_ok=True)
                    
                    depth_copied = 0
                    depth_skipped = 0
                    depth_failed = 0
                    transferred_zips = []  # Track successfully transferred zip files for deletion
                    retry_zip_cleanup_map = {}  # zip path -> list of source frame paths to delete after successful transfer
                    
                    try:
                        # Walk through all subdirectories in Depth folder (date-time segments)
                        for root, dirs, files in os.walk(item_source):
                            # Calculate relative path from source
                            rel_path = os.path.relpath(root, item_source)
                            dst_dir = os.path.join(item_dest, rel_path) if rel_path != '.' else item_dest
                            
                            # Find all encrypted segment zips in this subdirectory. A plain .zip is
                            # encrypted by the sweep once complete; until then it is not sent.
                            zip_files = [f for f in files if f.endswith('.zip.gpg')]
                            has_plain_zip = any(f.endswith('.zip') for f in files)

                            # If no zip exists but frame files (.png, or .gz in older recordings) do,
                            # build a segment zip, encrypt it, then transfer it.
                            if not zip_files and not has_plain_zip:
                                from utils.depth_frames import is_depth_frame
                                gz_files = [f for f in files if is_depth_frame(f)]
                                if gz_files:
                                    # Guard against zipping a segment still actively being written.
                                    newest_gz_mtime = max(os.path.getmtime(os.path.join(root, f)) for f in gz_files)
                                    newest_gz_age_seconds = time.time() - newest_gz_mtime
                                    if newest_gz_age_seconds < 120:
                                        print(
                                            f"[File Transfer] No .zip in {rel_path} ({len(gz_files)} frame files present) — "
                                            f"newest frame is {newest_gz_age_seconds:.1f}s old, skipping zip build for now"
                                        )
                                        continue

                                    segment_name = os.path.basename(root.rstrip("\\/"))
                                    generated_zip_name = f"{segment_name}.zip"
                                    generated_zip_path = os.path.join(root, generated_zip_name)
                                    retry_zip_task_id = None
                                    try:
                                        from utils.mongodb import create_operation_task
                                        retry_zip_task_id = create_operation_task(
                                            'retry_transfer_zip_depth',
                                            root,
                                            {
                                                'segment_path': root,
                                                'segment_relative_path': rel_path,
                                                'gz_count': len(gz_files)
                                            }
                                        )
                                    except Exception as e:
                                        print(f"[File Transfer] Warning: Could not create retry zip task in MongoDB for {rel_path}: {e}")
                                    print(
                                        f"[File Transfer] No .zip in {rel_path} ({len(gz_files)} frame files present) — "
                                        f"building {generated_zip_name} before transfer"
                                    )
                                    try:
                                        with zipfile.ZipFile(generated_zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
                                            for gz_filename in sorted(gz_files):
                                                src_gz = os.path.join(root, gz_filename)
                                                zipf.write(src_gz, arcname=gz_filename)
                                        from utils.encryption import encrypt_file
                                        if not encrypt_file(generated_zip_path):
                                            raise RuntimeError(f"could not encrypt {generated_zip_path}")
                                        zip_files = [generated_zip_name + '.gpg']
                                        retry_zip_cleanup_map[generated_zip_path + '.gpg'] = [os.path.join(root, f) for f in gz_files]
                                        print(f"[File Transfer] Built segment zip: {generated_zip_path}")
                                        if retry_zip_task_id:
                                            try:
                                                from utils.mongodb import update_operation_task
                                                update_operation_task(
                                                    retry_zip_task_id,
                                                    root,
                                                    True,
                                                    result={
                                                        'zip_path': generated_zip_path,
                                                        'gz_count': len(gz_files),
                                                        'source': 'retry_transfer'
                                                    }
                                                )
                                            except Exception as e:
                                                print(f"[File Transfer] Warning: Could not mark retry zip task success for {rel_path}: {e}")
                                    except Exception as e:
                                        print(f"[File Transfer] Failed to build zip for {rel_path}: {e}")
                                        depth_failed += 1
                                        if retry_zip_task_id:
                                            try:
                                                from utils.mongodb import update_operation_task
                                                update_operation_task(
                                                    retry_zip_task_id,
                                                    root,
                                                    False,
                                                    error=str(e)
                                                )
                                            except Exception as update_error:
                                                print(f"[File Transfer] Warning: Could not mark retry zip task failure for {rel_path}: {update_error}")
                            if not zip_files:
                                continue
                            
                            # Transfer all .zip files (either existing or newly created)
                            for zip_filename in zip_files:
                                src_zip = os.path.join(root, zip_filename)
                                dst_zip = os.path.join(dst_dir, zip_filename)
                                
                                try:
                                    # Copy zip file
                                    os.makedirs(dst_dir, exist_ok=True)
                                    success, was_copied, was_skipped = copy_file_if_different_with_retry(
                                        src_zip, dst_zip
                                    )
                                    
                                    if success and was_copied:
                                        depth_copied += 1
                                        # Track for deletion after successful transfer
                                        transferred_zips.append(src_zip)
                                        transferred_files.append(src_zip)
                                        if src_zip in retry_zip_cleanup_map:
                                            deleted_gz_count = 0
                                            for src_gz in retry_zip_cleanup_map[src_zip]:
                                                try:
                                                    if os.path.exists(src_gz):
                                                        os.remove(src_gz)
                                                        deleted_gz_count += 1
                                                except Exception as e:
                                                    print(f"[File Transfer] Failed to delete source frame after retry zip transfer ({src_gz}): {e}")
                                            print(
                                                f"[File Transfer] Deleted {deleted_gz_count}/{len(retry_zip_cleanup_map[src_zip])} "
                                                f"frame files after successful retry zip transfer: {src_zip}"
                                            )
                                    elif success and was_skipped:
                                        depth_skipped += 1
                                    else:
                                        depth_failed += 1
                                        
                                except Exception as e:
                                    print(f"[File Transfer] Failed to copy {zip_filename}: {e}")
                                    depth_failed += 1
                        
                        total_copied += depth_copied
                        total_skipped += depth_skipped
                        
                        if depth_copied > 0:
                            transferred_items.append(item)
                            print(f"[File Transfer] [OK] {item}: {depth_copied} .zip.gpg files transferred, {depth_skipped} already up-to-date")
                        elif depth_failed > 0:
                            failed_items.append(item)
                            print(f"[File Transfer] [FAIL] {item} transfer failed: {depth_failed} file(s) failed")
                        
                        # Log progress for debugging
                        print(f"[File Transfer] Depth transfer complete. Total copied so far: {total_copied}, Total skipped: {total_skipped}")
                    except Exception as e:
                        print(f"[File Transfer] Error processing Depth folder: {e}")
                        import traceback
                        traceback.print_exc()
                        failed_items.append(item)
                elif item == 'ProcessedOutputs':
                    # Special handling for ProcessedOutputs folder: only transfer encrypted .json.gpg files
                    print(f"[File Transfer] ProcessedOutputs folder detected - only transferring .json.gpg files")
                    os.makedirs(item_dest, exist_ok=True)
                    
                    processed_copied = 0
                    processed_skipped = 0
                    processed_failed = 0
                    
                    try:
                        # Walk through all subdirectories in ProcessedOutputs folder
                        for root, dirs, files in os.walk(item_source):
                            # Calculate relative path from source
                            rel_path = os.path.relpath(root, item_source)
                            dst_dir = os.path.join(item_dest, rel_path) if rel_path != '.' else item_dest
                            
                            # Find all encrypted .json.gpg files in this subdirectory
                            json_files = [f for f in files if f.endswith('.json.gpg')]

                            # Skip everything else (plain results not yet encrypted, videos)
                            skipped_files = [f for f in files if not f.endswith('.json.gpg')]
                            if skipped_files:
                                print(f"[File Transfer] Skipping {len(skipped_files)} unencrypted or non-JSON file(s) in {rel_path}")
                            
                            for json_filename in json_files:
                                src_json = os.path.join(root, json_filename)
                                dst_json = os.path.join(dst_dir, json_filename)
                                
                                try:
                                    # Copy JSON file
                                    os.makedirs(dst_dir, exist_ok=True)
                                    success, was_copied, was_skipped = copy_file_if_different_with_retry(
                                        src_json, dst_json
                                    )
                                    
                                    if success and was_copied:
                                        processed_copied += 1
                                        transferred_files.append(src_json)
                                    elif success and was_skipped:
                                        processed_skipped += 1
                                    else:
                                        processed_failed += 1
                                        
                                except Exception as e:
                                    print(f"[File Transfer] Failed to copy {json_filename}: {e}")
                                    processed_failed += 1
                        
                        total_copied += processed_copied
                        total_skipped += processed_skipped
                        
                        if processed_copied > 0:
                            transferred_items.append(item)
                            print(f"[File Transfer] [OK] {item}: {processed_copied} .json.gpg files transferred, {processed_skipped} already up-to-date")
                        elif processed_failed > 0:
                            failed_items.append(item)
                            print(f"[File Transfer] [FAIL] {item} transfer failed: {processed_failed} file(s) failed")
                    except Exception as e:
                        print(f"[File Transfer] Error processing ProcessedOutputs folder: {e}")
                        import traceback
                        traceback.print_exc()
                        failed_items.append(item)
                else:
                    # For other folders (AccelerometerData, EnvironmentData), copy the encrypted files
                    success, copied, skipped, failed, transferred_files = copy_directory_incremental(
                        item_source, item_dest, only_encrypted=True
                    )
                    total_copied += copied
                    total_skipped += skipped
                    
                    if copied > 0:
                        transferred_items.append(item)
                        print(f"[File Transfer] [OK] {item}: {copied} new/modified, {skipped} already up-to-date")
                    elif failed > 0:
                        failed_items.append(item)
                        print(f"[File Transfer] [FAIL] {item} transfer failed: {failed} file(s) failed")
            else:
                if copy_with_retry(item_source, item_dest):
                    transferred_items.append(item)
                    transferred_files.append(item_source)
                    print(f"[File Transfer] [OK] {item} transferred successfully")
                else:
                    failed_items.append(item)
                    print(f"[File Transfer] [FAIL] {item} transfer failed")
        
        # Calculate transfer time
        transfer_end_time = time.time()
        transfer_time_seconds = transfer_end_time - transfer_start_time
        transfer_time_minutes = transfer_time_seconds / 60
        
        if failed_items:
            print(f"[File Transfer] Transfer completed in {transfer_time_seconds:.2f} seconds ({transfer_time_minutes:.2f} minutes)")
            result = {
                'success': False,
                'message': f'Transfer partially failed. Failed: {", ".join(failed_items)}',
                'transferred_path': destination_path,
                'transferred_items': transferred_items,
                'transferred_files': transferred_files,
                'failed_items': failed_items,
                'connection_type': connection_type,
                'transfer_mode': transfer_mode,
                'files_copied': total_copied,
                'files_already_exist': total_skipped,
                'transfer_time_seconds': transfer_time_seconds,
                'transfer_time_minutes': transfer_time_minutes
            }
            
            # Update transfer record in MongoDB with final status
            if transfer_id:
                try:
                    from utils.mongodb import update_transfer_record_in_mongodb
                    update_transfer_record_in_mongodb(transfer_id, result)
                    print(f"[File Transfer] Updated transfer record in MongoDB (id: {transfer_id}, status: error)")
                except Exception as mongodb_error:
                    print(f"[File Transfer] Warning: Could not update transfer record in MongoDB: {mongodb_error}")
            else:
                # Fallback: use old method if transfer_id not available
                try:
                    from utils.status_manager import add_transfer_record
                    add_transfer_record(result)
                except Exception as status_error:
                    print(f"[File Transfer] Warning: Could not update status after transfer: {status_error}")
            
            return result
        else:
            message = f'Successfully transferred {len(transferred_items)} folder(s)'
            if total_copied > 0:
                message += f': {total_copied} new/modified file(s)'
            if total_skipped > 0:
                message += f', {total_skipped} already up-to-date'
           
            
            print(f"[File Transfer] Transfer completed successfully in {transfer_time_seconds:.2f} seconds ({transfer_time_minutes:.2f} minutes)")
            print(f"[File Transfer] Summary: {total_copied} files copied, {total_skipped} already up-to-date")
            
            result = {
                'success': True,
                'message': message,
                'transferred_path': destination_path,
                'transferred_items': transferred_items,
                'transferred_files': transferred_files,
                'connection_type': connection_type,
                'transfer_mode': transfer_mode,
                'files_copied': total_copied,
                'files_already_exist': total_skipped,
                'transfer_time_seconds': transfer_time_seconds,
                'transfer_time_minutes': transfer_time_minutes
            }
            
            # Update transfer record in MongoDB with final status
            if transfer_id:
                try:
                    from utils.mongodb import update_transfer_record_in_mongodb
                    update_transfer_record_in_mongodb(transfer_id, result)
                    print(f"[File Transfer] Updated transfer record in MongoDB (id: {transfer_id}, status: success)")
                except Exception as mongodb_error:
                    print(f"[File Transfer] Warning: Could not update transfer record in MongoDB: {mongodb_error}")
                    import traceback
                    traceback.print_exc()
            else:
                # Fallback: use old method if transfer_id not available
                try:
                    from utils.status_manager import add_transfer_record
                    add_transfer_record(result)
                    print(f"[File Transfer] Transfer record saved to MongoDB")
                except Exception as status_error:
                    print(f"[File Transfer] Warning: Could not update status after transfer: {status_error}")
                    import traceback
                    traceback.print_exc()
            
            return result
    
    except Exception as e:
        # Calculate transfer time even on error
        transfer_end_time = time.time()
        transfer_time_seconds = transfer_end_time - transfer_start_time
        transfer_time_minutes = transfer_time_seconds / 60
        
        print(f"[File Transfer] Error during transfer: {e}")
        print(f"[File Transfer] Transfer failed after {transfer_time_seconds:.2f} seconds ({transfer_time_minutes:.2f} minutes)")
        
        result = {
            'success': False,
            'message': f'Transfer error: {str(e)}',
            'transferred_path': destination_path if 'destination_path' in locals() else None,
            'transferred_files': transferred_files,
            'connection_type': connection_type,
            'transfer_time_seconds': transfer_time_seconds,
            'transfer_time_minutes': transfer_time_minutes,
            'transferred_items': [],
            'files_copied': 0,
            'files_already_exist': 0
        }
        
        # Update transfer record in MongoDB with error status
        if transfer_id:
            try:
                from utils.mongodb import update_transfer_record_in_mongodb
                update_transfer_record_in_mongodb(transfer_id, result)
                print(f"[File Transfer] Updated transfer record in MongoDB (id: {transfer_id}, status: error)")
            except Exception as mongodb_error:
                print(f"[File Transfer] Warning: Could not update transfer record in MongoDB: {mongodb_error}")
        else:
            # Fallback: use old method if transfer_id not available
            try:
                from utils.status_manager import add_transfer_record
                add_transfer_record(result)
            except Exception as status_error:
                print(f"[File Transfer] Warning: Could not update status after transfer error: {status_error}")
        
        return result


def get_transfer_status():
    """Get current transfer configuration status"""
    connection_type = get_connection_type()
    return {
        'configured': SHARED_DRIVE_PATH is not None,
        'shared_drive_path': SHARED_DRIVE_PATH,
        'accessible': is_shared_drive_accessible(SHARED_DRIVE_PATH) if SHARED_DRIVE_PATH else False,
        'local_recordings_path': BASE_RECORDINGS_DIR,
        'connection_type': connection_type,
        'transfer_mode': 'full' if connection_type == 'ethernet' else 'processed_only' if connection_type == 'wifi' else 'full'
    }


def _extract_date_folder_from_path(file_path):
    """
    Extract date folder (MM-DD-YYYY) from a file path.
    Looks for the pattern MM-DD-YYYY in the path.
    
    Args:
        file_path: Full path to a file
        
    Returns:
        Date folder string (e.g., '11-17-2025') or None if not found
    """
    import re
    if not file_path:
        return None
    
    # Pattern to match MM-DD-YYYY format
    date_pattern = re.compile(r'(\d{2}-\d{2}-\d{4})')
    match = date_pattern.search(file_path)
    
    if match:
        return match.group(1)
    
    return None


def transfer_accelerometer_data_folder(date_folder: str) -> dict:
    """
    Copy only the AccelerometerData subfolder for a date to the shared drive.
    Skips on WiFi (same policy as GT3X watcher).
    Creates/updates MongoDB transfer records like transfer_date_folder_to_shared_drive
    (create_transfer_record_in_mongodb while running, then update_transfer_record_in_mongodb).
    Intended to run once after accelerometer AI completes, instead of re-copying multi-GB
    accel data on every RGB/depth auto-transfer.
    """
    if is_inference_only():
        # Inference-only storage mode (issue #4): recordings are deleted once their inference is
        # in MongoDB and nothing is sent to the shared drive
        print("[File Transfer] Inference-only storage mode: AccelerometerData sync skipped")
        return {'success': True, 'skipped': True, 'message': 'Inference-only storage mode: no transfer'}
    if not SHARED_DRIVE_PATH:
        return {'success': False, 'skipped': True, 'message': 'Shared drive not configured'}
    if not is_shared_drive_accessible(SHARED_DRIVE_PATH):
        return {'success': False, 'skipped': True, 'message': f'Shared drive not accessible: {SHARED_DRIVE_PATH}'}
    connection_type = get_connection_type()
    connection_type_lower = (connection_type or '').lower()
    if 'wifi' in connection_type_lower:
        print("[File Transfer] WiFi detected - skipping AccelerometerData-only sync (bandwidth policy)")
        return {'success': True, 'skipped': True, 'message': 'Skipped AccelerometerData on WiFi'}
    item_source = os.path.join(BASE_RECORDINGS_DIR, date_folder, 'AccelerometerData')
    if not os.path.isdir(item_source):
        return {'success': True, 'skipped': True, 'message': 'No AccelerometerData folder locally'}
    item_dest = os.path.join(SHARED_DRIVE_PATH, date_folder, 'AccelerometerData')
    destination_path = os.path.join(SHARED_DRIVE_PATH, date_folder)
    transfer_mode = 'accelerometer_only'

    print(f"[File Transfer] AccelerometerData-only sync: {item_source} -> {item_dest}")

    transfer_id = None
    try:
        from utils.mongodb import create_transfer_record_in_mongodb
        transfer_id = create_transfer_record_in_mongodb({
            'date_folder': date_folder,
            'status': 'transferring',
            'connection_type': connection_type,
            'transfer_mode': transfer_mode,
            'transferred_path': item_dest,
            'transferred_items': ['AccelerometerData'],
        })
        if transfer_id:
            print(f"[File Transfer] Created transfer record in MongoDB (id: {transfer_id}, status: transferring, AccelerometerData-only)")
    except Exception as e:
        print(f"[File Transfer] Warning: Could not create transfer record in MongoDB: {e}")

    transfer_start_time = time.time()

    def _accel_transfer_finalize_mongo(result: dict):
        if transfer_id:
            try:
                from utils.mongodb import update_transfer_record_in_mongodb
                update_transfer_record_in_mongodb(transfer_id, result)
                st = 'success' if result.get('success') else 'error'
                print(f"[File Transfer] Updated transfer record in MongoDB (id: {transfer_id}, status: {st}, AccelerometerData-only)")
            except Exception as mongodb_error:
                print(f"[File Transfer] Warning: Could not update transfer record in MongoDB: {mongodb_error}")
                import traceback
                traceback.print_exc()
        else:
            try:
                from utils.status_manager import add_transfer_record
                add_transfer_record(result)
                print("[File Transfer] Transfer record saved to MongoDB (fallback)")
            except Exception as status_error:
                print(f"[File Transfer] Warning: Could not update status after transfer: {status_error}")
                import traceback
                traceback.print_exc()

    try:
        # Encrypt finished plain files first; only .gpg files are copied (issue #5)
        from utils.encryption import encrypt_day_folder
        encrypt_day_folder(os.path.join(BASE_RECORDINGS_DIR, date_folder))
        dir_ok, copied, skipped_cnt, failed, _ = copy_directory_incremental(
            item_source, item_dest, only_encrypted=True
        )
        transfer_end_time = time.time()
        transfer_time_seconds = transfer_end_time - transfer_start_time
        transfer_time_minutes = transfer_time_seconds / 60

        transferred_items = []
        failed_items = []
        if copied > 0:
            transferred_items.append('AccelerometerData')
        if failed > 0:
            failed_items.append('AccelerometerData')

        if failed_items:
            message = (
                f'AccelerometerData transfer partially failed: {failed} file(s) failed '
                f'({copied} copied, {skipped_cnt} up-to-date)'
            )
            result = {
                'success': False,
                'message': message,
                'transferred_path': destination_path,
                'transferred_items': transferred_items,
                'failed_items': failed_items,
                'connection_type': connection_type,
                'transfer_mode': transfer_mode,
                'files_copied': copied,
                'files_already_exist': skipped_cnt,
                'transfer_time_seconds': transfer_time_seconds,
                'transfer_time_minutes': transfer_time_minutes,
            }
            print(f"[File Transfer] AccelerometerData-only sync finished in {transfer_time_seconds:.2f}s ({transfer_time_minutes:.2f} min)")
            _accel_transfer_finalize_mongo(result)
            return {
                'success': False,
                'skipped': False,
                'files_copied': copied,
                'files_already_exist': skipped_cnt,
                'files_failed': failed,
                'message': message,
                'transfer_time_seconds': transfer_time_seconds,
            }

        message = 'AccelerometerData: '
        if copied > 0:
            message += f'{copied} new/modified file(s)'
        if skipped_cnt > 0:
            if copied > 0:
                message += ', '
            message += f'{skipped_cnt} already up-to-date'
        if not copied and not skipped_cnt:
            message += 'no files to copy'

        ok = dir_ok and failed == 0
        result = {
            'success': ok,
            'message': message,
            'transferred_path': destination_path,
            'transferred_items': transferred_items,
            'transferred_files': [item_source],
            'connection_type': connection_type,
            'transfer_mode': transfer_mode,
            'files_copied': copied,
            'files_already_exist': skipped_cnt,
            'transfer_time_seconds': transfer_time_seconds,
            'transfer_time_minutes': transfer_time_minutes,
        }
        print(f"[File Transfer] AccelerometerData-only sync completed in {transfer_time_seconds:.2f}s ({transfer_time_minutes:.2f} min)")
        _accel_transfer_finalize_mongo(result)
        return {
            'success': ok,
            'skipped': False,
            'files_copied': copied,
            'files_already_exist': skipped_cnt,
            'files_failed': failed,
            'message': message,
            'transfer_time_seconds': transfer_time_seconds,
        }
    except Exception as e:
        transfer_end_time = time.time()
        transfer_time_seconds = transfer_end_time - transfer_start_time
        transfer_time_minutes = transfer_time_seconds / 60
        print(f"[File Transfer] AccelerometerData-only sync error: {e}")
        result = {
            'success': False,
            'message': f'AccelerometerData transfer error: {str(e)}',
            'transferred_path': destination_path,
            'connection_type': connection_type,
            'transfer_time_seconds': transfer_time_seconds,
            'transfer_time_minutes': transfer_time_minutes,
            'transferred_items': [],
            'failed_items': ['AccelerometerData'],
            'files_copied': 0,
            'files_already_exist': 0,
        }
        _accel_transfer_finalize_mongo(result)
        return {'success': False, 'skipped': False, 'message': str(e)}


def auto_transfer_after_recording(date_folder=None, output_file=None, transfer_items=None):
    """
    Automatically transfer recordings after completion.
    This is meant to be called after recording and AI processing are done.
    
    If date_folder is not provided, it will try to extract it from output_file path.
    If that fails, it will use today's date (which may be incorrect if crossing midnight).
    
    Args:
        date_folder: Date folder to transfer. If None, will try to extract from output_file.
        output_file: Optional path to output file to extract date folder from.
        transfer_items: Optional list of items to transfer. If None, transfers all items.
    
    Returns:
        dict with transfer result
    """
    if is_inference_only():
        # Inference-only storage mode (issue #4): recordings are deleted once their inference is
        # in MongoDB and nothing is sent to the shared drive
        print("[File Transfer] Inference-only storage mode: auto-transfer skipped")
        return {'success': True, 'skipped': True, 'message': 'Inference-only storage mode: no transfer'}
    if not SHARED_DRIVE_PATH:
        print("[File Transfer] Auto-transfer disabled (no shared drive configured)")
        return {'success': False, 'message': 'Auto-transfer not configured'}
    
    # If date_folder not provided, try to extract from output_file
    if not date_folder and output_file:
        date_folder = _extract_date_folder_from_path(output_file)
        if date_folder:
            print(f"[File Transfer] Extracted date folder '{date_folder}' from output file: {output_file}")
        else:
            print(f"[File Transfer] Warning: Could not extract date folder from output file: {output_file}")
    
    # If still no date_folder, use today's date (may be incorrect if crossing midnight)
    if not date_folder:
        date_folder = get_date_folder()
        print(f"[File Transfer] Warning: Using current date folder '{date_folder}' (may be incorrect if crossing midnight)")
    
    normalized_items = tuple(sorted(transfer_items)) if transfer_items else ('__ALL__',)
    transfer_key = (date_folder, normalized_items)

    with _active_auto_transfer_lock:
        if transfer_key in _active_auto_transfer_keys:
            print(f"[File Transfer] Skipping duplicate auto-transfer already in progress for {date_folder}, items={list(normalized_items)}")
            return {
                'success': True,
                'skipped': True,
                'message': f'Auto-transfer already in progress for {date_folder}'
            }
        _active_auto_transfer_keys.add(transfer_key)

    print(f"[File Transfer] Starting auto-transfer for {date_folder}")
    try:
        result = transfer_date_folder_to_shared_drive(date_folder, transfer_items=transfer_items)
    finally:
        with _active_auto_transfer_lock:
            _active_auto_transfer_keys.discard(transfer_key)
    
    if result['success']:
        transfer_time = result.get('transfer_time_seconds')
        if transfer_time is not None:
            print(f"[File Transfer] [OK] Auto-transfer completed successfully in {transfer_time:.2f} seconds ({transfer_time/60:.2f} minutes)")
        else:
            print(f"[File Transfer] [OK] Auto-transfer completed successfully")
    else:
        transfer_time = result.get('transfer_time_seconds')
        if transfer_time is not None:
            print(f"[File Transfer] [FAIL] Auto-transfer failed after {transfer_time:.2f} seconds: {result['message']}")
        else:
            print(f"[File Transfer] [FAIL] Auto-transfer failed: {result['message']}")
    
    return result


def calculate_file_hash(file_path, chunk_size=8192):
    """
    Calculate MD5 hash of a file for content comparison.
    
    Args:
        file_path: Path to the file
        chunk_size: Size of chunks to read at a time
    
    Returns:
        MD5 hash as hex string, or None if file cannot be read
    """
    try:
        hash_md5 = hashlib.md5()
        with open(file_path, 'rb') as f:
            while chunk := f.read(chunk_size):
                hash_md5.update(chunk)
        return hash_md5.hexdigest()
    except Exception as e:
        print(f"[Folder Comparison] Error calculating hash for {file_path}: {e}")
        return None


def get_folder_file_list(folder_path, skip_gz_files=False):
    """
    Get a list of all files in a folder recursively with their relative paths.
    
    Args:
        folder_path: Path to the folder
    
    Returns:
        Dictionary mapping relative paths to file info (size, mtime, hash)
    """
    file_list = {}
    
    if not os.path.exists(folder_path) or not os.path.isdir(folder_path):
        return file_list
    
    try:
        for root, dirs, files in os.walk(folder_path):
            for filename in files:
                file_path = os.path.join(root, filename)
                if skip_gz_files and filename.endswith('.gz'):
                    continue
                try:
                    # Get relative path from folder_path
                    rel_path = os.path.relpath(file_path, folder_path)
                    # Normalize path separators for cross-platform compatibility
                    rel_path = rel_path.replace('\\', '/')
                    
                    stat = os.stat(file_path)
                    file_list[rel_path] = {
                        'size': stat.st_size,
                        'mtime': stat.st_mtime
                    }
                except Exception as e:
                    print(f"[Folder Comparison] Error accessing file {file_path}: {e}")
                    continue
    except Exception as e:
        print(f"[Folder Comparison] Error walking folder {folder_path}: {e}")
    
    return file_list


def compare_folders_identical(local_folder, shared_folder):
    """
    Check that everything still in a local day folder is on the shared drive, so the local
    folder can be removed.

    Every local file must exist on the shared drive at the same relative path with the same
    size (and the same content hash, if verify_content_hash is on). Depth frames are covered by
    their segment's zip (.zip.gpg, or .zip in older recordings), matched by name as before; a
    segment with frames but no zip is not on the shared drive yet. Extra files on the shared
    drive, such as plain copies sent before all data was encrypted (issue #5), do not count
    against removal.

    Args:
        local_folder: Path to local folder
        shared_folder: Path to shared drive folder

    Returns:
        tuple: (is_identical: bool, message: str)
    """
    from utils.depth_frames import is_depth_frame

    print(f"[Folder Comparison] Comparing folders:")
    print(f"  Local: {local_folder}")
    print(f"  Shared: {shared_folder}")

    if not os.path.exists(local_folder):
        return False, f"Local folder does not exist: {local_folder}"
    if not os.path.exists(shared_folder):
        return False, f"Shared folder does not exist: {shared_folder}"
    if not os.path.isdir(local_folder):
        return False, f"Local path is not a directory: {local_folder}"
    if not os.path.isdir(shared_folder):
        return False, f"Shared path is not a directory: {shared_folder}"

    print("[Folder Comparison] Scanning local folder...")
    local_files = get_folder_file_list(local_folder)
    print(f"[Folder Comparison] Found {len(local_files)} files in local folder")
    print("[Folder Comparison] Scanning shared folder...")
    shared_files = get_folder_file_list(shared_folder)
    print(f"[Folder Comparison] Found {len(shared_files)} files in shared folder")

    def is_depth_archive(name):
        return name.endswith('.zip') or name.endswith('.zip.gpg')

    # Depth archives are matched by file name, as before
    shared_depth_archives = {
        os.path.basename(rel): info for rel, info in shared_files.items()
        if rel.startswith('Depth/') and is_depth_archive(rel)
    }

    missing = []
    size_mismatches = []
    to_hash = []
    segments_with_frames = set()
    local_archive_dirs = set()

    for rel_path, local_info in local_files.items():
        name = os.path.basename(rel_path)
        if rel_path.startswith('Depth/'):
            if is_depth_frame(name):
                segments_with_frames.add(os.path.dirname(rel_path))
                continue  # Covered by the segment's zip
            if is_depth_archive(name):
                local_archive_dirs.add(os.path.dirname(rel_path))
                shared_info = shared_depth_archives.get(name)
            else:
                shared_info = shared_files.get(rel_path)
        else:
            shared_info = shared_files.get(rel_path)

        if shared_info is None:
            missing.append(rel_path)
        elif shared_info['size'] != local_info['size']:
            size_mismatches.append(rel_path)
        elif not rel_path.startswith('Depth/'):
            to_hash.append(rel_path)

    unzipped_segments = sorted(segments_with_frames - local_archive_dirs)
    if unzipped_segments:
        return False, (f"{len(unzipped_segments)} depth segment(s) have frames but no zip yet: "
                       f"{', '.join(unzipped_segments[:5])}")
    if missing:
        return False, f"{len(missing)} file(s) missing in shared folder: {', '.join(missing[:5])}"
    if size_mismatches:
        return False, f"Size mismatch for {len(size_mismatches)} file(s): {', '.join(size_mismatches[:5])}"

    verify_hash = get_folder_cleanup_verify_content_hash()
    if not verify_hash:
        print("[Folder Comparison] Content hash verification disabled - using size comparison only")
        print("[Folder Comparison] Every local file is on the shared drive (based on names and sizes)")
        return True, "Folders are identical"

    skip_hash_threshold_mb = get_folder_cleanup_skip_hash_for_files_larger_mb()
    skip_hash_threshold_bytes = skip_hash_threshold_mb * 1024 * 1024 if skip_hash_threshold_mb > 0 else 0
    print("[Folder Comparison] Comparing file contents (calculating hashes) for non-Depth files...")
    if skip_hash_threshold_bytes > 0:
        print(f"[Folder Comparison] Skipping hash for files larger than {skip_hash_threshold_mb} MB")

    hash_mismatches = []
    files_hashed = 0
    files_skipped = 0
    for idx, rel_path in enumerate(to_hash, 1):
        if idx % 50 == 0 or idx == len(to_hash):
            print(f"[Folder Comparison] Progress: {idx}/{len(to_hash)} files checked ({files_hashed} hashed, {files_skipped} skipped)")
        if skip_hash_threshold_bytes > 0 and local_files[rel_path]['size'] > skip_hash_threshold_bytes:
            files_skipped += 1
            continue
        local_hash = calculate_file_hash(os.path.join(local_folder, rel_path))
        shared_hash = calculate_file_hash(os.path.join(shared_folder, rel_path))
        files_hashed += 1
        if local_hash is None or shared_hash is None:
            return False, f"Error calculating hash for {rel_path}"
        if local_hash != shared_hash:
            hash_mismatches.append(rel_path)

    if hash_mismatches:
        return False, f"Content mismatch for {len(hash_mismatches)} file(s): {', '.join(hash_mismatches[:5])}"

    print(f"[Folder Comparison] Every local file is on the shared drive (hashed {files_hashed}, skipped {files_skipped} large files)")
    return True, "Folders are identical"


def _get_identical_tracking_file():
    """Get path to the file that tracks when folders become identical"""
    return os.path.join(BASE_RECORDINGS_DIR, ".folder_cleanup_tracking.json")


def _load_identical_tracking():
    """Load tracking data for when folders became identical"""
    tracking_file = _get_identical_tracking_file()
    if not os.path.exists(tracking_file):
        return {}
    
    try:
        with open(tracking_file, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception as e:
        print(f"[Folder Cleanup] Error loading tracking file: {e}")
        return {}


def _save_identical_tracking(tracking_data):
    """Save tracking data for when folders became identical"""
    tracking_file = _get_identical_tracking_file()
    try:
        with open(tracking_file, 'w', encoding='utf-8') as f:
            json.dump(tracking_data, f, indent=2)
    except Exception as e:
        print(f"[Folder Cleanup] Error saving tracking file: {e}")


def _update_identical_tracking(date_folder, is_identical):
    """Update tracking data when folders are checked"""
    tracking = _load_identical_tracking()
    
    if is_identical:
        # If folders are identical, record the current time
        if date_folder not in tracking:
            tracking[date_folder] = {
                'first_identical_at': datetime.now().isoformat(),
                'last_checked_at': datetime.now().isoformat()
            }
            print(f"[Folder Cleanup] Folders are identical - tracking start time for {date_folder}")
        else:
            # Update last checked time
            tracking[date_folder]['last_checked_at'] = datetime.now().isoformat()
    else:
        # If folders are not identical, remove from tracking (reset the timer)
        if date_folder in tracking:
            print(f"[Folder Cleanup] Folders no longer identical - resetting tracking for {date_folder}")
            del tracking[date_folder]
    
    _save_identical_tracking(tracking)
    return tracking.get(date_folder)


def _should_remove_folder(date_folder):
    """Check if enough time has passed since folders became identical to allow removal"""
    removal_delay_seconds = get_folder_cleanup_removal_delay_seconds()
    tracking = _load_identical_tracking()
    
    if date_folder not in tracking:
        return False, "Folders not yet marked as identical"
    
    # If removal_delay_seconds is 0, remove immediately when folders are identical
    if removal_delay_seconds == 0:
        return True, "Removal delay is 0 - removing immediately"
    
    try:
        first_identical_at = datetime.fromisoformat(tracking[date_folder]['first_identical_at'])
        seconds_since_identical = (datetime.now() - first_identical_at).total_seconds()
        
        if seconds_since_identical >= removal_delay_seconds:
            return True, f"Folders have been identical for {seconds_since_identical:.1f} seconds (threshold: {removal_delay_seconds} seconds)"
        else:
            return False, f"Folders identical for {seconds_since_identical:.1f} seconds, waiting for {removal_delay_seconds} seconds threshold"
    except Exception as e:
        print(f"[Folder Cleanup] Error checking removal eligibility: {e}")
        return False, f"Error checking removal eligibility: {e}"


def _get_all_date_folders(max_days=None):
    """
    Get date folders in the base recordings directory.
    Date folders match the pattern MM-DD-YYYY.
    Only returns folders from the last N days based on max_days_to_check setting.

    Args:
        max_days: Only return folders from the last N days. None uses the max_days_to_check
                  setting; 0 returns all folders.

    Returns:
        List of date folder names (e.g., ['11-17-2025', '11-18-2025'])
    """
    import re
    date_folders = []

    if not os.path.exists(BASE_RECORDINGS_DIR):
        return date_folders

    try:
        # Pattern to match MM-DD-YYYY format
        date_pattern = re.compile(r'^\d{2}-\d{2}-\d{4}$')

        # Get max days to check setting
        if max_days is None:
            max_days = get_folder_cleanup_max_days_to_check()
        
        # Calculate cutoff date if max_days is set (> 0)
        cutoff_date = None
        if max_days > 0:
            cutoff_date = datetime.now() - timedelta(days=max_days)
        
        for item in os.listdir(BASE_RECORDINGS_DIR):
            item_path = os.path.join(BASE_RECORDINGS_DIR, item)
            # Check if it's a directory and matches the date pattern
            if os.path.isdir(item_path) and date_pattern.match(item):
                # If max_days is set, filter by date
                if cutoff_date is not None:
                    try:
                        # Parse date from folder name (MM-DD-YYYY)
                        folder_date = datetime.strptime(item, '%m-%d-%Y')
                        # Only include folders from the last N days
                        if folder_date < cutoff_date:
                            continue
                    except ValueError:
                        # If date parsing fails, skip this folder
                        continue
                
                date_folders.append(item)
        
        # Sort by date (oldest first)
        date_folders.sort()
        return date_folders
    except Exception as e:
        print(f"[Folder Cleanup] Error getting date folders: {e}")
        return []


def check_and_remove_identical_folder(date_folder):
    """
    Check if local and shared folders for a date are identical, and remove local folder if so.
    Uses configurable removal delay to wait before removing.
    
    Args:
        date_folder: Date folder name (e.g., '11-17-2025')
    
    Returns:
        dict with 'success', 'message', 'removed' keys
    """
    if is_inference_only():
        # Inference-only storage mode (issue #4): recordings are deleted once their inference is
        # in MongoDB and nothing is sent to the shared drive
        print("[File Transfer] Inference-only storage mode: shared-drive folder comparison skipped")
        return {
            'success': True,
            'message': 'Inference-only storage mode: recordings are deleted once their inference is in MongoDB',
            'removed': False
        }
    if not SHARED_DRIVE_PATH:
        result = {
            'success': False,
            'message': 'Shared drive path not configured',
            'removed': False
        }
        # Update status in MongoDB (no local JSON file)
        try:
            from utils.status_manager import add_folder_removal_record
            add_folder_removal_record(date_folder, result)
        except Exception as status_error:
            print(f"[Folder Cleanup] Warning: Could not update status: {status_error}")
        return result
    
    if not is_shared_drive_accessible(SHARED_DRIVE_PATH):
        result = {
            'success': False,
            'message': f'Shared drive not accessible: {SHARED_DRIVE_PATH}',
            'removed': False
        }
        # Update status in MongoDB (no local JSON file)
        try:
            from utils.status_manager import add_folder_removal_record
            add_folder_removal_record(date_folder, result)
        except Exception as status_error:
            print(f"[Folder Cleanup] Warning: Could not update status: {status_error}")
        return result
    
    local_folder = os.path.join(BASE_RECORDINGS_DIR, date_folder)
    shared_folder = os.path.join(SHARED_DRIVE_PATH, date_folder)
    
    print(f"\n[Folder Cleanup] Checking folder: {date_folder}")
    print(f"  Local: {local_folder}")
    print(f"  Shared: {shared_folder}")
    
    # Load identical tracking for this folder
    tracking = _load_identical_tracking()
    is_identical = False
    message = "N/A"
    if date_folder in tracking:
        print(f"[Folder Cleanup] {date_folder} is present in tracking file. Ready to remove.")
        is_identical = True
        message = "Folders are identical (already tracked)"
    else:
        print(f"[Folder Cleanup] {date_folder} NOT found in tracking file. Checking if folders are identical...")
        # Compare folders
        is_identical, message = compare_folders_identical(local_folder, shared_folder)
    
    # Update tracking
    _update_identical_tracking(date_folder, is_identical)
    
    if not is_identical:
        result = {
            'success': True,
            'message': f'Folders are not identical: {message}',
            'removed': False
        }
        # Update status in MongoDB (even if not removed, no local JSON file)
        print(f"[Folder Cleanup] Folders NOT identical - updating status in MongoDB...")
        try:
            from utils.status_manager import add_folder_removal_record
            add_folder_removal_record(date_folder, result)
            print(f"[Folder Cleanup] Status updated successfully in MongoDB (folders NOT identical)")
        except Exception as status_error:
            print(f"[Folder Cleanup] ERROR updating status: {status_error}")
            import traceback
            traceback.print_exc()
        return result
    
    # Folders are identical, check if enough time has passed
    should_remove, removal_message = _should_remove_folder(date_folder)
    
    if not should_remove:
        result = {
            'success': True,
            'message': f'Folders are identical, but {removal_message}',
            'removed': False
        }
        # Update status in MongoDB (even if not removed yet, no local JSON file)
        print(f"[Folder Cleanup] Folders identical but not removing yet - updating status in MongoDB...")
        try:
            from utils.status_manager import add_folder_removal_record
            add_folder_removal_record(date_folder, result)
            print(f"[Folder Cleanup] Status updated successfully in MongoDB (waiting to remove)")
        except Exception as status_error:
            print(f"[Folder Cleanup] ERROR updating status: {status_error}")
            import traceback
            traceback.print_exc()
        return result
    
    # Enough time has passed, remove local folder
    print(f"[Folder Cleanup] {removal_message}. Removing local folder: {local_folder}")
    try:
        shutil.rmtree(local_folder)
        print(f"[Folder Cleanup] Successfully removed local folder: {local_folder}")
        
        # Remove from tracking after successful deletion
        tracking = _load_identical_tracking()
        if date_folder in tracking:
            del tracking[date_folder]
            _save_identical_tracking(tracking)
        
        result = {
            'success': True,
            'message': f'Successfully removed identical local folder: {date_folder}',
            'removed': True
        }
        
        # Update status in MongoDB immediately (no local JSON file)
        print(f"[Folder Cleanup] Folder removed successfully - updating status in MongoDB...")
        try:
            from utils.status_manager import add_folder_removal_record
            add_folder_removal_record(date_folder, result)
            print(f"[Folder Cleanup] Status updated successfully in MongoDB (folder removed)")
        except Exception as status_error:
            print(f"[Folder Cleanup] ERROR updating status after removal: {status_error}")
            import traceback
            traceback.print_exc()
        
        return result
    except Exception as e:
        error_msg = f'Error removing local folder: {e}'
        print(f"[Folder Cleanup] {error_msg}")
        result = {
            'success': False,
            'message': error_msg,
            'removed': False
        }
        
        # Update status in MongoDB immediately (no local JSON file)
        print(f"[Folder Cleanup] Folder removal failed - updating status in MongoDB...")
        try:
            from utils.status_manager import add_folder_removal_record
            add_folder_removal_record(date_folder, result)
            print(f"[Folder Cleanup] Status updated successfully in MongoDB (removal failed)")
        except Exception as status_error:
            print(f"[Folder Cleanup] ERROR updating status after removal failure: {status_error}")
            import traceback
            traceback.print_exc()
        
        return result


# Global scheduler thread
_cleanup_scheduler_thread = None
_cleanup_scheduler_running = False
_last_cleanup_run_time = None  # Track when the last cleanup actually ran


def _parse_time_string(time_str):
    """Parse time string in HH:MM format and return (hour, minute)"""
    try:
        parts = time_str.split(':')
        if len(parts) != 2:
            raise ValueError("Time must be in HH:MM format")
        hour = int(parts[0])
        minute = int(parts[1])
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError("Hour must be 0-23, minute must be 0-59")
        return hour, minute
    except Exception as e:
        print(f"[Folder Cleanup Scheduler] Invalid time format '{time_str}': {e}. Using midnight (00:00)")
        return 0, 0


def _calculate_seconds_until_check_time():
    """Calculate seconds until next scheduled check time"""
    global _last_cleanup_run_time
    
    now = datetime.now()
    check_time_str = get_folder_cleanup_check_time()
    frequency_minutes = get_folder_cleanup_frequency_minutes()
    check_hour, check_minute = _parse_time_string(check_time_str)
    
    # If we've already run a cleanup, schedule the next one based on frequency
    if _last_cleanup_run_time is not None:
        # Calculate next run time based on last run + frequency
        next_run_time = _last_cleanup_run_time + timedelta(minutes=frequency_minutes)
        seconds_until = (next_run_time - now).total_seconds()
        
        # Ensure we don't return a negative value (shouldn't happen, but safety check)
        if seconds_until < 0:
            # If somehow we're past the next scheduled time, schedule for the next interval
            while next_run_time <= now:
                next_run_time += timedelta(minutes=frequency_minutes)
            seconds_until = (next_run_time - now).total_seconds()
        
        return seconds_until, next_run_time
    
    # First run: calculate target time based on check_time setting
    target_today = now.replace(hour=check_hour, minute=check_minute, second=0, microsecond=0)
    
    # Grace period: if we're within 5 minutes past the check time, run immediately (return 0)
    # This handles cases where the scheduler wakes up slightly after the scheduled time
    grace_period_seconds = 300  # 5 minutes
    time_since_target = (now - target_today).total_seconds()
    
    if 0 <= time_since_target <= grace_period_seconds:
        # We're within the grace period - run immediately
        return 0, target_today
    elif target_today <= now:
        # Target time has passed (beyond grace period), schedule for tomorrow
        target_time = target_today + timedelta(days=1)
    else:
        # Target time is in the future today
        target_time = target_today
    
    seconds_until = (target_time - now).total_seconds()
    return seconds_until, target_time


def _cleanup_scheduler_worker():
    """Worker function that runs the cleanup check at configured time and frequency"""
    global _cleanup_scheduler_running
    
    while _cleanup_scheduler_running:
        try:
            # Get configuration
            frequency_minutes = get_folder_cleanup_frequency_minutes()
            check_time_str = get_folder_cleanup_check_time()
            
            # Calculate seconds until next check time
            seconds_until, target_time = _calculate_seconds_until_check_time()
            minutes_until = seconds_until / 60
            hours_until = seconds_until / 3600
            
            max_days = get_folder_cleanup_max_days_to_check()
            print(f"[Folder Cleanup Scheduler] Next check scheduled in {minutes_until:.1f} minutes ({hours_until:.1f} hours) at {check_time_str}")
            print(f"[Folder Cleanup Scheduler] Will check date folders in: {BASE_RECORDINGS_DIR}")
            if max_days > 0:
                print(f"[Folder Cleanup Scheduler] Only checking folders from the last {max_days} day(s) (to improve speed)")
            else:
                print(f"[Folder Cleanup Scheduler] Checking all date folders (max_days_to_check is 0)")
            print(f"[Folder Cleanup Scheduler] Check frequency: every {frequency_minutes} minutes ({frequency_minutes/60:.1f} hours)")
            
            # Wait until scheduled time
            time.sleep(seconds_until)
            
            if not _cleanup_scheduler_running:
                break
            
            # Run the cleanup check for all date folders
            print("\n" + "=" * 60)
            current_run_time = datetime.now()
            print(f"[Folder Cleanup Scheduler] Running scheduled cleanup check at {current_run_time.strftime('%Y-%m-%d %H:%M:%S')}")
            print("=" * 60)
            
            # Update last run time before running cleanup
            global _last_cleanup_run_time
            _last_cleanup_run_time = current_run_time
            
            # Get all date folders
            date_folders = _get_all_date_folders()
            
            if not date_folders:
                print("[Folder Cleanup Scheduler] No date folders found in base directory")
            else:
                print(f"[Folder Cleanup Scheduler] Found {len(date_folders)} date folder(s) to check")
                
                removed_count = 0
                checked_count = 0
                
                for date_folder in date_folders:
                    # skip today's folder
                    if date_folder == datetime.now().strftime('%m-%d-%Y'):
                        continue
                    print(f"\n[Folder Cleanup Scheduler] Checking folder: {date_folder}")
                    result = check_and_remove_identical_folder(date_folder)
                    checked_count += 1
                    
                    if result['removed']:
                        removed_count += 1
                        print(f"[Folder Cleanup Scheduler] Successfully removed local folder: {date_folder}")
                        # Status is already updated in check_and_remove_identical_folder
                    else:
                        print(f"[Folder Cleanup Scheduler] {date_folder}: {result['message']}")
                
                print(f"\n[Folder Cleanup Scheduler] Summary: Checked {checked_count} folder(s), removed {removed_count} folder(s)")
            
            print("=" * 60 + "\n")
            
            # The loop will recalculate the next scheduled time based on check_time and frequency
            # No need to sleep here - the recalculation at the start of the loop will handle the timing
            
        except Exception as e:
            print(f"[Folder Cleanup Scheduler] Error in scheduler: {e}")
            import traceback
            traceback.print_exc()
            # Wait 1 hour before retrying on error
            if _cleanup_scheduler_running:
                time.sleep(3600)


def start_cleanup_scheduler():
    """
    Start the cleanup scheduler that checks folders at configured time and frequency.
    Uses settings from settings.json for configuration.
    """
    global _cleanup_scheduler_thread, _cleanup_scheduler_running, _last_cleanup_run_time
    
    if _cleanup_scheduler_running:
        print("[Folder Cleanup Scheduler] Scheduler is already running")
        return
    
    # Check if enabled
    if not get_folder_cleanup_enabled():
        print("[Folder Cleanup Scheduler] Folder cleanup is disabled in settings")
        return
    
    if not SHARED_DRIVE_PATH:
        print("[Folder Cleanup Scheduler] Shared drive not configured, scheduler not started")
        return
    
    # Get configuration
    frequency_minutes = get_folder_cleanup_frequency_minutes()
    check_time = get_folder_cleanup_check_time()
    removal_delay_seconds = get_folder_cleanup_removal_delay_seconds()
    max_days = get_folder_cleanup_max_days_to_check()
    
    # Reset last run time so the first run uses check_time setting
    _last_cleanup_run_time = None
    _cleanup_scheduler_running = True
    _cleanup_scheduler_thread = threading.Thread(
        target=_cleanup_scheduler_worker,
        daemon=True,
        name="FolderCleanupScheduler"
    )
    _cleanup_scheduler_thread.start()
    print(f"[Folder Cleanup Scheduler] Started")
    print(f"  Base directory: {BASE_RECORDINGS_DIR}")
    if max_days > 0:
        print(f"  Will check date folders from the last {max_days} day(s) (MM-DD-YYYY format)")
    else:
        print(f"  Will check all date folders (MM-DD-YYYY format)")
    print(f"  Check time: {check_time}")
    print(f"  Frequency: every {frequency_minutes} minutes ({frequency_minutes/60:.1f} hours)")
    print(f"  Removal delay: {removal_delay_seconds} seconds after folders become identical")


def stop_cleanup_scheduler():
    """Stop the cleanup scheduler"""
    global _cleanup_scheduler_running, _last_cleanup_run_time
    
    if not _cleanup_scheduler_running:
        return
    
    _cleanup_scheduler_running = False
    _last_cleanup_run_time = None  # Reset last run time when stopping
    print("[Folder Cleanup Scheduler] Stopped")


# Global retry transfer scheduler thread
_retry_transfer_scheduler_thread = None
_retry_transfer_scheduler_running = False
_last_retry_transfer_run_time = None  # Track when the last retry transfer actually ran


def _has_missing_files_in_date_folder(date_folder):
    """
    Check if a date folder has files that haven't been transferred to shared drive.
    Compares local folder structure with shared folder structure.
    
    Args:
        date_folder: Date folder name (e.g., '11-17-2025')
    
    Returns:
        bool: True if there are missing files, False otherwise
    """
    local_folder = os.path.join(BASE_RECORDINGS_DIR, date_folder)
    shared_folder = os.path.join(SHARED_DRIVE_PATH, date_folder)
    
    # Check if local folder exists
    if not os.path.exists(local_folder) or not os.path.isdir(local_folder):
        return False
    
    # Check if shared folder exists - if not, definitely has missing files
    if not os.path.exists(shared_folder) or not os.path.isdir(shared_folder):
        return True
    
    # Compare folder structures to see if they're identical
    is_identical, message = compare_folders_identical(local_folder, shared_folder)
    
    # If not identical, there are missing files
    return not is_identical


# The nightly retry and the Ethernet watcher both send missing date folders; never run two at once
_send_missing_lock = threading.Lock()


def _transfer_all_date_folders_with_missing_files():
    """
    Transfer all date folders that have missing files, however old.
    Only transfers when ethernet is connected, and only one run at a time.

    Returns:
        dict with summary of transfers
    """
    if is_inference_only():
        # Inference-only storage mode (issue #4): recordings are deleted once their inference is
        # in MongoDB and nothing is sent to the shared drive
        print("[File Transfer] Inference-only storage mode: sending missing day folders skipped")
        return {
            'success': True,
            'message': 'Inference-only storage mode: nothing is sent to the shared drive',
            'transferred_count': 0,
            'skipped_count': 0
        }
    if not _send_missing_lock.acquire(blocking=False):
        return {
            'success': False,
            'message': 'Another transfer of missing date folders is already running',
            'transferred_count': 0,
            'skipped_count': 0
        }
    try:
        return _send_missing_date_folders()
    finally:
        _send_missing_lock.release()


def _send_missing_date_folders():
    """Body of _transfer_all_date_folders_with_missing_files (call that instead, for the lock)"""
    # Check if ethernet is connected
    connection_type = get_connection_type()
    connection_type_lower = connection_type.lower() if connection_type else ""
    
    if 'ethernet' not in connection_type_lower:
        return {
            'success': False,
            'message': f'Ethernet not connected (current: {connection_type}). Skipping retry transfer.',
            'transferred_count': 0,
            'skipped_count': 0
        }
    
    # Check if shared drive is accessible
    if not is_shared_drive_accessible(SHARED_DRIVE_PATH):
        return {
            'success': False,
            'message': f'Shared drive not accessible: {SHARED_DRIVE_PATH}',
            'transferred_count': 0,
            'skipped_count': 0
        }
    
    # Get all date folders, not just the last max_days_to_check days, so older recordings
    # that never had an Ethernet connection are still sent
    date_folders = _get_all_date_folders(max_days=0)

    if not date_folders:
        return {
            'success': True,
            'message': 'No date folders found',
            'transferred_count': 0,
            'skipped_count': 0
        }
    
    print(f"[Retry Transfer Scheduler] Checking {len(date_folders)} date folder(s) for missing files...")
    
    transferred_count = 0
    skipped_count = 0
    failed_count = 0
    
    for date_folder in date_folders:
        print(f"\n[Retry Transfer Scheduler] Checking folder: {date_folder}")
        
        # Check if folder has missing files
        has_missing = _has_missing_files_in_date_folder(date_folder)
        
        if not has_missing:
            print(f"[Retry Transfer Scheduler] Folder {date_folder} is complete - skipping")
            skipped_count += 1
            continue
        
        # Transfer the folder
        print(f"[Retry Transfer Scheduler] Folder {date_folder} has missing files - transferring...")
        result = transfer_date_folder_to_shared_drive(date_folder, force_full=True)
        
        if result['success']:
            transferred_count += 1
            files_copied = result.get('files_copied', 0)
            files_exist = result.get('files_already_exist', 0)
            print(f"[Retry Transfer Scheduler] Successfully transferred {date_folder}: {files_copied} new/modified files, {files_exist} already up-to-date")
        else:
            failed_count += 1
            print(f"[Retry Transfer Scheduler] Failed to transfer {date_folder}: {result['message']}")
    
    message = f"Transferred {transferred_count} folder(s), skipped {skipped_count} folder(s)"
    if failed_count > 0:
        message += f", failed {failed_count} folder(s)"
    
    return {
        'success': failed_count == 0,
        'message': message,
        'transferred_count': transferred_count,
        'skipped_count': skipped_count,
        'failed_count': failed_count
    }


def _calculate_seconds_until_retry_time():
    """
    Calculate seconds until retry transfer time (direct time setting from config).
    
    Returns:
        tuple: (seconds_until, target_time)
    """
    global _last_retry_transfer_run_time
    
    now = datetime.now()
    retry_time_str = get_folder_cleanup_retry_transfer_time()
    frequency_minutes = get_folder_cleanup_frequency_minutes()
    retry_hour, retry_minute = _parse_time_string(retry_time_str)
    
    # If we've already run a retry transfer, schedule the next one based on frequency
    if _last_retry_transfer_run_time is not None:
        # Calculate next run time based on last run + frequency
        next_run_time = _last_retry_transfer_run_time + timedelta(minutes=frequency_minutes)
        seconds_until = (next_run_time - now).total_seconds()
        
        # Ensure we don't return a negative value (shouldn't happen, but safety check)
        if seconds_until < 0:
            # If somehow we're past the next scheduled time, schedule for the next interval
            while next_run_time <= now:
                next_run_time += timedelta(minutes=frequency_minutes)
            seconds_until = (next_run_time - now).total_seconds()
        
        return seconds_until, next_run_time
    
    # First run: calculate target time based on retry_transfer_time setting
    retry_time_today = now.replace(hour=retry_hour, minute=retry_minute, second=0, microsecond=0)
    
    # Determine the next retry time
    if retry_time_today <= now:
        # Retry time today has passed, use tomorrow
        target_time = retry_time_today + timedelta(days=1)
    else:
        # Retry time today hasn't passed yet
        target_time = retry_time_today
    
    seconds_until = (target_time - now).total_seconds()
    return seconds_until, target_time


def _retry_transfer_scheduler_worker():
    """Worker function that runs the retry transfer at configured time"""
    global _retry_transfer_scheduler_running, _last_retry_transfer_run_time
    
    while _retry_transfer_scheduler_running:
        try:
            # Get configuration
            retry_time_str = get_folder_cleanup_retry_transfer_time()
            frequency_minutes = get_folder_cleanup_frequency_minutes()
            
            # Calculate seconds until retry time
            seconds_until, target_time = _calculate_seconds_until_retry_time()
            minutes_until = seconds_until / 60
            hours_until = seconds_until / 3600
            
            target_time_str = target_time.strftime('%H:%M')
            
            max_days = get_folder_cleanup_max_days_to_check()
            print(f"[Retry Transfer Scheduler] Next retry transfer scheduled in {minutes_until:.1f} minutes ({hours_until:.1f} hours) at {target_time_str}")
            print(f"[Retry Transfer Scheduler] (Configured retry transfer time: {retry_time_str})")
            print(f"[Retry Transfer Scheduler] Will check date folders in: {BASE_RECORDINGS_DIR}")
            if max_days > 0:
                print(f"[Retry Transfer Scheduler] Only checking folders from the last {max_days} day(s) (to improve speed)")
            else:
                print(f"[Retry Transfer Scheduler] Checking all date folders (max_days_to_check is 0)")
            print(f"[Retry Transfer Scheduler] Runs every {frequency_minutes} minutes ({frequency_minutes/60:.1f} hours) - same frequency as cleanup scheduler")
            
            # Wait until scheduled time
            # Ensure we have a valid positive time to wait
            if seconds_until < 0:
                print(f"[Retry Transfer Scheduler] Warning: calculated negative wait time (seconds_until={seconds_until:.1f}). Recalculating for next scheduled time.")
                # Recalculate - this should not happen with the new logic, but handle it gracefully
                seconds_until, target_time = _calculate_seconds_until_retry_time()
                if seconds_until < 0:
                    # Still negative - wait a minimum of 1 minute before retrying
                    print(f"[Retry Transfer Scheduler] Still negative after recalculation. Waiting 1 minute before retry.")
                    time.sleep(60)
                    continue
            
            # Sleep until scheduled time (even if 0, this is fine - it just runs immediately)
            time.sleep(seconds_until)
            
            if not _retry_transfer_scheduler_running:
                break
            
            # Check if ethernet is connected before running
            connection_type = get_connection_type()
            connection_type_lower = connection_type.lower() if connection_type else ""
            
            if 'ethernet' not in connection_type_lower:
                print(f"\n[Retry Transfer Scheduler] Skipping retry transfer - Ethernet not connected (current: {connection_type})")
                print(f"[Retry Transfer Scheduler] Will retry at next scheduled time")
                # Update last run time even when skipping, so next calculation uses frequency interval
                # This prevents infinite loops when we're in grace period but ethernet is not connected
                _last_retry_transfer_run_time = datetime.now()
                # The loop will recalculate the next scheduled time - no need to sleep here
                continue
            
            # Run the retry transfer for all date folders
            print("\n" + "=" * 60)
            current_run_time = datetime.now()
            print(f"[Retry Transfer Scheduler] Running scheduled retry transfer at {current_run_time.strftime('%Y-%m-%d %H:%M:%S')}")
            print(f"[Retry Transfer Scheduler] Connection type: {connection_type}")
            print("=" * 60)
            
            # Update last run time before running transfer
            _last_retry_transfer_run_time = current_run_time
            
            result = _transfer_all_date_folders_with_missing_files()
            
            print(f"\n[Retry Transfer Scheduler] Summary: {result['message']}")
            print("=" * 60 + "\n")
            
            # The loop will recalculate the next scheduled time based on check_time and frequency
            # No need to sleep here - the recalculation at the start of the loop will handle the timing
            
        except Exception as e:
            print(f"[Retry Transfer Scheduler] Error in scheduler: {e}")
            import traceback
            traceback.print_exc()
            # Wait 1 hour before retrying on error
            if _retry_transfer_scheduler_running:
                time.sleep(3600)


def start_retry_transfer_scheduler():
    """
    Start the retry transfer scheduler that transfers missing files at configured time.
    Only runs when ethernet is connected.
    Uses settings from settings.json for configuration.
    """
    global _retry_transfer_scheduler_thread, _retry_transfer_scheduler_running, _last_retry_transfer_run_time
    
    if _retry_transfer_scheduler_running:
        print("[Retry Transfer Scheduler] Scheduler is already running")
        return
    
    # Check if folder cleanup is enabled (retry transfer depends on cleanup settings)
    if not get_folder_cleanup_enabled():
        print("[Retry Transfer Scheduler] Folder cleanup is disabled in settings - retry transfer scheduler not started")
        return
    
    if not SHARED_DRIVE_PATH:
        print("[Retry Transfer Scheduler] Shared drive not configured, scheduler not started")
        return
    
    # Get configuration
    retry_time_str = get_folder_cleanup_retry_transfer_time()
    frequency_minutes = get_folder_cleanup_frequency_minutes()

    # Reset last run time so the first run uses retry_transfer_time setting
    _last_retry_transfer_run_time = None
    _retry_transfer_scheduler_running = True
    _retry_transfer_scheduler_thread = threading.Thread(
        target=_retry_transfer_scheduler_worker,
        daemon=True,
        name="RetryTransferScheduler"
    )
    _retry_transfer_scheduler_thread.start()
    print(f"[Retry Transfer Scheduler] Started")
    print(f"  Base directory: {BASE_RECORDINGS_DIR}")
    print(f"  Will check all date folders (MM-DD-YYYY format), however old")
    print(f"  Retry transfer time: {retry_time_str}")
    print(f"  Frequency: every {frequency_minutes} minutes ({frequency_minutes/60:.1f} hours) - same as cleanup scheduler")
    print(f"  Only runs when Ethernet is connected")


def stop_retry_transfer_scheduler():
    """Stop the retry transfer scheduler"""
    global _retry_transfer_scheduler_running, _last_retry_transfer_run_time
    
    if not _retry_transfer_scheduler_running:
        return
    
    _retry_transfer_scheduler_running = False
    _last_retry_transfer_run_time = None  # Reset last run time when stopping
    print("[Retry Transfer Scheduler] Stopped")


# ============================================================================
# Ethernet Transfer Watcher
# ============================================================================
# Recording happens on WiFi, which only sends ProcessedOutputs. Raw data is sent once the
# cart is plugged into the hospital network by Ethernet. Instead of waiting for the nightly
# retry, this checks the connection every 5 minutes and sends missing data as soon as
# Ethernet is seen.

_ETHERNET_CHECK_INTERVAL_SECONDS = 300
_ethernet_watcher_thread = None
_ethernet_watcher_stop = threading.Event()


def _ethernet_watcher_worker():
    """
    Every 5 minutes, check whether the PC is on Ethernet. On Ethernet, send every date folder
    that still has missing files, once per connection: after a complete run nothing more is
    sent until the cable is unplugged and plugged in again (new segments recorded meanwhile
    are sent by the usual per-segment transfers). A run that does not complete, for example
    because the shared drive is unreachable, is tried again at the next check.
    """
    sent_this_connection = False
    while not _ethernet_watcher_stop.wait(_ETHERNET_CHECK_INTERVAL_SECONDS):
        try:
            connection_type = get_connection_type()
            on_ethernet = 'ethernet' in (connection_type or '').lower()
            if not on_ethernet:
                if sent_this_connection:
                    print(f"[Ethernet Transfer] Ethernet disconnected (now: {connection_type})")
                sent_this_connection = False
                continue
            if sent_this_connection:
                continue

            print("\n" + "=" * 60)
            print(f"[Ethernet Transfer] Ethernet connected - sending date folders with missing files "
                  f"({datetime.now().strftime('%Y-%m-%d %H:%M:%S')})")
            print("=" * 60)
            result = _transfer_all_date_folders_with_missing_files()
            print(f"[Ethernet Transfer] {result['message']}")
            if result['success']:
                sent_this_connection = True
            else:
                print(f"[Ethernet Transfer] Will try again in {_ETHERNET_CHECK_INTERVAL_SECONDS // 60} minutes")
        except Exception as e:
            print(f"[Ethernet Transfer] Error: {e}")
            import traceback
            traceback.print_exc()


def start_ethernet_transfer_watcher():
    """Start checking every 5 minutes for an Ethernet connection to send missing data on"""
    global _ethernet_watcher_thread

    if _ethernet_watcher_thread and _ethernet_watcher_thread.is_alive():
        print("[Ethernet Transfer] Watcher is already running")
        return
    if not SHARED_DRIVE_PATH:
        print("[Ethernet Transfer] Shared drive not configured, watcher not started")
        return

    _ethernet_watcher_stop.clear()
    _ethernet_watcher_thread = threading.Thread(
        target=_ethernet_watcher_worker,
        daemon=True,
        name="EthernetTransferWatcher"
    )
    _ethernet_watcher_thread.start()
    print(f"[Ethernet Transfer] Started: checks every {_ETHERNET_CHECK_INTERVAL_SECONDS // 60} minutes "
          f"and sends missing date folders when on Ethernet")


def stop_ethernet_transfer_watcher():
    """Stop the Ethernet transfer watcher"""
    global _ethernet_watcher_thread

    if not _ethernet_watcher_thread:
        return
    _ethernet_watcher_stop.set()
    _ethernet_watcher_thread = None
    print("[Ethernet Transfer] Stopped")

