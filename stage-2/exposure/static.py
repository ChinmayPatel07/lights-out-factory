"""The dashboard's files (stage-2 "Dashboard"): served without a token from exposure/static/.

`GET /dashboard` is the page; `GET /dashboard/<file>` is one of its assets. The files are read
once at start, so a request never touches the disk and nothing outside the folder is reachable.
"""

import os

_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
_TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
          ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml",
          ".png": "image/png", ".ico": "image/x-icon"}
PAGE = "dashboard.html"


def _load() -> dict[str, tuple[str, bytes]]:
    files = {}
    for name in sorted(os.listdir(_FOLDER)) if os.path.isdir(_FOLDER) else ():
        kind = _TYPES.get(os.path.splitext(name)[1])
        if kind is not None:
            with open(os.path.join(_FOLDER, name), "rb") as handle:
                files[name] = (kind, handle.read())
    return files


_FILES = _load()


def lookup(path: str) -> tuple[str, bytes] | None:
    """The content type and bytes for a dashboard path, or None when it is not one."""
    if path == "/dashboard":
        return _FILES.get(PAGE)
    prefix = "/dashboard/"
    if path.startswith(prefix):
        return _FILES.get(path[len(prefix):])
    return None
