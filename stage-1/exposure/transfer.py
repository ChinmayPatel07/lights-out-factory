"""State transfer (§13): the export document is the journal itself, signed.

The journal's lines are every event since the reset plus every stored retry response, so replaying
them rebuilds exactly the exporting service. The keyed digest makes any document this image did not
produce, including an altered one, fail to import.
"""

import hashlib
import hmac
import json

from .errors import invalid

FORMAT = "exposure-export/1"
_KEY = b"exposure-stage-1-export-integrity"


def _digest(lines: list[str]) -> bytes:
    """The keyed digest of the lines; a line that is not encodable text raises ValueError."""
    mac = hmac.new(_KEY, digestmod=hashlib.sha256)
    for line in lines:
        mac.update(line.encode("utf-8"))  # UnicodeEncodeError (a ValueError) on a lone surrogate
        mac.update(b"\n")
    return mac.hexdigest().encode("ascii")


def export_document(lines: list[str]) -> bytes:
    return json.dumps({"format": FORMAT, "lines": lines, "digest": _digest(lines).decode("ascii")},
                      separators=(",", ":")).encode("utf-8")


def import_lines(document: object) -> list[str]:
    """The journal lines of a document this service produced; 422 for anything else."""
    if not isinstance(document, dict) or set(document) != {"format", "lines", "digest"} \
            or document["format"] != FORMAT:
        raise invalid("not an export document of this service")
    lines = document["lines"]
    digest = document["digest"]
    if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines) \
            or not isinstance(digest, str):
        raise invalid("the export document is altered or foreign")
    try:
        genuine = hmac.compare_digest(digest.encode("utf-8"), _digest(lines))
    except ValueError:
        genuine = False
    if not genuine:
        raise invalid("the export document is altered or foreign")
    return lines
