"""The one JSON text form the service sends and journals: compact, keys in insertion order."""

import json


def encode(payload: object) -> str:
    return json.dumps(payload, separators=(",", ":"))
