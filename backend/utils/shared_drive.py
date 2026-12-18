"""
Authenticated access to the shared drive (UNC path) using a dedicated share account.

The backend runs as a Windows service, so it cannot see drive letters mapped in a
user's session, and the share account from IT is not a Windows login for this PC.
Instead the backend opens its own SMB connection to \\\\server\\share with the
credentials in the "shared_drive" section of settings.json. The connection has no
drive letter, so every existing os.path / shutil call on the UNC path works unchanged,
whichever user (if any) is logged in to the PC.

Rejected credentials are never retried: this module is reached from every transfer,
GT3X file and scheduler run, and repeated bad logons would lock the share account
for every cart that uses it. Fix settings.json and restart the service to try again.

Command line (run from the backend folder):
    python -m utils.shared_drive encrypt   # encrypt a password for settings.json
    python -m utils.shared_drive test      # try connecting with the current settings.json
"""
import base64
import getpass
import os
import sys
import threading
import time

from config import get_shared_drive_auth, get_shared_drive_path

try:
    import pywintypes
    import win32crypt
    import win32netcon
    import win32wnet
except ImportError:
    win32wnet = None
    print("[Shared Drive] Warning: pywin32 not installed. Shared drive authentication disabled.")

# Windows error codes meaning the credentials themselves were rejected.
# Each retry of these counts toward the share account's lockout threshold.
_CREDENTIAL_ERRORS = {
    86: "invalid password",
    1326: "unknown user name or bad password",
    1327: "account restriction",
    1328: "logon hours restriction",
    1329: "workstation restriction",
    1330: "password expired",
    1331: "account disabled",
    1907: "password must be changed",
    1909: "account locked out",
    2202: "invalid user name",
}
_ERROR_SESSION_CREDENTIAL_CONFLICT = 1219

_RETRY_INTERVAL_SECONDS = 60          # minimum gap between connection attempts after a failure
_ALERT_AFTER_SECONDS = 30 * 60        # email once the drive has been unreachable this long
_ALERT_THROTTLE_SECONDS = 6 * 60 * 60

_CRYPTPROTECT_UI_FORBIDDEN = 0x1
_CRYPTPROTECT_LOCAL_MACHINE = 0x4     # any account on this PC can decrypt (the service runs as a different account)

_lock = threading.Lock()
_blocked_reason = None                # set when retrying cannot help (bad credentials, undecryptable password)
_last_attempt = 0.0
_unreachable_since = None


def unc_share_root(path):
    """Return '\\\\server\\share' for a UNC path, or None if the path is not UNC."""
    if not path:
        return None
    normalized = path.replace("/", "\\")
    if not normalized.startswith("\\\\"):
        return None
    parts = normalized.lstrip("\\").split("\\")
    if len(parts) < 2 or not parts[0] or not parts[1]:
        return None
    return "\\\\" + parts[0] + "\\" + parts[1]


def encrypt_password(password):
    """Encrypt a password with DPAPI (machine scope) for settings.json. Only this PC can decrypt it."""
    blob = win32crypt.CryptProtectData(
        password.encode("utf-8"), "I2CU shared drive", None, None, None,
        _CRYPTPROTECT_UI_FORBIDDEN | _CRYPTPROTECT_LOCAL_MACHINE,
    )
    return base64.b64encode(blob).decode("ascii")


def decrypt_password(encoded):
    """Decrypt a password produced by encrypt_password on this PC."""
    _, data = win32crypt.CryptUnprotectData(
        base64.b64decode(encoded), None, None, None, _CRYPTPROTECT_UI_FORBIDDEN,
    )
    return data.decode("utf-8")


def _load_credentials():
    """Return (username, password), or (None, None) when no share account is configured."""
    auth = get_shared_drive_auth()
    username = (auth.get("username") or "").strip()
    if not username:
        return None, None
    if auth.get("password_encrypted"):
        return username, decrypt_password(auth["password_encrypted"])
    return username, auth.get("password") or ""


def _send_alert(error_title, error_details, action_hint, throttle_key, throttle_seconds=900.0):
    """Email in the background so a slow SMTP server never delays a transfer."""
    def _run():
        try:
            from utils.send_email import notify_error_alert
        except Exception as e:
            print(f"[Shared Drive] Could not load email alerts: {e}")
            return
        notify_error_alert(
            throttle_key=throttle_key,
            throttle_seconds=throttle_seconds,
            error_title=error_title,
            error_details=error_details,
            action_hint=action_hint,
            component="shared_drive",
        )
    threading.Thread(target=_run, daemon=True, name="SharedDriveAlert").start()


def _block(reason, details, action_hint):
    """Stop all further connection attempts until the service restarts, and alert once."""
    global _blocked_reason
    _blocked_reason = reason
    print("[Shared Drive] " + "=" * 60)
    print(f"[Shared Drive] ERROR: {reason}")
    print(f"[Shared Drive] {details}")
    print(f"[Shared Drive] No further connection attempts will be made. {action_hint}")
    print("[Shared Drive] " + "=" * 60)
    _send_alert(
        error_title=f"Shared drive: {reason}",
        error_details=details,
        action_hint=action_hint,
        throttle_key="shared_drive_blocked",
    )


def _mark_reachable():
    global _unreachable_since
    if _unreachable_since is not None:
        print("[Shared Drive] Shared drive is reachable again")
    _unreachable_since = None


def _mark_unreachable(shared_path, reason):
    """Track how long the drive has been unreachable and alert when it has been too long."""
    global _unreachable_since
    now = time.monotonic()
    if _unreachable_since is None:
        _unreachable_since = now
        return
    down_seconds = now - _unreachable_since
    if down_seconds >= _ALERT_AFTER_SECONDS:
        _send_alert(
            error_title="Shared drive unreachable",
            error_details=f"{shared_path} has been unreachable for {down_seconds / 60:.0f} minutes. Last error: {reason}",
            action_hint="Recordings are kept locally and will transfer once the drive is reachable. "
                        "Check the network connection and recording.shared_drive_folder in settings.json.",
            throttle_key="shared_drive_unreachable",
            throttle_seconds=_ALERT_THROTTLE_SECONDS,
        )


def _connect(root, username, password):
    """Open an authenticated connection to root. Returns (success, error message)."""
    for attempt in (1, 2):
        try:
            win32wnet.WNetAddConnection2(
                win32netcon.RESOURCETYPE_DISK, None, root, None, username, password, 0,
            )
            print(f"[Shared Drive] Connected to {root} as {username}")
            return True, None
        except pywintypes.error as e:
            code = e.winerror
            if code in _CREDENTIAL_ERRORS:
                _block(
                    f"credentials rejected ({_CREDENTIAL_ERRORS[code]})",
                    f"Connecting to {root} as {username} failed with Windows error {code}: {e.strerror}",
                    "Fix the shared_drive section of settings.json, then run: nssm restart CameraRecordingAPI",
                )
                return False, e.strerror
            if code == _ERROR_SESSION_CREDENTIAL_CONFLICT and attempt == 1:
                # A connection to this share already exists with other credentials; drop it and retry
                print(f"[Shared Drive] Existing connection to {root} uses other credentials; reconnecting")
                try:
                    win32wnet.WNetCancelConnection2(root, 0, True)
                except pywintypes.error:
                    pass
                continue
            if code == _ERROR_SESSION_CREDENTIAL_CONFLICT:
                print(f"[Shared Drive] Another connection to this server uses different credentials. "
                      f"Remove the other connection to this server, then restart the service.")
            print(f"[Shared Drive] Could not connect to {root}: Windows error {code}: {e.strerror}")
            return False, e.strerror
    return False, "credential conflict"


def ensure_connected(shared_path):
    """
    Make shared_path reachable, authenticating to its share first if needed.

    Returns True if shared_path exists afterwards. Local (non-UNC) paths are only checked.
    Without a configured share account this behaves like a plain existence check.
    """
    global _last_attempt

    if os.path.isdir(shared_path):
        _mark_reachable()
        return True

    root = unc_share_root(shared_path)
    if root is None or win32wnet is None:
        _mark_unreachable(shared_path, "path does not exist")
        return False

    with _lock:
        # Another thread may have connected while this one waited for the lock
        if os.path.isdir(shared_path):
            _mark_reachable()
            return True
        if _blocked_reason:
            return False
        if time.monotonic() - _last_attempt < _RETRY_INTERVAL_SECONDS:
            return False
        _last_attempt = time.monotonic()

        try:
            username, password = _load_credentials()
        except Exception as e:
            _block(
                "stored password cannot be decrypted",
                f"password_encrypted in settings.json could not be decrypted on this PC: {e}",
                "Encrypted passwords only work on the PC that encrypted them. "
                "Run 'python -m utils.shared_drive encrypt' on this PC and update settings.json.",
            )
            return False
        if not username:
            _mark_unreachable(shared_path, "not reachable and no shared_drive username configured")
            return False

        if os.path.isdir(root):
            # Already authenticated to the share, so the configured subfolder itself is missing
            print(f"[Shared Drive] Share {root} is reachable but {shared_path} does not exist. "
                  f"Create it on the share or fix recording.shared_drive_folder in settings.json.")
            _mark_unreachable(shared_path, "folder does not exist on the share")
            return False

        connected, error = _connect(root, username, password)
        if connected and os.path.isdir(shared_path):
            _mark_reachable()
            return True
        if connected:
            print(f"[Shared Drive] Connected to {root} but {shared_path} does not exist. "
                  f"Create it on the share or fix recording.shared_drive_folder in settings.json.")
            error = "folder does not exist on the share"
        if not _blocked_reason:
            _mark_unreachable(shared_path, error)
        return False


def check_at_startup():
    """Connect to the shared drive at service start and log the result."""
    shared_path = get_shared_drive_path()
    if not shared_path:
        print("Shared drive not configured (recording.shared_drive_folder is empty in settings.json); transfers disabled")
        return
    print(f"Shared drive path: {shared_path}")
    username = (get_shared_drive_auth().get("username") or "").strip()
    print(f"Share account: {username or '(none - using the service account identity)'}")
    if ensure_connected(shared_path):
        print("Shared drive is reachable")
    elif _blocked_reason:
        print(f"Shared drive NOT reachable: {_blocked_reason}")
    else:
        print("Shared drive NOT reachable yet; will retry on the next transfer")


def _cli():
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if win32wnet is None:
        print("pywin32 is required: pip install pywin32")
        return 1
    if command == "encrypt":
        password = getpass.getpass("Shared drive password: ")
        if password != getpass.getpass("Confirm password: "):
            print("Passwords do not match")
            return 1
        print("\nPut this in settings.json under shared_drive.password_encrypted")
        print("(and remove shared_drive.password). It only works on this PC.\n")
        print(encrypt_password(password))
        return 0
    if command == "test":
        check_at_startup()
        return 0 if (get_shared_drive_path() and os.path.isdir(get_shared_drive_path())) else 1
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(_cli())
