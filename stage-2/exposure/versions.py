"""Version text and order per ecosystem (stage-2 spec, "Versions").

`key(ecosystem, text)` turns valid version text into a tuple whose natural order is the
ecosystem's version order; two texts are the same version exactly when their keys are equal.
Keys are only ever compared within one ecosystem.
"""

import re

ECOSYSTEMS = ("plain", "wren", "heron", "crane")
MAX_LENGTH = 64

VersionKey = tuple

_NUMBER = r"(?:0|[1-9][0-9]{0,8})"
_PLAIN = re.compile(rf"({_NUMBER})\.({_NUMBER})\.({_NUMBER})")
_WREN_ID = r"[0-9A-Za-z-]+"
_WREN = re.compile(rf"({_NUMBER})\.({_NUMBER})\.({_NUMBER})"
                   rf"(?:-({_WREN_ID}(?:\.{_WREN_ID})*))?(?:\+({_WREN_ID}(?:\.{_WREN_ID})*))?")
_WREN_NUMERIC = re.compile(_NUMBER)
_HERON = re.compile(rf"(?:({_NUMBER})!)?({_NUMBER}(?:\.{_NUMBER}){{0,4}})"
                    rf"(?:(a|b|rc)({_NUMBER})|\.(post|dev)({_NUMBER}))?")
_HERON_SUFFIX_RANK = {"dev": 0, "a": 1, "b": 2, "rc": 3, None: 4, "post": 5}
_CRANE = re.compile(rf"(?:({_NUMBER}):)?([0-9][0-9A-Za-z.+~]*)(?:-([0-9A-Za-z.+~]+))?")
_CRANE_RUNS = re.compile(r"([^0-9]*)([0-9]*)")
_CRANE_END = 1  # the end of a non-digit run: after "~" (0), before letters, "." and "+"


def key(ecosystem: str, text: object) -> VersionKey | None:
    """The order key of `text` as a version of `ecosystem`, or None when it is not one."""
    if not isinstance(text, str) or len(text) > MAX_LENGTH or not text.isascii():
        return None
    return _PARSERS[ecosystem](text)


def _plain(text: str) -> VersionKey | None:
    match = _PLAIN.fullmatch(text)
    return None if match is None else tuple(int(g) for g in match.groups())


def _wren(text: str) -> VersionKey | None:
    match = _WREN.fullmatch(text)
    if match is None:
        return None
    major, minor, patch, pre, _build = match.groups()
    release = (int(major), int(minor), int(patch))
    if pre is None:
        return release + (1, ())
    identifiers = []
    for identifier in pre.split("."):
        if identifier.isdigit():
            if _WREN_NUMERIC.fullmatch(identifier) is None:
                return None  # numeric identifiers are numbers: no leading zero, <= 9 digits
            identifiers.append((1, int(identifier), ""))  # numeric is newer than alphanumeric
        else:
            identifiers.append((0, 0, identifier))
    return release + (0, tuple(identifiers))


def _heron(text: str) -> VersionKey | None:
    match = _HERON.fullmatch(text)
    if match is None:
        return None
    epoch, release, pre_kind, pre_number, post_kind, post_number = match.groups()
    numbers = [int(n) for n in release.split(".")]
    numbers += [0] * (5 - len(numbers))
    kind = pre_kind or post_kind
    number = int(pre_number or post_number or 0)
    return (int(epoch or 0), tuple(numbers), _HERON_SUFFIX_RANK[kind], number)


def _crane(text: str) -> VersionKey | None:
    match = _CRANE.fullmatch(text)
    if match is None:
        return None
    epoch, upstream, revision = match.groups()
    revision = revision if revision is not None else "0"
    if any(len(run) > 9 for run in re.findall("[0-9]+", upstream + "-" + revision)):
        return None
    return (int(epoch or 0), _crane_part(upstream), _crane_part(revision))


def _crane_part(part: str) -> tuple:
    """Alternating (non-digit run, digit run) pairs, then an empty non-digit run.

    The trailing empty run makes a part that ends compare like one followed by empty runs, so a
    longer part is newer unless what follows begins with "~".
    """
    runs: list = []
    for letters, digits in _CRANE_RUNS.findall(part):
        if not letters and not digits:
            continue
        runs.append(tuple(_crane_char(c) for c in letters) + (_CRANE_END,))
        runs.append(int(digits) if digits else 0)
    while len(runs) >= 2 and runs[-2] == (_CRANE_END,) and runs[-1] == 0:
        del runs[-2:]
    return tuple(runs) + ((_CRANE_END,),)


def _crane_char(char: str) -> int:
    if char == "~":
        return 0
    if char == ".":
        return 1000
    if char == "+":
        return 1001
    return 2 + ord(char)  # letters, compared as strings


_PARSERS = {"plain": _plain, "wren": _wren, "heron": _heron, "crane": _crane}
