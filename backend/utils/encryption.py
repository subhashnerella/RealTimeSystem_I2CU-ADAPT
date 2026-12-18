"""
Encryption of recorded data in store-and-transfer mode (issue #5)

Every file kept on the cart is GPG-encrypted (symmetric AES256 with gpg.password, as RGB video
always was) and only the .gpg is copied to the shared drive. A plain file exists only while it is
still being written or read:

    RGB/<seg>.flv                   encrypted by the camera controller at segment end (unchanged)
    Depth/<seg>/<seg>.zip           encrypted as soon as it is built; the AI reads the frames, which
                                    are deleted after processing
    ProcessedOutputs/*.json         encrypted when its AI task finishes (already sent to MongoDB)
    EnvironmentData/<seg>.csv       encrypted when the segment closes, after the MongoDB upload
    AccelerometerData/<name>.*      .gt3x, .csv, arrays and predictions encrypted together after
                                    the accelerometer task

A sweep (startup and every 10 minutes, and before each transfer) encrypts whatever is still plain:
files from before this change, and files whose task failed. Decrypt with decrypt_all.py.
Inference-only mode deletes everything instead and does not encrypt (issue #4).
"""
import glob
import os
import subprocess
import threading
import time
import zipfile
from typing import Iterable, List, Optional, Set

from config import get_base_recordings_dir, get_gpg_password, is_inference_only

GPG_SUFFIX = ".gpg"

# AI results and Thunderboard CSVs are finished (written and sent to MongoDB) after this long
FINISHED_RESULT_AGE_SECONDS = 600

# Anything else still plain after this long, with no AI task on it, was left behind
LEFTOVER_AGE_SECONDS = 3600

# A depth zip is complete once it has not changed for this long
ZIP_SETTLE_SECONDS = 120

_file_lock = threading.RLock()
_sweep_lock = threading.Lock()


def _gpg(args: List[str]) -> subprocess.CompletedProcess:
    # Same invocation as the RGB video encryption in controllers/amcrest.py
    return subprocess.run(
        ["gpg", "--batch", "--yes", "--passphrase", get_gpg_password(), *args],
        capture_output=True, text=True, shell=True,
    )


def encrypt_file(path: str) -> bool:
    """Encrypt path to path.gpg, then delete path. True if path.gpg now holds it."""
    if path.endswith(GPG_SUFFIX):
        return True
    target = path + GPG_SUFFIX
    partial = target + ".part"  # never matches *.gpg, so a half-written file is never transferred
    with _file_lock:
        if not os.path.isfile(path):
            return os.path.isfile(target)
        try:
            result = _gpg(["--symmetric", "--cipher-algo", "AES256", "-o", partial, path])
            if result.returncode != 0 or not os.path.isfile(partial) or os.path.getsize(partial) == 0:
                print(f"[Encryption] Failed to encrypt {path}: {result.stderr.strip()}")
                if os.path.exists(partial):
                    os.remove(partial)
                return False
            source = os.stat(path)
            os.replace(partial, target)
            os.utime(target, (source.st_atime, source.st_mtime))  # Keep the recording's time
            os.remove(path)
            return True
        except Exception as e:
            print(f"[Encryption] Failed to encrypt {path}: {e}")
            try:
                if os.path.exists(partial):
                    os.remove(partial)
            except OSError:
                pass
            return False


def decrypt_file(path: str) -> Optional[str]:
    """Decrypt path (*.gpg) next to itself and delete the .gpg. Returns the plain path, or None."""
    if not path.endswith(GPG_SUFFIX):
        return path
    plain = path[:-len(GPG_SUFFIX)]
    stem, ext = os.path.splitext(plain)
    partial = f"{stem}.part{ext}.tmp"  # not *.json / *.csv / *.gt3x, so nothing picks it up early
    with _file_lock:
        if not os.path.isfile(path):
            return plain if os.path.isfile(plain) else None
        try:
            result = _gpg(["-o", partial, "-d", path])
            if result.returncode != 0 or not os.path.isfile(partial):
                print(f"[Encryption] Failed to decrypt {path}: {result.stderr.strip()}")
                if os.path.exists(partial):
                    os.remove(partial)
                return None
            source = os.stat(path)
            os.replace(partial, plain)
            os.utime(plain, (source.st_atime, source.st_mtime))  # Keep the recording's time
            os.remove(path)
            return plain
        except Exception as e:
            print(f"[Encryption] Failed to decrypt {path}: {e}")
            return None


def encrypt_files(paths: Iterable[str]) -> int:
    """Encrypt each existing plain file; returns how many were encrypted"""
    count = 0
    for path in paths:
        if path and not path.endswith(GPG_SUFFIX) and os.path.isfile(path) and encrypt_file(path):
            count += 1
    return count


# --- What belongs together -------------------------------------------------------------

def _accelerometer_stem(name: str) -> str:
    """'TAS1_predictions_20261118_100000.json' and 'TAS1.gt3x' -> 'TAS1'"""
    if name.endswith(GPG_SUFFIX):
        name = name[:-len(GPG_SUFFIX)]
    for marker in ("_predictions_", "_probabilities_"):
        if marker in name:
            return name.split(marker, 1)[0]
    return os.path.splitext(name)[0]


def accelerometer_files(folder: str, stem: str) -> List[str]:
    """Plain files of one ActiGraph recording: .gt3x, .csv, predictions, arrays"""
    return [
        os.path.join(folder, name) for name in os.listdir(folder)
        if not name.endswith(GPG_SUFFIX) and _accelerometer_stem(name) == stem
        and os.path.isfile(os.path.join(folder, name))
    ]


def encrypt_task_outputs(task_type: str, file_path: Optional[str], result) -> int:
    """
    Called when an AI task finishes in store-and-transfer mode, before its transfer: encrypt
    its inference file and, for an accelerometer task, the whole ActiGraph recording.
    """
    if is_inference_only():
        return 0
    paths = []
    output = result.get("output_data_file") if isinstance(result, dict) else None
    if output:
        paths.append(output)
    if task_type == "Accelerometer" and file_path and os.path.isfile(file_path):
        folder = os.path.dirname(file_path)
        paths += accelerometer_files(folder, _accelerometer_stem(os.path.basename(file_path)))
    count = encrypt_files(paths)
    if count:
        print(f"[Encryption] Encrypted {count} file(s) from {task_type} task on {file_path}")
    return count


# --- Sweep --------------------------------------------------------------------------------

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


def _tracked_paths() -> Set[str]:
    """Files and folders an AI task is queued for or running on"""
    try:
        from utils.task_manager import get_task_manager
        return {os.path.normcase(p) for p in get_task_manager().processing_files}
    except Exception:
        return set()


def _is_tracked(path: str, tracked: Set[str]) -> bool:
    return os.path.normcase(os.path.abspath(path)) in tracked


def _active_thunderboard_csv() -> Optional[str]:
    try:
        import routes.thunderboard as thunderboard_route
        thunderboard = thunderboard_route.thunderboard_manager
        if thunderboard is not None and thunderboard.csv_file is not None:
            return os.path.normcase(os.path.abspath(thunderboard.csv_file_path))
    except Exception:
        pass
    return None


def _recording_now() -> bool:
    try:
        from utils.storage_mode import recording_now
        return bool(recording_now())
    except Exception:
        return True  # Unknown: treat as recording, so nothing in progress is touched


def _zip_member_count(zip_path: str) -> Optional[int]:
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            return len([n for n in zf.namelist() if n and not n.endswith("/")])
    except Exception:
        return None


def _sweep_depth(depth_root: str, tracked: Set[str], recording: bool) -> int:
    from utils.depth_frames import is_depth_frame

    count = 0
    for segment in sorted(glob.glob(os.path.join(depth_root, "*"))):
        if not os.path.isdir(segment):
            continue
        name = os.path.basename(segment)
        names = os.listdir(segment)
        frames = [n for n in names if is_depth_frame(n)]
        zip_path = os.path.join(segment, f"{name}.zip")
        archive = zip_path + GPG_SUFFIX

        # A finished zip that holds every frame present: encrypt it
        if os.path.isfile(zip_path) and _age(zip_path) >= ZIP_SETTLE_SECONDS:
            members = _zip_member_count(zip_path)
            if members is not None and members >= len(frames) and encrypt_file(zip_path):
                count += 1

        leftover = not recording and not _is_tracked(segment, tracked) and _age(segment) >= LEFTOVER_AGE_SECONDS
        if frames and leftover:
            if not os.path.exists(archive) and not os.path.exists(zip_path):
                # Never zipped (the zip step failed): zip it now so the frames can go
                try:
                    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                        for frame in sorted(frames):
                            zf.write(os.path.join(segment, frame), arcname=frame)
                    if encrypt_file(zip_path):
                        count += 1
                except Exception as e:
                    print(f"[Encryption] Could not zip leftover depth segment {segment}: {e}")
            if os.path.exists(archive):
                # The frames are in the encrypted zip; the AI is done with them or failed on them
                for frame in frames:
                    try:
                        os.remove(os.path.join(segment, frame))
                    except OSError as e:
                        print(f"[Encryption] Could not delete depth frame {frame}: {e}")
                print(f"[Encryption] Deleted {len(frames)} plain depth frame(s) kept in {archive}")

        if leftover:
            # Anything else plain in the segment folder
            others = [os.path.join(segment, n) for n in os.listdir(segment)
                      if not n.endswith(GPG_SUFFIX) and not n.endswith(".part") and not is_depth_frame(n)
                      and n != f"{name}.zip"]
            count += encrypt_files(others)
    return count


def encrypt_day_folder(day_dir: str) -> int:
    """
    Encrypt every finished plain file in one day folder (store-and-transfer mode only).
    Returns how many files were encrypted.
    """
    if is_inference_only() or not os.path.isdir(day_dir):
        return 0
    tracked = _tracked_paths()
    recording = _recording_now()
    active_csv = _active_thunderboard_csv()
    count = 0

    def finished(path: str, min_age: float) -> bool:
        return not _is_tracked(path, tracked) and _age(path) >= min_age

    def plain_files(folder: str) -> List[str]:
        if not os.path.isdir(folder):
            return []
        return [os.path.join(root, n) for root, _, files in os.walk(folder) for n in files
                if not n.endswith(GPG_SUFFIX) and not n.endswith(".part") and not n.endswith(".tmp")]

    # RGB: the camera controller encrypts each video; this catches the ones it missed
    for path in plain_files(os.path.join(day_dir, "RGB")):
        if path.endswith(".flv") and os.path.exists(path + GPG_SUFFIX):
            continue  # Encrypted copy exists; the plain video is deleted after its AI task
        video = path[:-len("_timestamps.json")] + ".flv" if path.endswith("_timestamps.json") else path
        if not recording and not _is_tracked(video, tracked) and finished(path, LEFTOVER_AGE_SECONDS):
            count += encrypt_files([path])

    count += _sweep_depth(os.path.join(day_dir, "Depth"), tracked, recording)

    for path in plain_files(os.path.join(day_dir, "ProcessedOutputs")):
        min_age = FINISHED_RESULT_AGE_SECONDS if path.endswith(".json") else LEFTOVER_AGE_SECONDS
        if finished(path, min_age):
            count += encrypt_files([path])

    for path in plain_files(os.path.join(day_dir, "EnvironmentData")):
        if os.path.normcase(os.path.abspath(path)) != active_csv and finished(path, FINISHED_RESULT_AGE_SECONDS):
            count += encrypt_files([path])

    accel_dir = os.path.join(day_dir, "AccelerometerData")
    stems = {_accelerometer_stem(os.path.basename(p)) for p in plain_files(accel_dir)}
    for stem in sorted(stems):
        group = accelerometer_files(accel_dir, stem)
        if not group:
            continue
        has_predictions = bool(
            glob.glob(os.path.join(accel_dir, glob.escape(stem) + "_predictions_*.json"))
            + glob.glob(os.path.join(accel_dir, glob.escape(stem) + "_predictions_*.json" + GPG_SUFFIX))
        )
        csv_path = os.path.join(accel_dir, stem + ".csv")
        newest_age = min(_age(p) for p in group)
        if _is_tracked(csv_path, tracked):
            continue  # The accelerometer model is still running on it
        if (has_predictions and newest_age >= FINISHED_RESULT_AGE_SECONDS) or newest_age >= LEFTOVER_AGE_SECONDS:
            count += encrypt_files(group)

    if count:
        print(f"[Encryption] Encrypted {count} plain file(s) in {day_dir}")
    return count


def encrypt_all_day_folders() -> int:
    """Sweep every day folder (store-and-transfer mode). One sweep at a time."""
    import re
    if is_inference_only():
        return 0
    if not _sweep_lock.acquire(blocking=False):
        return 0
    try:
        base = get_base_recordings_dir()
        if not os.path.isdir(base):
            return 0
        pattern = re.compile(r"^\d{2}-\d{2}-\d{4}$")
        total = 0
        for name in sorted(os.listdir(base)):
            day_dir = os.path.join(base, name)
            if pattern.match(name) and os.path.isdir(day_dir):
                total += encrypt_day_folder(day_dir)
        return total
    finally:
        _sweep_lock.release()
