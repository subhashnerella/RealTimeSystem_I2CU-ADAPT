"""
MongoDB utility module for saving processed outputs, accelerometer, and environment data
"""
import os
import json
import csv
import traceback
import hashlib
import re
from typing import Dict, Any, Optional, List
from datetime import datetime
from pymongo import MongoClient
from pymongo.errors import ConnectionFailure, ServerSelectionTimeoutError, OperationFailure
from config import (
    load_settings, BASE_RECORDINGS_DIR, SHARED_DRIVE_PATH,
    STORAGE_MODE_INFERENCE_ONLY, get_storage_mode,
)

def get_current_patient_id() -> Optional[str]:
    """Get current patient ID from the patient records"""
    try:
        from utils.patient_store import current_patient_id
        return current_patient_id()
    except Exception as e:
        print(f"[MongoDB] Error loading patient ID: {e}")
    return None


def _patient_tagger():
    """A function giving the fields that tag a record with the patient admitted when it was recorded
    (patient_ref when mongodb.patient_data_key is set, otherwise patient_id; nothing if no patient).
    Tagged by recording time, not by who is admitted now: processing can finish after a discharge."""
    from utils.patient_store import patient_resolver
    from utils.patient_crypto import patient_fields
    resolve = patient_resolver()
    cache: Dict[Optional[str], Dict[str, str]] = {}

    def tag(when) -> Dict[str, str]:
        patient_id = resolve(when)
        if patient_id not in cache:
            cache[patient_id] = patient_fields(patient_id)
        return cache[patient_id]

    return tag


def _recorded_datetime(video_recorded_time: Optional[str]) -> Optional[datetime]:
    """The YYYY-MM-DD_HH-MM-SS time in a recording's name as a datetime."""
    if not video_recorded_time:
        return None
    try:
        return datetime.strptime(video_recorded_time, '%Y-%m-%d_%H-%M-%S')
    except ValueError:
        return None


# Global MongoDB client (lazy initialization)
_mongodb_client: Optional[MongoClient] = None
_mongodb_connected: bool = False


def get_mongodb_config() -> Dict[str, Any]:
    """Get MongoDB configuration from settings.json"""
    settings = load_settings()
    mongodb_config = settings.get("mongodb", {})
    
    return {
        "enabled": mongodb_config.get("enabled", False),
        "connection_string": mongodb_config.get("connection_string", "mongodb://localhost:27017/"),
        "database_name": mongodb_config.get("database_name", "i2cu_recordings"),
        "icu_cart_id": mongodb_config.get("icu_cart_id", "default_cart_id"),
        "collections": {
            "rgb_processed": mongodb_config.get("collections", {}).get("rgb_processed", "rgb_processed_outputs"),
            "depth_processed": mongodb_config.get("collections", {}).get("depth_processed", "depth_processed_outputs"),
            "accelerometer": mongodb_config.get("collections", {}).get("accelerometer", "accelerometer_data"),
            "environment": mongodb_config.get("collections", {}).get("environment", "environment_data"),
            "monitoring": mongodb_config.get("collections", {}).get("monitoring", "system_monitoring"),
            "users": mongodb_config.get("collections", {}).get("users", "users")
        }
    }


def connect_mongodb() -> bool:
    """Connect to MongoDB database"""
    global _mongodb_client, _mongodb_connected
    
    if _mongodb_connected and _mongodb_client:
        try:
            # Test connection
            _mongodb_client.admin.command('ping')
            return True
        except:
            _mongodb_connected = False
            _mongodb_client = None
    
    config = get_mongodb_config()
    
    if not config["enabled"]:
        return False
    
    try:
        print(f"[MongoDB] Connecting to MongoDB: {config['connection_string']}")
        _mongodb_client = MongoClient(
            config["connection_string"],
            serverSelectionTimeoutMS=5000  # 5 second timeout
        )
        # Test connection
        _mongodb_client.admin.command('ping')
        _mongodb_connected = True
        print(f"[MongoDB] Connected to MongoDB successfully")
        print(f"[MongoDB] Database: {config['database_name']}")
        return True
    except ConnectionFailure as e:
        print(f"[MongoDB] Connection failed: {e}")
        _mongodb_connected = False
        _mongodb_client = None
        return False
    except ServerSelectionTimeoutError as e:
        print(f"[MongoDB] Server selection timeout: {e}")
        _mongodb_connected = False
        _mongodb_client = None
        return False
    except Exception as e:
        print(f"[MongoDB] Unexpected error connecting: {e}")
        traceback.print_exc()
        _mongodb_connected = False
        _mongodb_client = None
        return False


def get_database():
    """Get MongoDB database instance"""
    global _mongodb_client, _mongodb_connected
    
    if not _mongodb_connected:
        if not connect_mongodb():
            return None
    
    config = get_mongodb_config()
    if not config["enabled"]:
        return None
    
    try:
        return _mongodb_client[config["database_name"]]
    except Exception as e:
        print(f"[MongoDB] Error getting database: {e}")
        return None



def _extract_video_recorded_time_from_path(file_path: str) -> Optional[str]:
    """
    Extract video recorded time from file path
    Examples:
        For RGB: "2025-11-18_03-30-56.flv" or "2025-11-18_03-30-56.flv.gpg" -> "2025-11-18_03-30-56"
        For depth: folder name "2025-11-18_11-18-23" -> "2025-11-18_11-18-23"
    
    Args:
        file_path: Path to the video file or folder
    
    Returns:
        Recorded time string (YYYY-MM-DD_HH-MM-SS) or None if not found
    """
    try:
        # Get just the filename/foldername without path
        basename = os.path.basename(file_path)
        
        # Pattern: YYYY-MM-DD_HH-MM-SS (date_time format)
        pattern = r'(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})'
        match = re.search(pattern, basename)
        
        if match:
            return match.group(1)
        else:
            return None
    except Exception as e:
        print(f"[MongoDB] Error extracting video_recorded_time from {file_path}: {e}")
        return None


def _get_shared_file_path(local_file_path: str) -> Optional[str]:
    """
    Convert local file path to shared drive path
    
    Args:
        local_file_path: Local file path (e.g., C:\Recordings\01-15-2025\RGB\video.flv)
    
    Returns:
        Shared drive path (e.g., \\shared\drive\01-15-2025\RGB\video.flv) or None if shared drive not configured
    """
    if not SHARED_DRIVE_PATH or not BASE_RECORDINGS_DIR:
        return None
    
    try:
        # Normalize paths for comparison
        local_path = os.path.normpath(local_file_path)
        base_dir = os.path.normpath(BASE_RECORDINGS_DIR)
        
        # Check if local path is within base recordings directory
        if local_path.startswith(base_dir):
            # Get relative path from base directory
            relative_path = os.path.relpath(local_path, base_dir)
            # Combine with shared drive path
            shared_path = os.path.join(SHARED_DRIVE_PATH, relative_path)
            return os.path.normpath(shared_path)
        else:
            # File is not in base recordings directory, return None
            return None
    except Exception as e:
        print(f"[MongoDB] Error converting to shared path: {e}")
        return None


def _already_uploaded(collection, query: Dict[str, Any], expected: int, label: str, source: str) -> bool:
    """
    True if an earlier upload of this file is complete, so it is not saved twice. A partial
    earlier upload (fewer records than the file has) is removed so the file is uploaded again
    in full: inference-only mode deletes the file once this upload succeeds (issue #4).
    """
    existing = collection.count_documents(query)
    if existing and existing >= expected:
        print(f"[MongoDB] {existing} {label} record(s) already in MongoDB for {source}; skipping duplicate save")
        return True
    if existing:
        collection.delete_many(query)
        print(f"[MongoDB] Replacing {existing} of {expected} {label} record(s) from an incomplete earlier upload of {source}")
    return False


def has_processed_output(kind: str, raw_path: str) -> Optional[bool]:
    """
    Whether MongoDB holds inference for a recording: kind 'rgb' with the .flv.gpg path, or
    'depth' with the segment folder. None if MongoDB cannot be reached.
    """
    db = get_database()
    if db is None:
        return None
    config = get_mongodb_config()
    if kind == "rgb":
        collection = db[config["collections"]["rgb_processed"]]
        query = {'raw_file_path': raw_path}
    else:
        collection = db[config["collections"]["depth_processed"]]
        query = {'raw_file_path': {'$regex': f'^{re.escape(raw_path)}'}}
    try:
        return collection.count_documents(query, limit=1) > 0
    except Exception as e:
        print(f"[MongoDB] Could not check for {kind} inference of {raw_path}: {e}")
        return None


def save_rgb_processed_output(json_file_path: str, patient_id: Optional[str] = None) -> bool:
    """
    Save RGB processed output JSON file to MongoDB
    Splits frames into individual documents for efficient storage and querying
    
    Args:
        json_file_path: Path to the RGB processed output JSON file
        patient_id: Not used (kept for backward compatibility): records are tagged with the patient admitted when they were recorded
    
    Returns:
        bool: True if saved successfully, False otherwise
    """
    try:
        if not os.path.exists(json_file_path):
            print(f"[MongoDB] RGB processed output file not found: {json_file_path}")
            return False
        
        # Read JSON file
        with open(json_file_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        
        config = get_mongodb_config()
        # Inference-only recordings are deleted once saved here and never reach the shared drive
        storage_mode = get_storage_mode()
        inference_only = storage_mode == STORAGE_MODE_INFERENCE_ONLY

        # Get encrypted video file path (.flv.gpg) for raw_file_path and shared_file_path
        raw_file_path = None
        shared_file_path = None
        video_recorded_time = None
        
        if 'video_file' in data:
            video_file_path = data['video_file']  # Original .flv file path
            # Encrypted file is .flv.gpg
            encrypted_video_path = f"{video_file_path}.gpg"
            raw_file_path = encrypted_video_path
            shared_file_path = None if inference_only else _get_shared_file_path(encrypted_video_path)
            # Extract video_recorded_time from video filename
            video_recorded_time = _extract_video_recorded_time_from_path(video_file_path)
        else:
            # Fallback: if video_file not found, use JSON file path
            raw_file_path = json_file_path
            shared_file_path = None if inference_only else _get_shared_file_path(json_file_path + '.gpg')
            # Try to extract from JSON file path as fallback
            video_recorded_time = _extract_video_recorded_time_from_path(json_file_path)
        
        # Extract frames array
        frames = data.get('frames', [])
        if not frames:
            print(f"[MongoDB] No frames found in RGB processed output: {json_file_path}")
            return False
        
        # Extract metadata (everything except frames)
        metadata = {k: v for k, v in data.items() if k not in ['frames', 'video_file', 'resolution', 'processed_at']}
        
        # Get database and collection
        db = get_database()
        if db is None:
            print("[MongoDB] MongoDB not available, skipping RGB processed output save")
            return False
        
        collection = db[config["collections"]["rgb_processed"]]
        
        # Check if frames from this video already exist (prevent duplicates)
        # Use raw_file_path to check for existing records
        if _already_uploaded(collection, {'raw_file_path': raw_file_path}, len(frames), "RGB frame", raw_file_path):
            return True  # Return True since the data is already saved

        # The patient admitted when this segment was recorded
        patient_tag = _patient_tagger()(_recorded_datetime(video_recorded_time))

        # Prepare frame documents
        frame_documents = []
        for frame_data in frames:
            # Convert timestamp string to datetime if it exists
            frame_data_copy = frame_data.copy()
            if 'timestamp' in frame_data_copy and isinstance(frame_data_copy['timestamp'], str):
                try:
                    frame_data_copy['timestamp'] = datetime.fromisoformat(frame_data_copy['timestamp'].replace('Z', '+00:00'))
                except (ValueError, AttributeError):
                    # Keep as string if parsing fails
                    pass
            
            # Create a document for each frame
            frame_doc = {
                # Frame-specific data
                **frame_data_copy,
                # Metadata fields for indexing and querying
                'raw_file_path': raw_file_path,
                'data_type': 'rgb',
                'icu_cart_id': config['icu_cart_id'],
                'storage_mode': storage_mode,
                # Include all other metadata (excluding removed fields)
                **{k: v for k, v in metadata.items() if k not in ['raw_file_path', 'data_type', 'icu_cart_id']},
                **patient_tag,
            }
            
            # Add shared_file_path if available
            if shared_file_path:
                frame_doc['shared_file_path'] = shared_file_path
            
            # Add video_recorded_time if extracted (convert to datetime object)
            if video_recorded_time:
                try:
                    # Parse string format YYYY-MM-DD_HH-MM-SS to datetime
                    video_recorded_time_dt = datetime.strptime(video_recorded_time, '%Y-%m-%d_%H-%M-%S')
                    frame_doc['video_recorded_time'] = video_recorded_time_dt
                except (ValueError, AttributeError) as e:
                    # If parsing fails, store as string
                    print(f"[MongoDB] Warning: Could not parse video_recorded_time '{video_recorded_time}' as datetime: {e}")
                    frame_doc['video_recorded_time'] = video_recorded_time
            
            frame_documents.append(frame_doc)
        
        # Insert all frame documents in batches for efficiency
        batch_size = 1000
        total_inserted = 0
        for i in range(0, len(frame_documents), batch_size):
            batch = frame_documents[i:i + batch_size]
            result = collection.insert_many(batch, ordered=False)
            total_inserted += len(result.inserted_ids)
        
        print(f"[MongoDB] Saved {total_inserted} RGB frame records to MongoDB")
        print(f"[MongoDB] Collection: {config['collections']['rgb_processed']}")
        return True
        
    except Exception as e:
        print(f"[MongoDB] Error saving RGB processed output: {e}")
        traceback.print_exc()
        return False


def save_depth_processed_output(json_file_path: str, patient_id: Optional[str] = None) -> bool:
    """
    Save depth processed output JSON file to MongoDB
    Splits frames into individual documents for efficient storage and querying
    
    Args:
        json_file_path: Path to the depth processed output JSON file
        patient_id: Not used (kept for backward compatibility): records are tagged with the patient admitted when they were recorded
    
    Returns:
        bool: True if saved successfully, False otherwise
    """
    try:
        if not os.path.exists(json_file_path):
            print(f"[MongoDB] Depth processed output file not found: {json_file_path}")
            return False
        
        # Read JSON file
        with open(json_file_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        
        config = get_mongodb_config()
        # Inference-only recordings are deleted once saved here and never reach the shared drive
        storage_mode = get_storage_mode()
        inference_only = storage_mode == STORAGE_MODE_INFERENCE_ONLY

        # Get folder_path for constructing raw_file_path
        folder_path = None
        video_recorded_time = None
        
        if 'folder_path' in data:
            folder_path = data['folder_path']
            # Extract video_recorded_time from folder name
            video_recorded_time = _extract_video_recorded_time_from_path(folder_path)
        else:
            print(f"[MongoDB] No folder_path found in depth processed output: {json_file_path}")
            return False
        
        # Extract frames array
        frames = data.get('frames', [])
        if not frames:
            print(f"[MongoDB] No frames found in depth processed output: {json_file_path}")
            return False
        
        # Extract metadata (everything except frames and folder_path)
        metadata = {k: v for k, v in data.items() if k not in ['frames', 'folder_path', 'processed_at']}
        
        # Get database and collection
        db = get_database()
        if db is None:
            print("[MongoDB] MongoDB not available, skipping depth processed output save")
            return False
        
        collection = db[config["collections"]["depth_processed"]]
        
        # Check if frames from this folder already exist (prevent duplicates)
        # Use folder_path to check for existing records
        expected = sum(1 for frame in frames if frame.get('filename'))
        if _already_uploaded(collection, {'raw_file_path': {'$regex': f'^{re.escape(folder_path)}'}},
                             expected, "depth frame", folder_path):
            return True  # Return True since the data is already saved

        # The patient admitted when this segment was recorded
        patient_tag = _patient_tagger()(_recorded_datetime(video_recorded_time))

        # Prepare frame documents
        frame_documents = []
        for frame_data in frames:
            # Convert timestamp string to datetime if it exists
            frame_data_copy = frame_data.copy()
            if 'timestamp' in frame_data_copy and isinstance(frame_data_copy['timestamp'], str):
                try:
                    frame_data_copy['timestamp'] = datetime.fromisoformat(frame_data_copy['timestamp'].replace('Z', '+00:00'))
                except (ValueError, AttributeError):
                    # Keep as string if parsing fails
                    pass
            
            # Get filename from frame data
            filename = frame_data_copy.get('filename', '')
            if not filename:
                print(f"[MongoDB] Warning: No filename found in frame data, skipping frame")
                continue
            
            # Construct raw_file_path: folder_path + filename
            raw_file_path = os.path.join(folder_path, filename)
            
            # Calculate shared_file_path from raw_file_path
            shared_file_path = None if inference_only else _get_shared_file_path(raw_file_path)
            
            # Remove fields that should not be in MongoDB
            fields_to_remove = ['shape', 'min_depth', 'max_depth', 'mean_depth', 'median_depth', 'valid_pixels']
            for field in fields_to_remove:
                frame_data_copy.pop(field, None)
            
            # Create a document for each frame
            frame_doc = {
                # Frame-specific data (with removed fields)
                **frame_data_copy,
                # Metadata fields for indexing and querying
                'raw_file_path': raw_file_path,
                'data_type': 'depth',
                'icu_cart_id': config['icu_cart_id'],
                'storage_mode': storage_mode,
                # Include all other metadata (excluding removed fields)
                **{k: v for k, v in metadata.items() if k not in ['raw_file_path', 'data_type', 'icu_cart_id']},
                **patient_tag,
            }
            
            # Add shared_file_path if available
            if shared_file_path:
                frame_doc['shared_file_path'] = shared_file_path
            
            # Add video_recorded_time if extracted (convert to datetime object)
            if video_recorded_time:
                try:
                    # Parse string format YYYY-MM-DD_HH-MM-SS to datetime
                    video_recorded_time_dt = datetime.strptime(video_recorded_time, '%Y-%m-%d_%H-%M-%S')
                    frame_doc['video_recorded_time'] = video_recorded_time_dt
                except (ValueError, AttributeError) as e:
                    # If parsing fails, store as string
                    print(f"[MongoDB] Warning: Could not parse video_recorded_time '{video_recorded_time}' as datetime: {e}")
                    frame_doc['video_recorded_time'] = video_recorded_time
            
            frame_documents.append(frame_doc)
        
        # Insert all frame documents in batches for efficiency
        batch_size = 1000
        total_inserted = 0
        for i in range(0, len(frame_documents), batch_size):
            batch = frame_documents[i:i + batch_size]
            result = collection.insert_many(batch, ordered=False)
            total_inserted += len(result.inserted_ids)
        
        print(f"[MongoDB] Saved {total_inserted} depth frame records to MongoDB")
        print(f"[MongoDB] Collection: {config['collections']['depth_processed']}")
        return True
        
    except Exception as e:
        print(f"[MongoDB] Error saving depth processed output: {e}")
        traceback.print_exc()
        return False


def save_accelerometer_data(csv_file_path: str, patient_id: Optional[str] = None) -> bool:
    """
    Save accelerometer CSV data to MongoDB
    
    Args:
        csv_file_path: Path to the accelerometer CSV file
        patient_id: Not used (kept for backward compatibility): records are tagged with the patient admitted when they were recorded
    
    Returns:
        bool: True if saved successfully, False otherwise
    """
    try:
        if not os.path.exists(csv_file_path):
            print(f"[MongoDB] Accelerometer CSV file not found: {csv_file_path}")
            return False
        
        config = get_mongodb_config()
        now = datetime.now()
        
        # Each row is tagged with the patient admitted at its time
        patient_tag = _patient_tagger()
        file_recorded_time = _recorded_datetime(_extract_video_recorded_time_from_path(csv_file_path))

        # Read CSV file
        records = []
        with open(csv_file_path, 'r', encoding='utf-8') as f:
            reader = csv.DictReader(f)
            for row in reader:
                # Convert numeric fields
                record = {}
                for key, value in row.items():
                    if value and value.strip():
                        # Convert timestamp to datetime if it's the timestamp field
                        if key == 'timestamp' and isinstance(value, str):
                            try:
                                # Try ISO format first (new format from optimized CSV)
                                record[key] = datetime.fromisoformat(value.replace('Z', '+00:00'))
                            except (ValueError, AttributeError):
                                try:
                                    # Try as float timestamp (old format for backward compatibility)
                                    timestamp_float = float(value)
                                    record[key] = datetime.fromtimestamp(timestamp_float)
                                except (ValueError, TypeError):
                                    record[key] = value
                        else:
                            # Try to convert to float if possible
                            try:
                                if '.' in value:
                                    record[key] = float(value)
                                else:
                                    record[key] = int(value)
                            except ValueError:
                                record[key] = value
                    else:
                        record[key] = None
                
                # Add metadata to each record with new field names
                record['raw_file_path'] = csv_file_path
                # Calculate shared file path
                shared_path = _get_shared_file_path(csv_file_path)
                if shared_path:
                    record['shared_file_path'] = shared_path
                record['saved_to_mongodb_at'] = now  # MongoDB timestamp
                record['icu_cart_id'] = config['icu_cart_id']
                record.update(patient_tag(record.get('timestamp') or file_recorded_time))

                records.append(record)
        
        if not records:
            print(f"[MongoDB] No records found in accelerometer CSV: {csv_file_path}")
            return False
        
        # Get database and collection
        db = get_database()
        if db is None:
            print("[MongoDB] MongoDB not available, skipping accelerometer data save")
            return False
        collection = db[config["collections"]["accelerometer"]]
        
        # Insert documents
        result = collection.insert_many(records)
        print(f"[MongoDB] Saved {len(result.inserted_ids)} accelerometer records to MongoDB")
        print(f"[MongoDB] Collection: {config['collections']['accelerometer']}")
        return True
        
    except Exception as e:
        print(f"[MongoDB] Error saving accelerometer data: {e}")
        traceback.print_exc()
        return False


def save_accelerometer_predictions(json_file_path: str, patient_id: Optional[str] = None) -> bool:
    """
    Save accelerometer processed predictions JSON to MongoDB
    Stores window-level predictions from the accelerometer pipeline
    
    Args:
        json_file_path: Path to the accelerometer predictions JSON file
        patient_id: Not used (kept for backward compatibility): records are tagged with the patient admitted when they were recorded
    
    Returns:
        bool: True if saved successfully, False otherwise
    """
    try:
        if not os.path.exists(json_file_path):
            print(f"[MongoDB] Accelerometer predictions file not found: {json_file_path}")
            return False
        
        # Read JSON file
        with open(json_file_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        
        config = get_mongodb_config()
        
        # Get input file path for raw_file_path
        raw_file_path = data.get('input_file')
        if not raw_file_path:
            print(f"[MongoDB] No input_file found in predictions JSON: {json_file_path}")
            return False
        
        # Calculate shared file path (inference-only recordings never reach the shared drive)
        storage_mode = get_storage_mode()
        inference_only = storage_mode == STORAGE_MODE_INFERENCE_ONLY
        shared_file_path = None if inference_only else _get_shared_file_path(raw_file_path + '.gpg')

        # Extract metadata (everything except windows array)
        metadata = {
            'input_file': data.get('input_file'),
            'processed_at': data.get('processed_at'),
            'total_duration_hours': data.get('total_duration_hours'),
            'window_duration_hours': data.get('window_duration_hours'),
            'num_windows': data.get('num_windows'),
            'model_info': data.get('model_info', {})
        }
        
        # Extract windows array
        windows = data.get('windows', [])
        if not windows:
            print(f"[MongoDB] No windows found in accelerometer predictions: {json_file_path}")
            return False
        
        # Get database and collection
        db = get_database()
        if db is None:
            print("[MongoDB] MongoDB not available, skipping accelerometer predictions save")
            return False
        
        collection = db[config["collections"]["accelerometer"]]
        
        # Check if predictions from this file already exist (prevent duplicates)
        if _already_uploaded(collection, {'raw_file_path': raw_file_path, 'data_type': 'predictions'},
                             len(windows), "accelerometer window", raw_file_path):
            return True  # Return True since the data is already saved
        
        # Each window is tagged with the patient admitted at its start
        patient_tag = _patient_tagger()

        # Prepare window documents
        window_documents = []
        for window_data in windows:
            # Convert timestamp strings to datetime objects
            window_data_copy = window_data.copy()
            
            # Convert start_time
            if 'start_time' in window_data_copy and isinstance(window_data_copy['start_time'], str):
                try:
                    window_data_copy['start_time'] = datetime.fromisoformat(window_data_copy['start_time'].replace('Z', '+00:00'))
                except (ValueError, AttributeError):
                    pass  # Keep as string if parsing fails
            
            # Convert end_time
            if 'end_time' in window_data_copy and isinstance(window_data_copy['end_time'], str):
                try:
                    window_data_copy['end_time'] = datetime.fromisoformat(window_data_copy['end_time'].replace('Z', '+00:00'))
                except (ValueError, AttributeError):
                    pass  # Keep as string if parsing fails
            
            # Create a document for each window
            window_doc = {
                # Window-specific data
                **window_data_copy,
                # Metadata fields for indexing and querying
                'raw_file_path': raw_file_path,
                'predictions_file_path': json_file_path,
                'data_type': 'predictions',
                'icu_cart_id': config['icu_cart_id'],
                'storage_mode': storage_mode,
                'saved_to_mongodb_at': datetime.now(),
                # Include metadata
                **{k: v for k, v in metadata.items() if k not in ['raw_file_path', 'data_type', 'icu_cart_id']},
                **patient_tag(window_data_copy.get('start_time')),
            }
            
            # Add shared_file_path if available
            if shared_file_path:
                window_doc['shared_file_path'] = shared_file_path
            
            window_documents.append(window_doc)
        
        # Insert all window documents in batches for efficiency
        batch_size = 1000
        total_inserted = 0
        for i in range(0, len(window_documents), batch_size):
            batch = window_documents[i:i + batch_size]
            result = collection.insert_many(batch, ordered=False)
            total_inserted += len(result.inserted_ids)
        
        print(f"[MongoDB] Saved {total_inserted} accelerometer prediction window records to MongoDB")
        print(f"[MongoDB] Collection: {config['collections']['accelerometer']}")
        return True
        
    except Exception as e:
        print(f"[MongoDB] Error saving accelerometer predictions: {e}")
        traceback.print_exc()
        return False


def save_environment_data(csv_file_path: str, patient_id: Optional[str] = None) -> bool:
    """
    Save environment data CSV to MongoDB
    
    Args:
        csv_file_path: Path to the environment data CSV file
        patient_id: Not used (kept for backward compatibility): records are tagged with the patient admitted when they were recorded
    
    Returns:
        bool: True if saved successfully, False otherwise
    """
    try:
        if not os.path.exists(csv_file_path):
            print(f"[MongoDB] Environment data CSV file not found: {csv_file_path}")
            return False

        config = get_mongodb_config()
        now = datetime.now()
        # Inference-only CSVs are deleted once saved here and never reach the shared drive
        storage_mode = get_storage_mode()
        inference_only = storage_mode == STORAGE_MODE_INFERENCE_ONLY

        # Each row is tagged with the patient admitted at its time
        patient_tag = _patient_tagger()
        file_recorded_time = _recorded_datetime(_extract_video_recorded_time_from_path(csv_file_path))

        # Read CSV file
        records = []
        with open(csv_file_path, 'r', encoding='utf-8') as f:
            reader = csv.DictReader(f)
            for row in reader:
                # Convert numeric fields
                record = {}
                for key, value in row.items():
                    if value and value.strip():
                        # Convert timestamp to datetime if it's the timestamp field
                        if key == 'timestamp' and isinstance(value, str):
                            try:
                                record[key] = datetime.fromisoformat(value.replace('Z', '+00:00'))
                            except (ValueError, AttributeError):
                                record[key] = value
                        else:
                            # Try to convert to float if possible
                            try:
                                if '.' in value:
                                    record[key] = float(value)
                                else:
                                    record[key] = int(value)
                            except ValueError:
                                record[key] = value
                    else:
                        record[key] = None
                
                # Add metadata to each record with new field names
                record['raw_file_path'] = csv_file_path
                record['storage_mode'] = storage_mode
                # Calculate shared file path
                shared_path = None if inference_only else _get_shared_file_path(csv_file_path + '.gpg')
                if shared_path:
                    record['shared_file_path'] = shared_path
                record['saved_to_mongodb_at'] = now  # MongoDB timestamp
                record['icu_cart_id'] = config['icu_cart_id']
                record.update(patient_tag(record.get('timestamp') or file_recorded_time))

                records.append(record)
        
        if not records:
            print(f"[MongoDB] No records found in environment CSV: {csv_file_path}")
            return False
        
        # Get database and collection
        db = get_database()
        if db is None:
            print("[MongoDB] MongoDB not available, skipping environment data save")
            return False
        
        config = get_mongodb_config()
        collection = db[config["collections"]["environment"]]
        if _already_uploaded(collection, {'raw_file_path': csv_file_path}, len(records), "environment", csv_file_path):
            return True

        # Insert documents
        result = collection.insert_many(records)
        print(f"[MongoDB] Saved {len(result.inserted_ids)} environment records to MongoDB")
        print(f"[MongoDB] Collection: {config['collections']['environment']}")
        return True
        
    except Exception as e:
        print(f"[MongoDB] Error saving environment data: {e}")
        traceback.print_exc()
        return False


def disconnect_mongodb():
    """Disconnect from MongoDB"""
    global _mongodb_client, _mongodb_connected
    
    if _mongodb_client:
        try:
            _mongodb_client.close()
            print("[MongoDB] Disconnected from MongoDB")
        except Exception as e:
            print(f"[MongoDB] Error disconnecting: {e}")
        finally:
            _mongodb_client = None
            _mongodb_connected = False


def upload_system_status_to_mongodb(file_type: str, data: Dict[str, Any], create_new: bool = False,
                                    extra_fields: Optional[Dict[str, Any]] = None) -> bool:
    """
    Upload system status files to MongoDB.
    
    Args:
        file_type: Type of file ("status", "file_transfers", "current_patient", "tasks")
        data: The JSON data to upload
        create_new: Deprecated - kept for compatibility but not used. Always updates single document per cart.
        extra_fields: More top-level fields for the document (e.g. data_encrypted)
        
    Returns:
        bool: True if successful, False otherwise
    """
    try:
        db = get_database()
        if db is None:
            return False
        
        config = get_mongodb_config()
        collection_name = config.get("collections", {}).get("monitoring", "system_monitoring")
        collection = db[collection_name]
        
        # Create document with type field
        cart_id = config.get("icu_cart_id", "default_cart_id")
        document = {
            "type": file_type,
            "data": data,
            "timestamp": datetime.now(),
            "source": f"{file_type}.json",
            "icu_cart_id": cart_id,
            **(extra_fields or {}),
        }
        
        # Use upsert to replace existing document of same type and cart
        # This keeps only one document per cart per type
        result = collection.replace_one(
            {"type": file_type, "icu_cart_id": cart_id},
            document,
            upsert=True
        )
        
        if result.upserted_id:
            print(f"[MongoDB] Created {file_type} document for {cart_id} in collection '{collection_name}'")
            return True
        elif result.modified_count > 0:
            print(f"[MongoDB] Updated {file_type} document for {cart_id} in collection '{collection_name}'")
            return True
        else:
            print(f"[MongoDB] {file_type} document for {cart_id} already up-to-date in MongoDB")
            return True
            
    except Exception as e:
        print(f"[MongoDB] Error uploading {file_type} to MongoDB: {e}")
        import traceback
        traceback.print_exc()
        return False


def upload_status_json_to_mongodb() -> bool:
    """Upload status to MongoDB (updates single document per cart)"""
    try:
        from utils.status_manager import load_status, get_last_mongodb_upload_time, set_last_mongodb_upload_time, get_mongodb_upload_debounce_seconds
        import time
        
        # Debounce check - don't upload if we just uploaded recently
        current_time = time.time()
        time_since_last_upload = current_time - get_last_mongodb_upload_time()
        debounce_seconds = get_mongodb_upload_debounce_seconds()
        
        if time_since_last_upload < debounce_seconds:
            return True  # Return True to indicate it's handled (just skipped)
        
        status_data = load_status()
        result = upload_system_status_to_mongodb("status", status_data, create_new=False)
        
        # Update last upload time on success
        if result:
            set_last_mongodb_upload_time(current_time)
        
        return result
    except Exception as e:
        print(f"[MongoDB] Error loading status for upload: {e}")
        return False


def upload_current_patient_to_mongodb() -> bool:
    """
    Upload the patient records (current patient and history) to MongoDB.

    With mongodb.patient_data_key set they are uploaded encrypted, in data_encrypted, and data is left
    empty: only the carts and the monitoring dashboard, which hold the key, can read them.
    """
    try:
        from utils import patient_store
        from utils.patient_crypto import get_key, encrypt_json
        patient_data = patient_store.load()
        patient_data.pop("patient_name", None)  # legacy field, never shown
        key = get_key()
        if key is None:
            return upload_system_status_to_mongodb("current_patient", patient_data)
        return upload_system_status_to_mongodb(
            "current_patient", {}, extra_fields={"data_encrypted": encrypt_json(patient_data, key)}
        )
    except Exception as e:
        print(f"[MongoDB] Error loading current patient for upload: {e}")
        return False


# Settings never sent off the PC: passwords, keys and secrets, and the login part of any URL
_SECRET_KEY_PARTS = ("password", "passphrase", "secret", "token", "_key", "api_key")
_URL_LOGIN = re.compile(r'(://)[^/@\s]+@')


def redact_secrets(value: Any, key: str = "") -> Any:
    """A copy of a settings value with every password, key and secret replaced by ***, and the
    user:password part of URLs (MongoDB connection string, camera RTSP URL) removed."""
    if isinstance(value, dict):
        return {k: redact_secrets(v, str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_secrets(v, key) for v in value]
    lowered = key.lower()
    if value not in (None, "") and any(part in lowered for part in _SECRET_KEY_PARTS):
        return "***"
    if isinstance(value, str):
        return _URL_LOGIN.sub(r'\1***@', value)
    return value


def upload_settings_to_mongodb() -> bool:
    """
    Upload settings to MongoDB, without any password, key or secret (the monitoring dashboard
    shows every field).
    This should only be called once during service initialization.
    """
    try:
        settings_data = redact_secrets(load_settings())
        return upload_system_status_to_mongodb("settings", settings_data)
    except Exception as e:
        print(f"[MongoDB] Error loading settings for upload: {e}")
        return False


# ============================================================================
# Direct MongoDB Read/Write Functions (No Local JSON Files)
# ============================================================================
# 
# ARCHITECTURE:
# - Status: Single document per cart (updates in place)
# - Tasks: Each task is a separate document (better performance as tasks grow)
# - File Transfers: Each transfer is a separate document (better performance as transfers grow)
#
# Collections:
# - system_monitoring: Status documents only
# - tasks: Individual task documents
# - file_transfers: Individual transfer documents
# ============================================================================

def get_status_from_mongodb() -> Dict[str, Any]:
    """
    Get current status directly from MongoDB (no local JSON file)
    
    Returns:
        Status dict or empty dict if not found
    """
    try:
        db = get_database()
        if db is None:
            print("[MongoDB] MongoDB not available, returning empty status")
            return {}
        
        config = get_mongodb_config()
        collection_name = config.get("collections", {}).get("monitoring", "system_monitoring")
        collection = db[collection_name]
        cart_id = config.get("icu_cart_id", "default_cart_id")
        
        # Find the status document for this cart
        doc = collection.find_one({"type": "status", "icu_cart_id": cart_id})
        
        if doc:
            return doc.get("data", {})
        else:
            print(f"[MongoDB] No status document found for {cart_id}")
            return {}
            
    except Exception as e:
        print(f"[MongoDB] Error getting status from MongoDB: {e}")
        import traceback
        traceback.print_exc()
        return {}


def save_status_to_mongodb(status_data: Dict[str, Any]) -> bool:
    """
    Save status directly to MongoDB (no local JSON file)
    
    Args:
        status_data: Complete status dictionary
        
    Returns:
        bool: True if successful, False otherwise
    """
    try:
        # Add timestamp if not present
        if 'last_updated' not in status_data:
            status_data['last_updated'] = datetime.now().isoformat()
        
        return upload_system_status_to_mongodb("status", status_data, create_new=False)
            
    except Exception as e:
        print(f"[MongoDB] Error saving status to MongoDB: {e}")
        import traceback
        traceback.print_exc()
        return False


def get_tasks_from_mongodb() -> Dict[str, Any]:
    """
    Get the last 100 tasks from MongoDB (each task is a separate document)
    Only fetches the most recent tasks to improve performance.
    
    Returns:
        Tasks dict (task_id -> task_data) or empty dict if not found
    """
    try:
        db = get_database()
        if db is None:
            print("[MongoDB] MongoDB not available, returning empty tasks")
            return {}
        
        config = get_mongodb_config()
        collection_name = config.get("collections", {}).get("monitoring", "system_monitoring")
        collection = db[collection_name]
        cart_id = config.get("icu_cart_id", "default_cart_id")
        
        # Query only task documents for this cart, sorted by created_at descending, limit to 100
        task_docs = collection.find(
            {"type": "task", "icu_cart_id": cart_id}
        ).sort("created_at", -1).limit(100)
        
        # Convert to dict format (task_id -> task_data)
        tasks = {}
        for doc in task_docs:
            task_id = doc.get("task_id")
            if task_id:
                # Remove MongoDB _id field
                doc.pop("_id", None)
                # Remove icu_cart_id from task data (it's just for indexing)
                doc.pop("icu_cart_id", None)
                tasks[task_id] = doc
        
        if tasks:
            print(f"[MongoDB] Loaded {len(tasks)} task(s) from MongoDB for {cart_id} (last 100 records)")
        
        return tasks
            
    except Exception as e:
        print(f"[MongoDB] Error getting tasks from MongoDB: {e}")
        import traceback
        traceback.print_exc()
        return {}


def save_task_to_mongodb(task_id: str, file_processed_path:str, task_data: Dict[str, Any]) -> bool:
    """
    Save a single task to MongoDB as a separate document
    
    Args:
        task_id: Unique task identifier
        task_data: Task data dictionary
        
    Returns:
        bool: True if successful, False otherwise
    """
    try:
        # Check if MongoDB is enabled
        config = get_mongodb_config()
        if not config["enabled"]:
            print(f"[MongoDB] MongoDB is disabled in settings, cannot save task {task_id}")
            return False
        
        db = get_database()
        if db is None:
            print(f"[MongoDB] MongoDB not available (connection failed), cannot save task {task_id}")
            print(f"[MongoDB] Check connection string: {config['connection_string']}")
            return False
        
        collection_name = config.get("collections", {}).get("monitoring", "system_monitoring")
        collection = db[collection_name]
        cart_id = config.get("icu_cart_id", "default_cart_id")
        
        # Create document for this task
        task_doc = {
            "type": "task",
            "task_id": task_id,
            "file_processed_path": file_processed_path,
            "icu_cart_id": cart_id,
            **task_data  # Include all task data fields
        }
        
        print(f"[MongoDB] Saving task {task_id} to collection '{collection_name}' with cart_id: {cart_id}")
        
        # Upsert (insert or update) the task document
        result = collection.replace_one(
            {"task_id": task_id, "icu_cart_id": cart_id},
            task_doc,
            upsert=True
        )
        
        if result.upserted_id:
            print(f"[MongoDB]  Created task document: {task_id}")
            return True
        elif result.modified_count > 0:
            print(f"[MongoDB]  Updated task document: {task_id}")
            return True
        else:
            print(f"[MongoDB]  Task document {task_id} already up-to-date (no changes)")
            return True
            
    except Exception as e:
        print(f"[MongoDB]  Error saving task {task_id} to MongoDB: {e}")
        import traceback
        traceback.print_exc()
        return False


def get_file_transfers_from_mongodb() -> Dict[str, Any]:
    """
    Get file transfers from MongoDB (each transfer is a separate document)
    Aggregates statistics from individual transfer documents.
    
    Returns:
        File transfers dict with history and statistics
    """
    try:
        db = get_database()
        if db is None:
            print("[MongoDB] MongoDB not available, returning default file transfers")
            return {
                'history': [],
                'last_transfer': None,
                'total_transfers': 0,
                'successful_transfers': 0,
                'failed_transfers': 0
            }
        
        config = get_mongodb_config()
        collection_name = config.get("collections", {}).get("monitoring", "system_monitoring")
        collection = db[collection_name]
        cart_id = config.get("icu_cart_id", "default_cart_id")
        
        # Query all transfer documents for this cart, sorted by timestamp (newest first)
        transfer_docs = collection.find(
            {"icu_cart_id": cart_id}
        ).sort("timestamp", -1)  # -1 for descending order
        
        # Build history and calculate statistics
        history = []
        total_transfers = 0
        successful_transfers = 0
        failed_transfers = 0
        last_transfer = None
        
        for doc in transfer_docs:
            # Remove MongoDB _id and icu_cart_id fields
            doc.pop("_id", None)
            doc.pop("icu_cart_id", None)
            
            history.append(doc)
            total_transfers += 1
            
            if doc.get('success', False):
                successful_transfers += 1
            else:
                failed_transfers += 1
            
            # First document is the most recent (due to sort)
            if last_transfer is None:
                last_transfer = doc
        
        if history:
            print(f"[MongoDB] Loaded {len(history)} file transfer(s) from MongoDB for {cart_id}")
        
        return {
            'history': history,
            'last_transfer': last_transfer,
            'total_transfers': total_transfers,
            'successful_transfers': successful_transfers,
            'failed_transfers': failed_transfers
        }
            
    except Exception as e:
        print(f"[MongoDB] Error getting file_transfers from MongoDB: {e}")
        import traceback
        traceback.print_exc()
        return {
            'history': [],
            'last_transfer': None,
            'total_transfers': 0,
            'successful_transfers': 0,
            'failed_transfers': 0
        }


def save_file_transfers_to_mongodb(transfers_data: Dict[str, Any]) -> bool:
    """
    Save file transfers to MongoDB (batch operation, not typically used)
    This is kept for backward compatibility but prefer add_transfer_record_to_mongodb()
    
    Args:
        transfers_data: Complete file transfers dictionary
        
    Returns:
        bool: True if successful, False otherwise
    """
    try:
        print("[MongoDB] Warning: save_file_transfers_to_mongodb() called - prefer add_transfer_record_to_mongodb()")
        print("[MongoDB] Skipping batch save - use add_transfer_record_to_mongodb() for individual transfers")
        return True
            
    except Exception as e:
        print(f"[MongoDB] Error in save_file_transfers_to_mongodb: {e}")
        import traceback
        traceback.print_exc()
        return False


def create_transfer_record_in_mongodb(transfer_info: Dict[str, Any]) -> Optional[str]:
    """
    Create a new transfer record in MongoDB with status "transferring"
    
    Args:
        transfer_info: Initial transfer information (date_folder, connection_type, etc.)
        
    Returns:
        str: MongoDB ObjectId as string if successful, None otherwise
    """
    try:
        # Check if MongoDB is enabled
        config = get_mongodb_config()
        if not config["enabled"]:
            print(f"[MongoDB] MongoDB is disabled in settings, cannot create transfer record")
            return None
        
        db = get_database()
        if db is None:
            print(f"[MongoDB] MongoDB not available (connection failed), cannot create transfer record")
            return None
        
        collection_name = config.get("collections", {}).get("monitoring", "system_monitoring")
        collection = db[collection_name]
        cart_id = config.get("icu_cart_id", "default_cart_id")
        
        # Create initial transfer record
        transfer_record = {
            'type': 'file_transfer',
            'timestamp': datetime.now().isoformat(),
            'started_at': datetime.now().isoformat(),
            'icu_cart_id': cart_id,
            'status': 'transferring',  # Initial status
            'date_folder': transfer_info.get('date_folder'),
            'connection_type': transfer_info.get('connection_type'),
            'transfer_mode': transfer_info.get('transfer_mode'),
            'transferred_path': transfer_info.get('transferred_path'),
            # These will be updated when transfer completes
            'completed_at': None,
            'success': None,
            'message': 'Transfer in progress...',
            'transferred_items': transfer_info.get('transferred_items', []),
            'files_copied': 0,
            'files_already_exist': 0,
            'transfer_time_seconds': None
        }
        
        print(f"[MongoDB] Creating transfer record (status: transferring) to collection '{collection_name}'")
        
        # Insert the transfer record
        result = collection.insert_one(transfer_record)
        
        if result.inserted_id:
            transfer_id = str(result.inserted_id)
            print(f"[MongoDB]  Created transfer record (id: {transfer_id}, status: transferring)")
            return transfer_id
        else:
            print(f"[MongoDB]  Failed to create transfer record")
            return None
            
    except Exception as e:
        print(f"[MongoDB]  Error creating transfer record: {e}")
        import traceback
        traceback.print_exc()
        return None


def update_transfer_record_in_mongodb(transfer_id: str, transfer_result: Dict[str, Any]) -> bool:
    """
    Update an existing transfer record in MongoDB with final status
    
    Args:
        transfer_id: MongoDB ObjectId as string
        transfer_result: Final transfer result (success/error, files copied, etc.)
        
    Returns:
        bool: True if successful, False otherwise
    """
    try:
        from bson.objectid import ObjectId
        
        # Check if MongoDB is enabled
        config = get_mongodb_config()
        if not config["enabled"]:
            print(f"[MongoDB] MongoDB is disabled in settings, cannot update transfer record")
            return False
        
        db = get_database()
        if db is None:
            print(f"[MongoDB] MongoDB not available (connection failed), cannot update transfer record")
            return False
        
        collection_name = config.get("collections", {}).get("monitoring", "system_monitoring")
        collection = db[collection_name]
        
        # Prepare update data
        success = transfer_result.get('success', False)
        update_data = {
            'completed_at': datetime.now().isoformat(),
            'status': 'success' if success else 'error',
            'success': success,
            'message': transfer_result.get('message', ''),
            'transferred_items': transfer_result.get('transferred_items', []),
            'transferred_files': transfer_result.get('transferred_files', []),
            'files_copied': transfer_result.get('files_copied', 0),
            'files_already_exist': transfer_result.get('files_already_exist', 0),
            'transfer_time_seconds': transfer_result.get('transfer_time_seconds'),
            'failed_items': transfer_result.get('failed_items', [])
        }
        
        print(f"[MongoDB] Updating transfer record (id: {transfer_id}, status: {update_data['status']})")
        
        # Update the transfer record
        result = collection.update_one(
            {'_id': ObjectId(transfer_id)},
            {'$set': update_data}
        )
        
        if result.modified_count > 0:
            print(f"[MongoDB]  Updated transfer record (id: {transfer_id}, status: {update_data['status']})")
            return True
        else:
            print(f"[MongoDB]  Transfer record not found or no changes (id: {transfer_id})")
            return False
            
    except Exception as e:
        print(f"[MongoDB]  Error updating transfer record: {e}")
        import traceback
        traceback.print_exc()
        return False


def add_transfer_record_to_mongodb(transfer_result: Dict[str, Any]) -> bool:
    """
    DEPRECATED: Use create_transfer_record_in_mongodb() + update_transfer_record_in_mongodb() instead.
    This function is kept for backward compatibility.
    
    Add a single transfer record to MongoDB as a separate document
    
    Args:
        transfer_result: Transfer result dictionary
        
    Returns:
        bool: True if successful, False otherwise
    """
    try:
        # Check if MongoDB is enabled
        config = get_mongodb_config()
        if not config["enabled"]:
            print(f"[MongoDB] MongoDB is disabled in settings, cannot save transfer record")
            return False
        
        db = get_database()
        if db is None:
            print(f"[MongoDB] MongoDB not available (connection failed), cannot save transfer record")
            print(f"[MongoDB] Check connection string: {config['connection_string']}")
            return False
        
        collection_name = config.get("collections", {}).get("monitoring", "system_monitoring")
        collection = db[collection_name]
        cart_id = config.get("icu_cart_id", "default_cart_id")
        
        # Create transfer record document (legacy format - all fields at once)
        success = transfer_result.get('success', False)
        transfer_record = {
            'type': 'file_transfer',
            'timestamp': datetime.now().isoformat(),
            'started_at': datetime.now().isoformat(),
            'completed_at': datetime.now().isoformat(),
            'icu_cart_id': cart_id,
            'status': 'success' if success else 'error',
            'success': success,
            'message': transfer_result.get('message', ''),
            'transferred_path': transfer_result.get('transferred_path'),
            'transferred_items': transfer_result.get('transferred_items', []),
            'transferred_files': transfer_result.get('transferred_files', []),
            'files_copied': transfer_result.get('files_copied', 0),
            'files_already_exist': transfer_result.get('files_already_exist', 0),
            'transfer_time_seconds': transfer_result.get('transfer_time_seconds'),
            'connection_type': transfer_result.get('connection_type'),
            'transfer_mode': transfer_result.get('transfer_mode')
        }
        
        print(f"[MongoDB] Saving transfer record to collection '{collection_name}' with cart_id: {cart_id}")
        
        # Insert the transfer record (no upsert needed, each transfer is unique)
        result = collection.insert_one(transfer_record)
        
        if result.inserted_id:
            print(f"[MongoDB]  Saved transfer record to MongoDB (id: {result.inserted_id})")
            return True
        else:
            print(f"[MongoDB]  Failed to save transfer record (no insert_id returned)")
            return False
            
    except Exception as e:
        print(f"[MongoDB]  Error adding transfer record to MongoDB: {e}")
        import traceback
        traceback.print_exc()
        return False


def add_folder_cleanup_record_to_mongodb(date_folder: str, removal_result: Dict[str, Any]) -> bool:
    """
    Add a folder cleanup record to MongoDB as a separate document
    
    Args:
        date_folder: Date folder name (e.g., '11-17-2025')
        removal_result: Removal result dictionary with 'success', 'message', 'removed' keys
        
    Returns:
        bool: True if successful, False otherwise
    """
    try:
        # Check if MongoDB is enabled
        config = get_mongodb_config()
        if not config["enabled"]:
            print(f"[MongoDB] MongoDB is disabled in settings, cannot save folder cleanup record")
            return False
        
        db = get_database()
        if db is None:
            print(f"[MongoDB] MongoDB not available (connection failed), cannot save folder cleanup record")
            print(f"[MongoDB] Check connection string: {config['connection_string']}")
            return False
        
        collection_name = config.get("collections", {}).get("monitoring", "system_monitoring")
        collection = db[collection_name]
        cart_id = config.get("icu_cart_id", "default_cart_id")
        
        # Create folder cleanup record document
        cleanup_record = {
            'type': 'folder_cleanup',
            'timestamp': datetime.now(),
            'icu_cart_id': cart_id,
            'date_folder': date_folder,
            'success': removal_result.get('success', False),
            'message': removal_result.get('message', ''),
            'removed': removal_result.get('removed', False)
        }
        
        print(f"[MongoDB] Saving folder cleanup record to collection '{collection_name}' with cart_id: {cart_id}")
        
        # Insert the cleanup record (each cleanup attempt is a separate document)
        result = collection.insert_one(cleanup_record)
        
        if result.inserted_id:
            print(f"[MongoDB]  Saved folder cleanup record to MongoDB (id: {result.inserted_id}, date_folder: {date_folder})")
            return True
        else:
            print(f"[MongoDB]  Failed to save folder cleanup record (no insert_id returned)")
            return False
            
    except Exception as e:
        print(f"[MongoDB]  Error adding folder cleanup record to MongoDB: {e}")
        import traceback
        traceback.print_exc()
        return False


def get_folder_cleanup_records_from_mongodb(limit: Optional[int] = None) -> List[Dict[str, Any]]:
    """
    Get folder cleanup records from MongoDB (each record is a separate document)
    
    Args:
        limit: Optional limit on number of records to return (newest first). If None, returns all records.
    
    Returns:
        List of folder cleanup records, sorted by timestamp (newest first)
    """
    try:
        db = get_database()
        if db is None:
            print("[MongoDB] MongoDB not available, returning empty folder cleanup records")
            return []
        
        config = get_mongodb_config()
        collection_name = config.get("collections", {}).get("monitoring", "system_monitoring")
        collection = db[collection_name]
        cart_id = config.get("icu_cart_id", "default_cart_id")
        
        # Query all folder_cleanup documents for this cart, sorted by timestamp (newest first)
        query = {"type": "folder_cleanup", "icu_cart_id": cart_id}
        cursor = collection.find(query).sort("timestamp", -1)  # -1 for descending order
        
        if limit:
            cursor = cursor.limit(limit)
        
        # Convert to list and remove MongoDB internal fields
        records = []
        for doc in cursor:
            # Remove MongoDB _id and icu_cart_id fields (icu_cart_id is just for indexing)
            doc.pop("_id", None)
            doc.pop("icu_cart_id", None)
            doc.pop("type", None)  # Remove type since it's always "folder_cleanup"
            records.append(doc)
        
        if records:
            print(f"[MongoDB] Loaded {len(records)} folder cleanup record(s) from MongoDB for {cart_id}")
        
        return records
            
    except Exception as e:
        print(f"[MongoDB] Error getting folder cleanup records from MongoDB: {e}")
        import traceback
        traceback.print_exc()
        return []


def get_folder_cleanup_summary_from_mongodb() -> Dict[str, Any]:
    """
    Get folder cleanup summary statistics from MongoDB
    
    Returns:
        Dictionary with summary statistics: total_attempts, total_removed, total_failed, last_removal, last_attempt
    """
    try:
        records = get_folder_cleanup_records_from_mongodb()
        
        if not records:
            return {
                'total_attempts': 0,
                'total_removed': 0,
                'total_failed': 0,
                'last_removal': None,
                'last_attempt': None,
                'retry_transfer_time': None
            }
        
        # Calculate statistics
        total_attempts = len(records)
        total_removed = sum(1 for r in records if r.get('removed', False))
        total_failed = sum(1 for r in records if not r.get('success', True))
        
        # Get last removal and last attempt
        last_removal = None
        last_attempt = records[0] if records else None  # First record is newest
        
        # Find last successful removal
        for record in records:
            if record.get('removed', False):
                last_removal = record
                break
        
        # Get retry transfer setting from config
        try:
            from config import get_folder_cleanup_retry_transfer_time
            retry_time = get_folder_cleanup_retry_transfer_time()
        except:
            retry_time = "22:00"  # Default fallback
        
        return {
            'total_attempts': total_attempts,
            'total_removed': total_removed,
            'total_failed': total_failed,
            'last_removal': last_removal,
            'last_attempt': last_attempt,
            'retry_transfer_time': retry_time
        }
            
    except Exception as e:
        print(f"[MongoDB] Error getting folder cleanup summary from MongoDB: {e}")
        import traceback
        traceback.print_exc()
        return {
            'total_attempts': 0,
            'total_removed': 0,
            'total_failed': 0,
            'last_removal': None,
            'last_attempt': None,
            'retry_transfer_time': None
        }


def create_operation_task(task_type: str, file_path: str, additional_data: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """
    Create a new operation task record in MongoDB (e.g., for zip operations)
    
    Args:
        task_type: Type of operation task (e.g., "Zip Depth", "Zip RGB")
        file_path: Path to the file/folder being operated on
        additional_data: Optional additional data to include in the task record
        
    Returns:
        str: Task ID if successful, None otherwise
    """
    try:
        import uuid
        
        # Generate unique task ID
        task_id = str(uuid.uuid4())
        
        # Create task record
        task_data = {
            'id': task_id,
            'task_type': task_type,
            'status': 'processing',
            'created_at': datetime.now().isoformat(),
            'started_at': datetime.now().isoformat(),
            'completed_at': None,
            'processing_time_seconds': None,
            'result': None,
            'error': None,
            'progress': 0,
            'file_path': file_path
        }
        
        # Add any additional data
        if additional_data:
            task_data.update(additional_data)
        
        # Save to MongoDB
        if save_task_to_mongodb(task_id, file_path, task_data):
            print(f"[MongoDB] Created operation task record: {task_id} (type: {task_type})")
            return task_id
        else:
            print(f"[MongoDB] Failed to create operation task record for {task_type}")
            return None
            
    except Exception as e:
        print(f"[MongoDB] Error creating operation task: {e}")
        import traceback
        traceback.print_exc()
        return None


def update_operation_task(task_id: str, file_path: str, success: bool, result: Optional[Dict[str, Any]] = None, error: Optional[str] = None) -> bool:
    """
    Update an operation task record in MongoDB with completion status
    
    Args:
        task_id: Task ID to update
        file_path: Path to the file/folder being operated on
        success: Whether the operation was successful
        result: Optional result data (e.g., {'zip_path': '/path/to/file.zip'})
        error: Optional error message if failed
        
    Returns:
        bool: True if successful, False otherwise
    """
    try:
        # Get the existing task data to preserve task_type and other fields
        config = get_mongodb_config()
        if not config["enabled"]:
            return False
        
        db = get_database()
        if db is None:
            return False
        
        collection_name = config.get("collections", {}).get("monitoring", "system_monitoring")
        collection = db[collection_name]
        cart_id = config.get("icu_cart_id", "default_cart_id")
        
        # Find the existing task
        existing_task = collection.find_one({"task_id": task_id, "icu_cart_id": cart_id})
        if not existing_task:
            print(f"[MongoDB] Task {task_id} not found for update")
            return False
        
        # Update task data
        task_data = dict(existing_task)
        task_data['status'] = 'completed' if success else 'failed'
        task_data['completed_at'] = datetime.now().isoformat()
        task_data['progress'] = 100 if success else task_data.get('progress', 0)
        task_data['processing_time_seconds'] = (datetime.now() - datetime.fromisoformat(task_data['started_at'])).total_seconds()
        
        if result:
            task_data['result'] = result
        
        if error:
            task_data['error'] = error
        
        # Remove MongoDB internal fields
        task_data.pop('_id', None)
        task_data.pop('type', None)
        task_data.pop('icu_cart_id', None)
        
        # Save updated task
        if save_task_to_mongodb(task_id, file_path, task_data):
            print(f"[MongoDB] Updated operation task record: {task_id} (status: {task_data['status']})")
            return True
        else:
            print(f"[MongoDB] Failed to update operation task record: {task_id}")
            return False
            
    except Exception as e:
        print(f"[MongoDB] Error updating operation task: {e}")
        import traceback
        traceback.print_exc()
        return False