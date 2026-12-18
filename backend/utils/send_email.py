"""
Send alert emails using SMTP credentials stored in MongoDB.
"""
import smtplib
import threading
import time
import traceback
from email.message import EmailMessage
from typing import Any, Dict, List, Optional, Sequence, Union

from config import load_settings
from utils.mongodb import get_database, get_mongodb_config


def _users_collection_name() -> str:
    settings = load_settings()
    return (
        settings.get("mongodb", {})
        .get("collections", {})
        .get("users", "users")
    )


def _as_str_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, Sequence):
        return [str(x) for x in value if x is not None and str(x).strip()]
    return [str(value)]


def fetch_email_config_from_mongodb() -> Optional[Dict[str, Any]]:
    """
    Load SMTP / recipient settings from MongoDB.

    Collection name: mongodb.collections.email_config in settings.json, default "email_config".

    Document lookup order:
      1) { "type": "email_system" }

    Supported fields (aliases in parentheses):
      - sender_email
      - sender_password
      - recipients
    """
    db = get_database()
    if db is None:
        print("[send_email] MongoDB not available; cannot load email config")
        return None

    coll_name = _users_collection_name()
    coll = db[coll_name]

    doc = coll.find_one({"type": "email_system"})

    if not doc:
        print(f"[send_email] No email config document in collection '{coll_name}'")
        return None

    sender_email = (doc.get("sender_email"))
    sender_password = (doc.get("sender_password"))
    recipients = _as_str_list(doc.get("recipients"))

    if not sender_email or not sender_password or not recipients:
        print(
            "[send_email] Email config missing sender_email, password, or recipients "
            f"(collection '{coll_name}')"
        )
        return None

    return {
        "sender_email": sender_email,
        "sender_password": sender_password,
        "recipients": recipients,
    }


def _build_body(
    *,
    cart_id: Optional[str],
    error_title: str,
    error_details: Optional[str],
    action_hint: Optional[str],
    messages: Optional[Union[str, Sequence[str]]],
    extra_fields: Dict[str, Any],
) -> str:
    lines: List[str] = [
        f"Cart ID: {cart_id or '(not set)'}",
        "",
        f"Error: {error_title}",
        "",
    ]
    if error_details:
        lines.extend(["Details:", error_details, ""])
    if action_hint:
        lines.extend(["Suggested action:", action_hint, ""])
    if messages is not None:
        lines.append("Messages:")
        if isinstance(messages, str):
            lines.append(messages)
        else:
            for m in messages:
                lines.append(f"  - {m}")
        lines.append("")
    if extra_fields:
        lines.append("Additional context:")
        for k, v in sorted(extra_fields.items()):
            lines.append(f"  {k}: {v}")
        lines.append("")
    lines.append("— Sent from I2CU backend alert mailer")
    return "\n".join(lines)


def send_alert_email(
    *,
    cart_id: Optional[str] = None,
    error_title: str,
    error_details: Optional[str] = None,
    action_hint: Optional[str] = None,
    messages: Optional[Union[str, Sequence[str]]] = None,
    subject_prefix: str = "I2CU Alert",
    **extra: Any,
) -> bool:
    """
    Send a plain-text alert email using credentials from MongoDB.

    If cart_id is omitted, settings.json mongodb.icu_cart_id is used for config lookup.

    extra: any additional keyword arguments are included in the message body
    (e.g. patient_id, component, traceback_snippet).
    """
    cfg_cart = cart_id or get_mongodb_config().get("icu_cart_id")
    cfg = fetch_email_config_from_mongodb()
    if cfg is None:
        return False

    body = _build_body(
        cart_id=cfg_cart,
        error_title=error_title,
        error_details=error_details,
        action_hint=action_hint,
        messages=messages,
        extra_fields=extra,
    )

    msg = EmailMessage()
    msg["Subject"] = f"[{subject_prefix}] [{cfg_cart}] {error_title}"
    msg["From"] = cfg["sender_email"]
    msg["To"] = ", ".join(cfg["recipients"])
    msg.set_content(body)

    smtp_server = "smtp.gmail.com"
    smtp_port = 587

    try:
        with smtplib.SMTP(smtp_server, smtp_port, timeout=30) as smtp:
            smtp.starttls()
            smtp.login(cfg["sender_email"], cfg["sender_password"])
            smtp.send_message(msg)
        print(f"[send_email] Alert sent to {len(cfg['recipients'])} recipient(s)")
        return True
    except Exception as e:
        print(f"[send_email] Failed to send email: {e}")
        traceback.print_exc()
        return False


_throttle_lock = threading.Lock()
_throttle_last: Dict[str, float] = {}


def notify_error_alert(
    *,
    throttle_key: Optional[str] = None,
    throttle_seconds: float = 900.0,
    **kwargs: Any,
) -> None:
    """
    Send an alert email; never raises. Optional per-key throttle to avoid email storms
    (e.g. polling or tight reconnect loops).
    """
    try:
        if throttle_key is not None:
            now = time.monotonic()
            with _throttle_lock:
                last = _throttle_last.get(throttle_key, 0.0)
                if now - last < throttle_seconds:
                    return
                _throttle_last[throttle_key] = now
        send_alert_email(**kwargs)
    except Exception as e:
        print(f"[send_email] notify_error_alert failed: {e}")
