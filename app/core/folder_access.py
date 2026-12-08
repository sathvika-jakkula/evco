"""Authenticates to the default folders' network share with the configured credentials.

Active only when USE_CREDENTIALS=true and DEFAULT_ENV=PROD. Applies only to paths on the same
UNC share (\\\\server\\share) as DEFAULT_FOLDER, DEFAULT_REVIEWED_FOLDER or DEFAULT_EXCEPTIONS_FOLDER.
"""

import logging
import subprocess
import threading

from app.core.config import settings

logger = logging.getLogger(__name__)

_connected: set[str] = set()
_lock = threading.Lock()


def _share_root(path: str) -> str | None:
    """Return '\\\\server\\share' (lower-cased) for a UNC path, else None."""
    p = str(path).replace("/", "\\")
    if not p.startswith("\\\\"):
        return None
    parts = [x for x in p[2:].split("\\") if x]
    if len(parts) < 2:
        return None
    return f"\\\\{parts[0]}\\{parts[1]}".lower()


def credentials_enabled() -> bool:
    return (
        settings.USE_CREDENTIALS
        and settings.DEFAULT_ENV.strip().upper() == "PROD"
        and bool(settings.DEFAULT_FOLDER_USERNAME_CRED)
    )


def ensure_folder_access(path: str) -> None:
    """Connect the path's share with the default-folder credentials, once per process."""
    if not credentials_enabled():
        return
    share = _share_root(path)
    default_shares = {
        _share_root(f)
        for f in (settings.DEFAULT_FOLDER, settings.DEFAULT_REVIEWED_FOLDER, settings.DEFAULT_EXCEPTIONS_FOLDER)
    }
    if share is None or share not in default_shares:
        return
    with _lock:
        if share in _connected:
            return
        result = subprocess.run(
            ["net", "use", share, settings.DEFAULT_FOLDER_PASSWORD_CRED,
             f"/user:{settings.DEFAULT_FOLDER_USERNAME_CRED}", "/persistent:no"],
            capture_output=True, text=True,
        )
        # 1219 = already connected with these/other credentials; the share is usable either way.
        if result.returncode == 0 or "1219" in (result.stdout + result.stderr):
            _connected.add(share)
        else:
            logger.warning("net use %s failed: %s", share, (result.stderr or result.stdout).strip())
