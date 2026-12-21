"""Versions (MAJOR.MINOR.PATCH) and ranges, per spec §3."""

import re

Version = tuple[int, int, int]

_VERSION_RE = re.compile(r"(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})")


def parse(text: object) -> Version | None:
    """Return the version tuple for valid text, otherwise None."""
    if not isinstance(text, str):
        return None
    match = _VERSION_RE.fullmatch(text)
    if match is None:
        return None
    major, minor, patch = (int(group) for group in match.groups())
    return (major, minor, patch)


def format_version(version: Version) -> str:
    return "%d.%d.%d" % version


def inside(version: Version, introduced: Version | None, fixed: Version | None) -> bool:
    """True when version lies in the half-open range [introduced, fixed)."""
    if introduced is not None and version < introduced:
        return False
    if fixed is not None and version >= fixed:
        return False
    return True
