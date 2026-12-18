"""Helper utility functions"""
import win32ts


def _session_username(session_id):
    """Username signed in to a Windows session, or None if nobody is."""
    if session_id is None or session_id == 0xFFFFFFFF:  # WTS_INVALID_SESSION
        return None
    result = win32ts.WTSQuerySessionInformation(
        win32ts.WTS_CURRENT_SERVER_HANDLE, session_id, win32ts.WTSUserName
    )
    # Older pywin32 returns (data, bytes_returned), newer returns the data itself.
    username = result[0] if isinstance(result, tuple) else result
    if isinstance(username, bytes):
        username = username.decode(errors="ignore")
    username = (username or "").strip().strip("\x00")
    return username or None


def get_active_session_username():
    """
    Username of the person using the cart, as signed in to Windows (may be "DOMAIN\\Username").
    Works from a Windows service. Uses the console session (the cart's own screen and keyboard);
    when nobody is signed in there, uses the active Remote Desktop session instead, since the
    console is empty while someone is connected remotely. None if nobody is signed in.
    """
    try:
        username = _session_username(win32ts.WTSGetActiveConsoleSessionId())
        if username:
            return username

        for session in win32ts.WTSEnumerateSessions(win32ts.WTS_CURRENT_SERVER_HANDLE):
            if session.get("State") != win32ts.WTSActive:
                continue
            username = _session_username(session.get("SessionId"))
            if username:
                return username
        return None

    except Exception as e:
        # Handle cases where the service lacks necessary permissions or APIs fail
        print(f"Error retrieving session username: {e}")
        return None
