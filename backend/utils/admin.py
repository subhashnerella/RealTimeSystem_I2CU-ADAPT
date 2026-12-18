"""
Admin check for settings that only admins may change, such as the storage mode (issue #4).

Admins are people in the MongoDB users list (the list that decides who may open the app,
README "Step 12. Add Users") whose document has "admin": true:

    { "username": "subhashnerella", "admin": true }

The person is the Windows user signed in on the cart, as GET /username reports it. The backend
checks this itself, so the UI cannot be bypassed by calling the API directly. If MongoDB cannot
be reached the check fails closed: nobody counts as an admin until it can be verified.
"""
import re
from typing import Any, Dict, Optional


def _plain_username(username: Optional[str]) -> Optional[str]:
    """'DOMAIN\\name' -> 'name', lower case, as the app's sign-in check compares it"""
    if not username:
        return None
    if isinstance(username, bytes):
        username = username.decode(errors="ignore")
    name = str(username).strip().strip("\x00").split("\\")[-1]
    return name.lower() or None


def get_admin_status() -> Dict[str, Any]:
    """
    {'username': ..., 'is_admin': bool, 'reason': str or None}. reason explains a False result
    (nobody signed in, MongoDB unreachable, not an admin).
    """
    from utils.helpers import get_active_session_username

    username = _plain_username(get_active_session_username())
    if not username:
        return {"username": None, "is_admin": False, "reason": "Nobody is signed in to Windows on this cart"}

    try:
        from utils.mongodb import get_database, get_mongodb_config
        db = get_database()
        if db is None:
            return {"username": username, "is_admin": False,
                    "reason": "MongoDB cannot be reached to check admin rights"}
        users = db[get_mongodb_config()["collections"]["users"]]
        admin = users.find_one({
            "username": {"$regex": f"^{re.escape(username)}$", "$options": "i"},
            "admin": True,
        })
    except Exception as e:
        print(f"[Admin] Could not check admin rights for {username}: {e}")
        return {"username": username, "is_admin": False,
                "reason": "MongoDB cannot be reached to check admin rights"}

    if admin:
        return {"username": username, "is_admin": True, "reason": None}
    return {"username": username, "is_admin": False, "reason": f"{username} is not an admin"}
