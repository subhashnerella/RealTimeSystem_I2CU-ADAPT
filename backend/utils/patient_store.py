"""
The cart's patient records (current patient and history), kept encrypted on this PC.

The file is encrypted with Windows DPAPI (machine scope): it can only be read on this PC, so a copy
of the logs folder or of the disk does not reveal patient IDs. A plain current_patient.json left by
an older version is encrypted on first use and then deleted.

Everything that reads or writes patient records goes through load() and save().
"""
import json
import os
import threading
from datetime import datetime
from typing import Any, Dict, Optional

try:
    import pywintypes  # noqa: F401  (loads the pywin32 DLLs; win32crypt can fail without it)
    import win32crypt
except ImportError:  # not on Windows (development): falls back to a plain file
    win32crypt = None

_backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOGS_DIR = os.path.join(_backend_dir, "logs")
ENCRYPTED_FILE = os.path.join(LOGS_DIR, "current_patient.dat")
LEGACY_PLAIN_FILE = os.path.join(LOGS_DIR, "current_patient.json")

_CRYPTPROTECT_UI_FORBIDDEN = 0x1
_CRYPTPROTECT_LOCAL_MACHINE = 0x4  # the service and a signed-in user run as different accounts
_DESCRIPTION = "I2CU patient records"

_lock = threading.RLock()


def empty_patient() -> Dict[str, str]:
    return {"patient_id": "", "enrolled_time": "", "discharge_time": "", "timestamp": datetime.now().isoformat()}


def _normalize(data: Any) -> Dict[str, Any]:
    """The current layout, also from the old flat layout ({patient_id, enrolled_time, ...})."""
    if not isinstance(data, dict):
        data = {}
    if "current_patient" not in data:
        flat = data
        data = {
            "current_patient": {
                "patient_id": flat.get("patient_id", ""),
                "enrolled_time": flat.get("enrolled_time", ""),
                "discharge_time": flat.get("discharge_time", ""),
                "timestamp": flat.get("timestamp", datetime.now().isoformat()),
            },
            "patient_history": [],
        }
        if flat.get("patient_name"):
            data["patient_name"] = flat["patient_name"]
    if not isinstance(data.get("current_patient"), dict):
        data["current_patient"] = empty_patient()
    if not isinstance(data.get("patient_history"), list):
        data["patient_history"] = []
    return data


def _protect(plain: bytes) -> bytes:
    return win32crypt.CryptProtectData(
        plain, _DESCRIPTION, None, None, None, _CRYPTPROTECT_UI_FORBIDDEN | _CRYPTPROTECT_LOCAL_MACHINE
    )


def _unprotect(blob: bytes) -> bytes:
    _, plain = win32crypt.CryptUnprotectData(blob, None, None, None, _CRYPTPROTECT_UI_FORBIDDEN)
    return plain


def _write_atomic(path: str, content: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    partial = path + ".part"
    with open(partial, "wb") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    os.replace(partial, path)


def save(data: Dict[str, Any]) -> None:
    """Replace the stored patient records. Raises if they could not be written."""
    data = _normalize(data)
    plain = json.dumps(data, indent=2).encode("utf-8")
    with _lock:
        if win32crypt is None:
            print("[PatientStore] Warning: pywin32 not available; patient records are stored unencrypted")
            _write_atomic(LEGACY_PLAIN_FILE, plain)
            return
        _write_atomic(ENCRYPTED_FILE, _protect(plain))
        if os.path.exists(LEGACY_PLAIN_FILE):
            os.remove(LEGACY_PLAIN_FILE)


def load() -> Dict[str, Any]:
    """The patient records: {"current_patient": {...}, "patient_history": [...]}. Raises if a stored
    file exists but cannot be read, so it is never silently replaced by an empty one."""
    with _lock:
        if win32crypt is not None and os.path.exists(ENCRYPTED_FILE):
            with open(ENCRYPTED_FILE, "rb") as f:
                return _normalize(json.loads(_unprotect(f.read()).decode("utf-8")))

        if os.path.exists(LEGACY_PLAIN_FILE):
            with open(LEGACY_PLAIN_FILE, "r", encoding="utf-8-sig") as f:
                data = _normalize(json.load(f))
            if win32crypt is not None:
                # Encrypt the plain file left by an older version, then remove it
                save(data)
                print("[PatientStore] Encrypted the patient records and removed the plain current_patient.json")
            return data

        return _normalize({})


def current_patient() -> Dict[str, Any]:
    return load()["current_patient"]


def current_patient_id() -> Optional[str]:
    return current_patient().get("patient_id") or None


def parse_time(value: Optional[str]) -> Optional[datetime]:
    """A patient time as saved by the UI ("2026-12-01T09:30") or by the backend (ISO with seconds).
    None if empty or not a date."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    # Recording times are local times without a zone; compare like with like
    return parsed.astimezone().replace(tzinfo=None) if parsed.tzinfo else parsed


def to_local_naive(when: Any) -> Optional[datetime]:
    """A datetime or time string as a local time without a zone, like the patient times."""
    if isinstance(when, datetime):
        return when.astimezone().replace(tzinfo=None) if when.tzinfo else when
    if isinstance(when, str):
        return parse_time(when)
    return None


def patient_resolver():
    """A function giving the patient admitted at a local time, reading the records only once (for
    tagging many records). The patient was enrolled at or before that time and not yet discharged;
    if stays overlap, the most recently enrolled wins. None when no patient was admitted."""
    try:
        data = load()
    except Exception as e:
        print(f"[PatientStore] Could not read patient records: {e}")
        return lambda when: None

    stays = []
    for record in [data["current_patient"], *data["patient_history"]]:
        patient_id = (record.get("patient_id") or "").strip()
        start = parse_time(record.get("enrolled_time"))
        if patient_id and start is not None:
            stays.append((start, parse_time(record.get("discharge_time")), patient_id))
    stays.sort(key=lambda stay: stay[0], reverse=True)  # most recently enrolled first

    def resolve(when: Any) -> Optional[str]:
        moment = to_local_naive(when)
        if moment is None:
            return None
        for start, end, patient_id in stays:
            if start <= moment and (end is None or moment <= end):
                return patient_id
        return None

    return resolve


def patient_id_at(when: Any) -> Optional[str]:
    """The patient admitted at a given local time (see patient_resolver)."""
    return patient_resolver()(when)
