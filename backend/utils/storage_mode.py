"""
Storage modes (issue #4)

UF Health IT does not allow data to be kept on the cart computer. Both modes record into the
same dated folders under base_recordings_dir; they differ in what happens afterwards.

inference_only (default)
    Every recording on this PC is deleted once its inference is confirmed in MongoDB. That
    includes recordings made before the cart was switched to this mode. Nothing is encrypted,
    zipped or sent to the shared drive. A recording whose inference failed is deleted too.
    While MongoDB cannot be reached, recordings and their inference wait on the cart and are
    retried every 10 minutes.

local_transfer
    Recordings are kept on this PC and copied to the shared drive (the original behaviour).

How a recording is matched to its inference, per day folder:
    RGB/<seg>.flv, .flv.gpg, _timestamps.json   <->  ProcessedOutputs/rgb_analysis_<seg>.json
    Depth/<seg>/                                 <->  ProcessedOutputs/depth_analysis_<seg>.json
    AccelerometerData/<name>.gt3x, .csv, .npy    <->  AccelerometerData/<name>_predictions_*.json
    EnvironmentData/<seg>.csv                    is itself uploaded (Thunderboard readings)
"""
import glob
import json
import os
import re
import shutil
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

from config import (
    SETTINGS_FILE,
    STORAGE_MODES,
    STORAGE_MODE_INFERENCE_ONLY,
    get_base_recordings_dir,
    get_configured_storage_mode,
    get_date_folder,
    get_storage_mode,
    is_inference_only,
    load_settings,
    reload_settings,
)

CLEANUP_INTERVAL_SECONDS = 600

# Inference files younger than this are left to the task that just wrote them (it uploads and
# deletes right away), and a younger Thunderboard CSV may still be being written
SETTLE_MIN_AGE_SECONDS = 600

# A recording with no inference and no AI task, unchanged for this long, was left behind
# (restart, or a failed run before the switch) and is queued for inference again
ORPHAN_MIN_AGE_SECONDS = 900

# Leftover recordings are queued a few at a time so they never hold up live segments
MAX_PENDING_TASKS_FOR_ORPHANS = 4

_DATE_FOLDER_PATTERN = re.compile(r"^\d{2}-\d{2}-\d{4}$")

_settings_write_lock = threading.Lock()
_unit_lock = threading.RLock()       # one recording is settled (uploaded, then deleted) at a time
_cleanup_lock = threading.Lock()     # one cleanup pass at a time
_worker_thread: Optional[threading.Thread] = None
_worker_stop = threading.Event()
_last_cleanup: Dict[str, Any] = {}


# --- Mode --------------------------------------------------------------------------------

def mongodb_enabled() -> bool:
    return bool((load_settings().get("mongodb", {}) or {}).get("enabled", False))


def save_storage_mode(mode: str) -> None:
    """
    Persist storage.mode in settings.json. Only that key is written, so the defaults merged in
    by config.load_settings are not copied into the file. Raises ValueError for an unknown mode,
    or inference_only while MongoDB is disabled. The caller checks that nothing is recording.
    """
    if mode not in STORAGE_MODES:
        raise ValueError(f"Unknown storage mode '{mode}'. Use one of: {', '.join(STORAGE_MODES)}")
    if mode == STORAGE_MODE_INFERENCE_ONLY and not mongodb_enabled():
        raise ValueError(
            "Inference-only mode deletes recordings once their inference is in MongoDB, "
            "but mongodb.enabled is false in settings.json"
        )

    with _settings_write_lock:
        raw: Dict[str, Any] = {}
        if os.path.exists(SETTINGS_FILE):
            with open(SETTINGS_FILE, "r", encoding="utf-8-sig") as f:
                raw = json.load(f)
        storage = raw.get("storage")
        if not isinstance(storage, dict):
            storage = {}
        storage["mode"] = mode
        raw["storage"] = storage

        temp_path = SETTINGS_FILE + ".tmp"
        with open(temp_path, "w", encoding="utf-8") as f:
            json.dump(raw, f, indent=2, ensure_ascii=False)
        os.replace(temp_path, SETTINGS_FILE)
        reload_settings()

    print(f"[Storage Mode] Storage mode set to '{mode}'")
    if mode == STORAGE_MODE_INFERENCE_ONLY:
        request_cleanup()  # Start on recordings made before the switch right away


# --- Files of one recording --------------------------------------------------------------

def _remove(path: str) -> bool:
    for attempt in (1, 2):
        try:
            if os.path.isdir(path):
                shutil.rmtree(path)
            elif os.path.exists(path):
                os.remove(path)
            return True
        except OSError as e:
            if attempt == 1:
                time.sleep(5)  # Antivirus or a late writer can hold a file briefly
            else:
                print(f"[Storage Mode] Could not delete {path}: {e}")
    return False


def recording_files(path: str) -> List[str]:
    """
    Every file belonging to a recording, plain and encrypted (.gpg, issue #5), given its video,
    depth folder or accelerometer CSV (either form)
    """
    if os.path.isdir(path):
        return [path]
    if path.endswith(".gpg"):
        path = path[:-len(".gpg")]
    stem, ext = os.path.splitext(path)
    ext = ext.lower()
    encrypted: List[str] = []
    if ext == ".flv":
        files = [stem + ".flv", stem + "_timestamps.json"]
    elif ext in (".csv", ".gt3x") and os.path.basename(os.path.dirname(path)) == "AccelerometerData":
        folder, name = os.path.dirname(path), glob.escape(os.path.basename(stem))
        files = [stem + ".csv", stem + ".gt3x"]
        for pattern in ("_predictions_*.npy", "_probabilities_*.npy"):
            files += glob.glob(os.path.join(folder, name + pattern))
            encrypted += glob.glob(os.path.join(folder, name + pattern + ".gpg"))
    else:
        files = [path]
    return list(dict.fromkeys(files + [f + ".gpg" for f in files] + encrypted))


def _recording_for_inference(inference_path: str) -> List[str]:
    """The recording an inference file was made from (see the table at the top)"""
    folder = os.path.dirname(inference_path)
    day_dir = os.path.dirname(folder)
    name = os.path.basename(inference_path)
    if name.startswith("rgb_analysis_") and name.endswith(".json"):
        return recording_files(os.path.join(day_dir, "RGB", name[len("rgb_analysis_"):-len(".json")] + ".flv"))
    if name.startswith("depth_analysis_") and name.endswith(".json"):
        return [os.path.join(day_dir, "Depth", name[len("depth_analysis_"):-len(".json")])]
    if "_predictions_" in name and name.endswith(".json"):
        return recording_files(os.path.join(folder, name.rsplit("_predictions_", 1)[0] + ".csv"))
    return []  # Environment CSV: the readings are the upload itself


def _uploader_for(path: str):
    from utils import mongodb

    name = os.path.basename(path)
    folder = os.path.basename(os.path.dirname(path))
    if name.endswith(".json"):
        if name.startswith("rgb_analysis_"):
            return mongodb.save_rgb_processed_output
        if name.startswith("depth_analysis_"):
            return mongodb.save_depth_processed_output
        if folder == "AccelerometerData" and "_predictions_" in name:
            return mongodb.save_accelerometer_predictions
    elif name.endswith(".csv") and folder == "EnvironmentData":
        return mongodb.save_environment_data
    return None


def _has_nothing_to_upload(path: str) -> bool:
    """Inference with no frames or windows, or a CSV with only a header: MongoDB rejects these"""
    try:
        if path.endswith(".csv"):
            with open(path, "r", encoding="utf-8") as f:
                return sum(1 for line in f if line.strip()) <= 1
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        records = data.get("frames", data.get("windows"))
        return isinstance(records, list) and len(records) == 0
    except (OSError, ValueError):
        return False  # Unreadable: keep it rather than delete something we could not check


def settle(inference_path: str, extra_files: Optional[List[str]] = None, already_saved: bool = False) -> bool:
    """
    Make sure an inference file (or Thunderboard CSV) is in MongoDB, then delete it together with
    the recording it came from. Returns False, deleting nothing, while MongoDB has not confirmed it.
    """
    uploader = _uploader_for(inference_path)
    if uploader is None:
        print(f"[Storage Mode] Not an inference file: {inference_path}")
        return False

    with _unit_lock:
        if not os.path.isfile(inference_path):
            return True  # Already settled

        if already_saved:
            confirmed = True
        elif _has_nothing_to_upload(inference_path):
            print(f"[Storage Mode] {inference_path} has no frames or readings; nothing to upload")
            confirmed = True
        else:
            try:
                confirmed = bool(uploader(inference_path))
            except Exception as e:
                print(f"[Storage Mode] Upload of {inference_path} failed: {e}")
                confirmed = False

        if not confirmed:
            print(f"[Storage Mode] {inference_path} not confirmed by MongoDB; recording kept and retried")
            return False

        files = _recording_for_inference(inference_path) + list(extra_files or [])
        for path in files:
            _remove(path)
        _remove(inference_path)
        print(f"[Storage Mode] Inference in MongoDB; deleted {inference_path} and its recording")
        return True


def finalize_task(file_path: str, result: Any) -> None:
    """
    Called by the TaskManager when an AI task created in inference-only mode ends. With an
    inference file: upload it if the pipeline could not, then delete it and the recording. With
    none (the AI failed or found nothing), the recording is deleted: it will never have inference.
    """
    try:
        output = result.get("output_data_file") if isinstance(result, dict) else None
        if output and os.path.isfile(output):
            settle(output, recording_files(file_path), already_saved=bool(result.get("mongodb_saved")))
        else:
            with _unit_lock:
                for path in recording_files(file_path):
                    _remove(path)
            print(f"[Storage Mode] No inference for {file_path}; recording deleted")
    except Exception as e:
        print(f"[Storage Mode] Finalizing {file_path} failed: {e}")
        import traceback
        traceback.print_exc()


# --- Cleanup pass over every day folder ----------------------------------------------------

def _age(path: str) -> float:
    try:
        if os.path.isdir(path):
            # Newest file inside; the folder's own time also changes when a file is encrypted or deleted
            times = [os.path.getmtime(os.path.join(root, f)) for root, _, files in os.walk(path) for f in files]
            newest = max(times) if times else os.path.getmtime(path)
        else:
            newest = os.path.getmtime(path)
        return time.time() - newest
    except (OSError, ValueError):
        return 0.0


def _day_folders() -> List[str]:
    base = get_base_recordings_dir()
    if not os.path.isdir(base):
        return []
    return [
        os.path.join(base, name)
        for name in sorted(os.listdir(base))
        if _DATE_FOLDER_PATTERN.match(name) and os.path.isdir(os.path.join(base, name))
    ]


def recording_now() -> List[str]:
    """What is recording, from the camera and Thunderboard managers the routes hold"""
    reasons = []
    try:
        import routes.cameras as cameras_route
        seen = set()
        for camera_id, manager in (cameras_route.camera_managers or {}).items():
            if id(manager) in seen:  # femtomega and realsense can be the same manager
                continue
            seen.add(id(manager))
            status = getattr(manager.recording_status, "value", manager.recording_status)
            if status in ("recording", "paused"):
                reasons.append(f"{camera_id} is {status}")
        import routes.thunderboard as thunderboard_route
        thunderboard = thunderboard_route.thunderboard_manager  # None until first used
        if thunderboard is not None and thunderboard.is_streaming and thunderboard.csv_file is not None:
            reasons.append("Thunderboard is recording environment data")
    except Exception as e:
        reasons.append(f"could not read recording state ({e})")
    return reasons


def _active_thunderboard_csv() -> Optional[str]:
    try:
        import routes.thunderboard as thunderboard_route
        thunderboard = thunderboard_route.thunderboard_manager
        if thunderboard is not None and thunderboard.csv_file is not None:
            return os.path.abspath(thunderboard.csv_file_path)
    except Exception:
        pass
    return None


class _Orphans:
    """Queues recordings that have no inference and no AI task, a few at a time"""

    def __init__(self):
        from utils.task_manager import get_task_manager
        self.task_manager = get_task_manager()
        self.queued = 0

    def is_tracked(self, path: str) -> bool:
        return os.path.abspath(path) in self.task_manager.processing_files

    def room(self) -> bool:
        pending = self.task_manager.get_task_queue_status()["pending_count"]
        return pending < MAX_PENDING_TASKS_FOR_ORPHANS

    def queue(self, func, *args) -> bool:
        if not self.room():
            return False
        print(f"[Storage Mode] Queuing inference for leftover recording {args[0]}")
        self.task_manager.create_task(func, *args)
        self.queued += 1
        return True


def _settle_ready(paths: List[str], stats: Dict[str, int], active_csv: Optional[str] = None) -> None:
    for path in paths:
        if active_csv and os.path.abspath(path) == active_csv:
            continue
        if _age(path) < SETTLE_MIN_AGE_SECONDS:
            continue
        if settle(path):
            stats["deleted"] += 1
        else:
            stats["waiting_for_mongodb"] += 1


def _handle_orphans(day_dir: str, orphans: _Orphans, stats: Dict[str, int]) -> None:
    from utils.depth_frames import is_depth_frame
    from utils import mongodb

    outputs = os.path.join(day_dir, "ProcessedOutputs")

    def leftover(path: str) -> bool:
        return not orphans.is_tracked(path) and _age(path) >= ORPHAN_MIN_AGE_SECONDS

    # RGB
    for video in glob.glob(os.path.join(day_dir, "RGB", "*.flv")):
        segment = os.path.splitext(os.path.basename(video))[0]
        if os.path.exists(os.path.join(outputs, f"rgb_analysis_{segment}.json")):
            continue  # Settled with its inference
        if not leftover(video):
            stats["waiting_for_inference"] += 1
            continue
        from ai.face_pipeline import process_video
        from utils.ai_config import get_ai_processing_params
        include_mesh = get_ai_processing_params()["include_mesh_landmarks"]
        if not orphans.queue(process_video, video, outputs, False, True, include_mesh):
            stats["waiting_for_inference"] += 1
    for encrypted in glob.glob(os.path.join(day_dir, "RGB", "*.flv.gpg")):
        video = encrypted[:-len(".gpg")]
        segment = os.path.splitext(os.path.basename(video))[0]
        if os.path.exists(video) or os.path.exists(os.path.join(outputs, f"rgb_analysis_{segment}.json")):
            continue  # Handled with the video or its inference
        _delete_if_in_mongodb("rgb", encrypted, recording_files(encrypted), mongodb, stats)

    # Depth
    depth_root = os.path.join(day_dir, "Depth")
    for folder in sorted(glob.glob(os.path.join(depth_root, "*"))):
        if not os.path.isdir(folder):
            continue
        segment = os.path.basename(folder)
        if os.path.exists(os.path.join(outputs, f"depth_analysis_{segment}.json")):
            continue
        has_frames = any(is_depth_frame(n) for n in os.listdir(folder))
        if has_frames:
            if not leftover(folder):
                stats["waiting_for_inference"] += 1
                continue
            from ai.depth_pipeline import process_depth_folder
            if not orphans.queue(process_depth_folder, folder, outputs, False):
                stats["waiting_for_inference"] += 1
        elif not any(files for _, _, files in os.walk(folder)):
            _remove(folder)  # Empty segment folder
        else:
            _delete_if_in_mongodb("depth", folder, [folder], mongodb, stats)

    # Accelerometer: a CSV converted from a GT3X, with no predictions yet (GT3X conversion is the
    # watcher's job). A CSV with no GT3X beside it was not made by the backend and may not be in
    # the format the model reads; it is left alone rather than risk deleting it after a failed run.
    accel_dir = os.path.join(day_dir, "AccelerometerData")
    for csv_path in glob.glob(os.path.join(accel_dir, "*.csv")):
        name = os.path.splitext(os.path.basename(csv_path))[0]
        if not os.path.exists(os.path.join(accel_dir, name + ".gt3x")):
            continue
        if glob.glob(os.path.join(accel_dir, glob.escape(name) + "_predictions_*.json")):
            continue
        if not leftover(csv_path):
            stats["waiting_for_inference"] += 1
            continue
        from ai.accelerometer_pipeline import process_accelerometer_file
        if not orphans.queue(process_accelerometer_file, csv_path):
            stats["waiting_for_inference"] += 1
    for gt3x in glob.glob(os.path.join(accel_dir, "*.gt3x")):
        if not os.path.exists(os.path.splitext(gt3x)[0] + ".csv"):
            stats["waiting_for_inference"] += 1


def _delete_if_in_mongodb(kind: str, raw_path: str, files: List[str], mongodb, stats: Dict[str, int]) -> None:
    """For a recording that can no longer be processed (only the .gpg or .zip is left)"""
    found = mongodb.has_processed_output(kind, raw_path)
    if found:
        with _unit_lock:
            for path in files:
                _remove(path)
        print(f"[Storage Mode] Inference for {raw_path} is in MongoDB; recording deleted")
        stats["deleted"] += 1
    elif found is None:
        stats["waiting_for_mongodb"] += 1
    else:
        print(f"[Storage Mode] No inference anywhere for {raw_path}; kept (cannot be processed again)")
        stats["without_inference"] += 1


def _remove_if_empty(day_dir: str) -> None:
    if os.path.basename(day_dir) == get_date_folder():
        return  # Today's subfolders must stay while recording
    if not any(files for _, _, files in os.walk(day_dir)):
        _remove(day_dir)


def _decrypt_from_store_and_transfer(day_dir: str) -> None:
    """
    Store-and-transfer mode keeps AI results, Thunderboard CSVs and ActiGraph files encrypted
    (issue #5). Decrypt them so they can be uploaded and then deleted like any other. Video and
    depth zips stay encrypted: they are deleted with their inference, never uploaded.
    """
    from utils.encryption import decrypt_file

    accel_dir = os.path.join(day_dir, "AccelerometerData")
    encrypted = (
        glob.glob(os.path.join(day_dir, "ProcessedOutputs", "*.json.gpg"))
        + glob.glob(os.path.join(day_dir, "EnvironmentData", "*.csv.gpg"))
        # CSV before GT3X, so the GT3X watcher does not convert a GT3X whose CSV is still encrypted
        + glob.glob(os.path.join(accel_dir, "*.csv.gpg"))
        + glob.glob(os.path.join(accel_dir, "*_predictions_*.json.gpg"))
        + glob.glob(os.path.join(accel_dir, "*.gt3x.gpg"))
    )
    for path in encrypted:
        decrypt_file(path)


def run_cleanup() -> Optional[Dict[str, Any]]:
    """
    One pass over every day folder in inference-only mode: settle every inference file
    (upload if needed, then delete it and its recording), upload finished Thunderboard CSVs,
    queue inference for recordings that have none, and remove emptied past day folders.
    """
    global _last_cleanup
    if not is_inference_only():
        return None
    if not _cleanup_lock.acquire(blocking=False):
        return None  # A pass is already running
    try:
        stats = {"deleted": 0, "waiting_for_mongodb": 0, "waiting_for_inference": 0, "without_inference": 0}
        active_csv = _active_thunderboard_csv()
        recording = recording_now()
        orphans = _Orphans()

        for day_dir in _day_folders():
            _decrypt_from_store_and_transfer(day_dir)
            _settle_ready(
                glob.glob(os.path.join(day_dir, "ProcessedOutputs", "rgb_analysis_*.json"))
                + glob.glob(os.path.join(day_dir, "ProcessedOutputs", "depth_analysis_*.json"))
                + glob.glob(os.path.join(day_dir, "AccelerometerData", "*_predictions_*.json")),
                stats,
            )
            _settle_ready(glob.glob(os.path.join(day_dir, "EnvironmentData", "*.csv")), stats, active_csv)
            if not recording:
                # While recording, the newest files belong to live segments; look again later
                _handle_orphans(day_dir, orphans, stats)
            _remove_if_empty(day_dir)

        stats["queued_for_inference"] = orphans.queued
        stats["checked_at"] = datetime.now().isoformat()
        _last_cleanup = stats
        if any(stats[k] for k in ("deleted", "waiting_for_mongodb", "without_inference", "queued_for_inference")):
            print(f"[Storage Mode] Cleanup: {stats}")
        return stats
    finally:
        _cleanup_lock.release()


def request_cleanup() -> None:
    """Run a cleanup pass now, in the background"""
    threading.Thread(target=_safe_cleanup, daemon=True, name="StorageModeCleanupNow").start()


def _safe_cleanup() -> None:
    try:
        if is_inference_only():
            run_cleanup()
        else:
            # Store-and-transfer mode: encrypt whatever is still plain (issue #5)
            from utils.encryption import encrypt_all_day_folders
            encrypt_all_day_folders()
    except Exception as e:
        print(f"[Storage Mode] Cleanup failed: {e}")
        import traceback
        traceback.print_exc()


def _worker() -> None:
    while True:
        _safe_cleanup()
        if _worker_stop.wait(CLEANUP_INTERVAL_SECONDS):
            return


def start_storage_mode_worker() -> None:
    """
    At startup and every 10 minutes: in inference-only mode delete recordings whose inference is
    in MongoDB; in store-and-transfer mode encrypt finished plain files
    """
    global _worker_thread
    configured, effective = get_configured_storage_mode(), get_storage_mode()
    if configured != effective:
        print(f"[Storage Mode] WARNING: storage.mode is '{configured}' but MongoDB is disabled, "
              f"so recordings are kept and transferred ('{effective}') until mongodb.enabled is true")
    if _worker_thread and _worker_thread.is_alive():
        return
    _worker_stop.clear()
    _worker_thread = threading.Thread(target=_worker, daemon=True, name="StorageModeCleanup")
    _worker_thread.start()
    print(f"[Storage Mode] Mode: {effective}. Every {CLEANUP_INTERVAL_SECONDS // 60} minutes: "
          f"{'delete recordings whose inference is in MongoDB' if effective == STORAGE_MODE_INFERENCE_ONLY else 'encrypt finished plain files'}")


def stop_storage_mode_worker() -> None:
    global _worker_thread
    _worker_stop.set()
    _worker_thread = None


# --- Status ------------------------------------------------------------------------------

def get_storage_status() -> Dict[str, Any]:
    """Mode and the last cleanup's counts, for the API, the UI and the status sent to MongoDB"""
    return {
        "mode": get_storage_mode(),
        "configured_mode": get_configured_storage_mode(),
        "modes": list(STORAGE_MODES),
        "mongodb_enabled": mongodb_enabled(),
        "last_cleanup": dict(_last_cleanup) if is_inference_only() else None,
    }
