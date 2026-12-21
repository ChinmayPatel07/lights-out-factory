"""Version grammar and order of the four ecosystems, written from the stage 2 specification."""
import re
from itertools import zip_longest

NUMBER = r"(?:0|[1-9][0-9]{0,8})"
IDENT = r"[0-9A-Za-z-]+"
PLAIN = re.compile(rf"{NUMBER}\.{NUMBER}\.{NUMBER}")
WREN = re.compile(rf"({NUMBER})\.({NUMBER})\.({NUMBER})"
                  rf"(?:-({IDENT}(?:\.{IDENT})*))?(?:\+{IDENT}(?:\.{IDENT})*)?")
HERON = re.compile(rf"(?:({NUMBER})!)?({NUMBER}(?:\.{NUMBER}){{0,4}})"
                   rf"(?:(a|b|rc|\.post|\.dev)({NUMBER}))?")
CRANE_PART = r"[0-9A-Za-z.+~]+"
CRANE = re.compile(rf"(?:({NUMBER}):)?([0-9][0-9A-Za-z.+~]*)(?:-({CRANE_PART}))?")
HERON_SUFFIX = {".dev": 0, "a": 1, "b": 2, "rc": 3, None: 4, ".post": 5}


def sign(a, b):
    return (a > b) - (a < b)


def valid(ecosystem, text):
    if not isinstance(text, str) or len(text) > 64:
        return False
    if ecosystem == "plain":
        return PLAIN.fullmatch(text) is not None
    if ecosystem == "heron":
        return HERON.fullmatch(text) is not None
    if ecosystem == "wren":
        found = WREN.fullmatch(text)
        return bool(found) and all(
            re.fullmatch(NUMBER, part) for part in (found[4] or "").split(".")
            if re.fullmatch("[0-9]+", part))
    found = CRANE.fullmatch(text)
    return bool(found) and all(len(run) <= 9 for part in (found[2], found[3] or "")
                               for run in re.findall("[0-9]+", part))


def compare(ecosystem, a, b):
    """-1, 0 or 1 as `a` is older than, the same as, or newer than `b`."""
    return {"plain": _plain, "wren": _wren, "heron": _heron, "crane": _crane}[ecosystem](a, b)


def _plain(a, b):
    return sign([int(x) for x in a.split(".")], [int(x) for x in b.split(".")])


def _wren(a, b):
    x, y = WREN.fullmatch(a), WREN.fullmatch(b)
    core = sign([int(x[i]) for i in (1, 2, 3)], [int(y[i]) for i in (1, 2, 3)])
    if core:
        return core
    if x[4] is None or y[4] is None:
        return (x[4] is None) - (y[4] is None)
    for p, q in zip(x[4].split("."), y[4].split(".")):
        p_num, q_num = re.fullmatch("[0-9]+", p), re.fullmatch("[0-9]+", q)
        if p_num and q_num:
            found = sign(int(p), int(q))
        elif not p_num and not q_num:
            found = sign(p, q)
        else:
            found = 1 if p_num else -1      # numeric is the newer one
        if found:
            return found
    return sign(len(x[4].split(".")), len(y[4].split(".")))


def _heron(a, b):
    x, y = HERON.fullmatch(a), HERON.fullmatch(b)

    def key(m):
        release = [int(n) for n in m[2].split(".")]
        return (int(m[1] or 0), release + [0] * (5 - len(release)),
                HERON_SUFFIX[m[3]], int(m[4] or 0))
    return sign(key(x), key(y))


def _char(c):
    if c == "~":
        return 0
    if c is None:           # the end of a run
        return 1
    return {".": 1000, "+": 1001}.get(c, 2 + ord(c))


def _runs(part):
    """(non-digit run, digit run) pairs from the left."""
    return [(a, b) for a, b in re.findall("([^0-9]*)([0-9]*)", part) if a or b]


def _part(a, b):
    for (s, n), (t, m) in zip_longest(_runs(a), _runs(b), fillvalue=("", "")):
        for c, d in zip_longest(s, t):
            found = sign(_char(c), _char(d))
            if found:
                return found
        found = sign(int(n or 0), int(m or 0))
        if found:
            return found
    return 0


def _crane(a, b):
    x, y = CRANE.fullmatch(a), CRANE.fullmatch(b)
    return (sign(int(x[1] or 0), int(y[1] or 0)) or _part(x[2], y[2])
            or _part(x[3] or "0", y[3] or "0"))
