"""
Encryption of patient information sent to MongoDB.

With mongodb.patient_data_key set, the patient document (IDs, enrolled and discharge times) is
uploaded encrypted with AES-256-GCM, and recordings are tagged with a keyed hash of the patient ID
(patient_ref) instead of the ID itself. Only the carts and the monitoring dashboard hold the key,
so someone with access to the database or its backups cannot read who the patients were.

The format must match utils/patient_crypto.py in the RealTimeSystemMonitoring_I2CU-ADAPT dashboard.

Make a key once, and put the same key on every cart and on the dashboard:
    python -m utils.patient_crypto generate-key
"""
import base64
import binascii
import hashlib
import hmac
import json
import os
import sys
from typing import Any, Dict, Optional

FORMAT = "aes-256-gcm/v1"
_AAD = b"i2cu-adapt/patient-data/v1"
_REF_LABEL = b"i2cu-adapt/patient-ref/v1:"

_warned = set()


def _warn_once(message: str) -> None:
    if message not in _warned:
        _warned.add(message)
        print(f"[PatientCrypto] Warning: {message}")


def parse_key(encoded: Optional[str]) -> Optional[bytes]:
    """The 32-byte key from its base64 text, or None if it is missing or not a valid key."""
    text = (encoded or "").strip()
    if not text or text == "CHANGE_ME":
        return None
    try:
        key = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        return None
    return key if len(key) == 32 else None


def get_key() -> Optional[bytes]:
    from config import load_settings
    encoded = (load_settings().get("mongodb") or {}).get("patient_data_key")
    key = parse_key(encoded)
    if key is None:
        if (encoded or "").strip() not in ("", "CHANGE_ME"):
            _warn_once("mongodb.patient_data_key is not a valid key (base64 of 32 bytes)")
        _warn_once("mongodb.patient_data_key is not set: patient information is uploaded to MongoDB unencrypted")
    return key


def encrypt_json(value: Any, key: bytes) -> Dict[str, str]:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = os.urandom(12)
    ciphertext = AESGCM(key).encrypt(nonce, json.dumps(value).encode("utf-8"), _AAD)
    return {
        "format": FORMAT,
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
    }


def decrypt_json(blob: Dict[str, str], key: bytes) -> Any:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if blob.get("format") != FORMAT:
        raise ValueError(f"Unknown patient data format: {blob.get('format')}")
    plain = AESGCM(key).decrypt(base64.b64decode(blob["nonce"]), base64.b64decode(blob["ciphertext"]), _AAD)
    return json.loads(plain.decode("utf-8"))


def patient_ref(patient_id: str, key: bytes) -> str:
    """A stable pseudonym for a patient ID: the same ID always gives the same ref with the same key,
    and the ID cannot be read back from it without the key."""
    digest = hmac.new(key, _REF_LABEL + patient_id.strip().encode("utf-8"), hashlib.sha256).hexdigest()
    return digest[:32]


def patient_fields(patient_id: Optional[str]) -> Dict[str, str]:
    """Fields that tag a MongoDB record with its patient: patient_ref when a key is set, otherwise
    patient_id. Empty when the patient is unknown."""
    if not patient_id:
        return {}
    key = get_key()
    if key is None:
        return {"patient_id": patient_id}
    return {"patient_ref": patient_ref(patient_id, key)}


def generate_key() -> str:
    return base64.b64encode(os.urandom(32)).decode("ascii")


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "generate-key":
        print(generate_key())
    elif len(sys.argv) >= 3 and sys.argv[1] == "ref":
        # The patient_ref of a patient ID, to find that patient's records in MongoDB
        key = get_key()
        if key is None:
            sys.exit("mongodb.patient_data_key is not set in settings.json")
        print(patient_ref(sys.argv[2], key))
    else:
        print("Usage: python -m utils.patient_crypto generate-key | ref <patient_id>")
