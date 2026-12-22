"""State transfer (§13): the export document is the journal itself, compressed and signed.

The journal's lines are every event since the reset plus every stored retry response, so replaying
them rebuilds exactly the exporting service. The keyed digest makes any document this image did not
produce, including an altered one, fail to import.

The journal grows with every plan, so the document is built incrementally (`Exporter`): an export
compresses and signs only the lines written since the previous export, and nothing of this is
done while answering the requests that write them.
"""

import base64
import binascii
import hashlib
import hmac
import json
import zlib

from .errors import invalid

FORMAT = "exposure-export/4"
STAGE_3_FORMAT = "exposure-export/3"
STAGE_2_FORMAT = "exposure-export/2"
STAGE_1_FORMAT = "exposure-export/1"
# The digest key of each format this service can import, and the stage that wrote it: its own
# and the earlier stages', whose journal events are a subset of this stage's (stage-1 packages
# are plain, stage-2 releases require nothing, stage-3 advisories are never amended).
_KEYS = {
    STAGE_1_FORMAT: b"exposure-stage-1-export-integrity",
    STAGE_2_FORMAT: b"exposure-stage-2-export-integrity",
    STAGE_3_FORMAT: b"exposure-stage-3-export-integrity",
    FORMAT: b"exposure-stage-4-export-integrity",
}
_STAGES = {STAGE_1_FORMAT: 1, STAGE_2_FORMAT: 2, STAGE_3_FORMAT: 3, FORMAT: 4}
# Bounds the decompressed journal so that a forged document cannot exhaust memory.
MAX_JOURNAL_BYTES = 1 << 30


class Exporter:
    """The export document of a journal; lines are absorbed into it when an export needs them."""

    def __init__(self, lines: list[str]):
        self._mac = hmac.new(_KEYS[FORMAT], digestmod=hashlib.sha256)
        self._compressor = zlib.compressobj(1)
        self._compressed = bytearray()
        self._pending = list(lines)

    def add(self, line: str) -> None:
        self._pending.append(line)

    def document(self) -> bytes:
        if self._pending:
            data = "".join(line + "\n" for line in self._pending).encode("utf-8")
            self._pending = []
            self._mac.update(data)
            self._compressed += self._compressor.compress(data)
        compressed = bytes(self._compressed) + self._compressor.copy().flush()
        return json.dumps({"format": FORMAT,
                           "journal": base64.b64encode(compressed).decode("ascii"),
                           "digest": self._mac.hexdigest()},
                          separators=(",", ":")).encode("utf-8")


def import_lines(document: object) -> tuple[list[str], int]:
    """The journal lines of a document this service or an earlier stage's produced, and the
    stage that produced it; 422 for anything else."""
    if not isinstance(document, dict) or not isinstance(document.get("format"), str):
        raise invalid("not an export document of this service")
    if document["format"] == STAGE_1_FORMAT and set(document) == {"format", "lines", "digest"}:
        lines = _stage_1_lines(document["lines"])
        data = b"".join(line.encode("utf-8") + b"\n" for line in lines)
    elif document["format"] in (STAGE_2_FORMAT, STAGE_3_FORMAT, FORMAT) \
            and set(document) == {"format", "journal", "digest"}:
        data = _decompress(document["journal"])
        # Each line ends in a newline; a never-reset service has an empty journal and no lines.
        lines = data.decode("utf-8").split("\n")[:-1] if data.endswith(b"\n") or not data \
            else None
    else:
        raise invalid("not an export document of this service")
    digest = document["digest"]
    if lines is None or not isinstance(digest, str) or not digest.isascii() \
            or not hmac.compare_digest(digest.encode("ascii"), _digest(data, document["format"])):
        raise invalid("the export document is altered or foreign")
    return lines, _STAGES[document["format"]]


def _digest(data: bytes, document_format: str) -> bytes:
    return hmac.new(_KEYS[document_format], data, hashlib.sha256).hexdigest().encode("ascii")


def _stage_1_lines(lines: object) -> list[str]:
    """The lines of a stage-1 document, which lists them as JSON strings."""
    if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
        raise invalid("the export document is altered or foreign")
    try:
        for line in lines:
            line.encode("utf-8")  # a lone surrogate is not text
    except UnicodeEncodeError as exc:
        raise invalid("the export document is altered or foreign") from exc
    return lines


def _decompress(journal: object) -> bytes:
    """The journal text of a stage-2 document; 422 when it is not compressed base64."""
    try:
        if not isinstance(journal, str):
            raise ValueError("not text")
        compressed = base64.b64decode(journal.encode("ascii"), validate=True)
        inflater = zlib.decompressobj()
        data = inflater.decompress(compressed, MAX_JOURNAL_BYTES)
        if inflater.unconsumed_tail or not inflater.eof or inflater.unused_data:
            raise ValueError("truncated, oversized or trailing data")
        data.decode("utf-8")
    except (ValueError, binascii.Error, zlib.error) as exc:  # UnicodeError is a ValueError
        raise invalid("the export document is altered or foreign") from exc
    return data
