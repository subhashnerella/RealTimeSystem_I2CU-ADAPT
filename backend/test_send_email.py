"""
Smoke test for MongoDB-backed alert email.
Requires MongoDB enabled, an email_config document, and valid SMTP credentials.

Usage (from backend directory):
    python test_send_email.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from utils.send_email import send_alert_email


def main() -> None:
    ok = send_alert_email(
        error_title="Test email (manual run)",
        error_details="If you received this, SMTP and MongoDB email config are working.",
        action_hint="No action required.",
        messages=["This is a test from test_send_email.py"],
        test_run=True,
    )
    print("Result:", "OK" if ok else "FAILED")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
