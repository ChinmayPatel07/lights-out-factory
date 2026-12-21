"""Validators for request bodies: each returns the parsed value or raises 422 (spec §3, §4)."""

import re
from collections.abc import Callable
from typing import Any

from .errors import invalid
from .model import Package, Range
from .versions import ECOSYSTEMS, VersionKey, key

ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
PACKAGE_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")

Validator = Callable[[Any, str], Any]


def is_id(value: object) -> bool:
    return isinstance(value, str) and ID_RE.fullmatch(value) is not None


def obj(value: object, where: str, required: dict[str, Validator],
        optional: dict[str, Validator] | None = None) -> dict:
    """Check an object with exactly these fields; return the parsed fields that are present."""
    optional = optional or {}
    if not isinstance(value, dict):
        raise invalid(f"{where} must be an object")
    for name in value:
        if name not in required and name not in optional:
            raise invalid(f"{where} has an unknown field {name!r}")
    parsed = {}
    for name, check in required.items():
        if name not in value:
            raise invalid(f"{where} is missing {name!r}")
        parsed[name] = check(value[name], f"{where}.{name}")
    for name, check in optional.items():
        if name in value:
            parsed[name] = check(value[name], f"{where}.{name}")
    return parsed


def integer(low: int, high: int | None = None) -> Validator:
    def check(value: object, where: str) -> int:
        if type(value) is not int or value < low or (high is not None and value > high):
            bound = f"{low}..{high}" if high is not None else f">= {low}"
            raise invalid(f"{where} must be an integer {bound}")
        return value
    return check


day = integer(0)


def identifier(value: object, where: str) -> str:
    if not is_id(value):
        raise invalid(f"{where} must be an id matching {ID_RE.pattern}")
    return value


def package(value: object, where: str) -> str:
    if not isinstance(value, str) or PACKAGE_RE.fullmatch(value) is None:
        raise invalid(f"{where} must be a package name matching {PACKAGE_RE.pattern}")
    return value


def ecosystem(value: object, where: str) -> str:
    if value not in ECOSYSTEMS:
        raise invalid(f"{where} must be one of {', '.join(ECOSYSTEMS)}")
    return value


def version_text(value: object, where: str) -> str:
    """Version text, checked against its ecosystem later by `version_key`."""
    if not isinstance(value, str):
        raise invalid(f"{where} must be a version string")
    return value


def optional_version_text(value: object, where: str) -> str | None:
    return None if value is None else version_text(value, where)


def version_key(eco: str, text: str, where: str) -> VersionKey:
    found = key(eco, text)
    if found is None:
        raise invalid(f"{where} is not a {eco} version")
    return found


def package_of(fields: dict) -> Package:
    """The (ecosystem, name) of parsed fields with an optional `ecosystem` (default plain)."""
    return (fields.get("ecosystem", "plain"), fields["package"])


def text(value: object, where: str) -> str:
    if not isinstance(value, str) or value == "":
        raise invalid(f"{where} must be a non-empty string")
    return value


def items(check: Validator, low: int, high: int | None = None) -> Validator:
    def check_list(value: object, where: str) -> list:
        if not isinstance(value, list) or len(value) < low or (high is not None and len(value) > high):
            raise invalid(f"{where} must be a list of {low}..{high if high is not None else 'n'} items")
        return [check(item, f"{where}[{i}]") for i, item in enumerate(value)]
    return check_list


def windows(value: object, where: str) -> list[int]:
    parsed = items(integer(0, 6), 1, 7)(value, where)
    if len(set(parsed)) != len(parsed):
        raise invalid(f"{where} must not repeat a day")
    return parsed


def version_range(eco: str) -> Validator:
    """A range of versions in `eco` (§3) as (published text dict, Range of keys)."""
    def check_range(value: object, where: str) -> tuple[dict, Range]:
        fields = obj(value, where, {"introduced": optional_version_text,
                                    "fixed": optional_version_text})
        bounds = [None if fields[name] is None else version_key(eco, fields[name], f"{where}.{name}")
                  for name in ("introduced", "fixed")]
        if bounds[0] is not None and bounds[1] is not None and not bounds[0] < bounds[1]:
            raise invalid(f"{where}.introduced must be older than fixed")
        return fields, Range(bounds[0], bounds[1])
    return check_range


def ranges(eco: str) -> Validator:
    """An advisory's ranges in `eco`, each as (published text dict, Range of keys)."""
    return items(version_range(eco), 1, 10)


def requirements(eco: str, own: str) -> Validator:
    """A release's `requires` (stage 3, D-17): up to 10 other packages of its ecosystem, each
    once, as [(name, published range dict, Range)]."""
    def requirement(value: object, where: str) -> tuple[str, dict, Range]:
        fields = obj(value, where, {"package": package, "range": version_range(eco)})
        published, parsed = fields["range"]
        return fields["package"], published, parsed

    def check(value: object, where: str) -> list[tuple[str, dict, Range]]:
        parsed = items(requirement, 0, 10)(value, where)
        names = [name for name, _, _ in parsed]
        if own in names:
            raise invalid(f"{where} must not name the release's own package")
        if len(set(names)) != len(names):
            raise invalid(f"{where} must name each package at most once")
        return parsed
    return check


def running_packages(value: object, where: str) -> dict[Package, tuple[str, VersionKey]]:
    """A scan's package list as {(ecosystem, name): (text, key)}; a package listed twice is
    refused."""
    def entry(item: object, at: str) -> dict:
        fields = obj(item, at, {"package": package, "version": version_text},
                     {"ecosystem": ecosystem})
        fields["key"] = version_key(fields.get("ecosystem", "plain"), fields["version"],
                                    f"{at}.version")
        return fields
    running: dict[Package, tuple[str, VersionKey]] = {}
    for fields in items(entry, 0)(value, where):
        name = package_of(fields)
        if name in running:
            raise invalid(f"{where} lists {name[0]} {name[1]} twice")
        running[name] = (fields["version"], fields["key"])
    return running
