"""Grammar and order of every ecosystem, against the reference in v_versions."""
import random

import pytest

import v_versions as vv
from v_client import FEED

ECOSYSTEMS = ["plain", "wren", "heron", "crane"]

# Each line: versions of one ecosystem from oldest to newest; "=" joins two spellings.
LADDERS = [
    ("plain", ["0.0.0", "0.0.1", "1.9.0", "1.10.0", "999999999.0.0"]),
    ("wren", ["1.0.0-alpha", "1.0.0-alpha.beta", "1.0.0-alpha.1", "1.0.0-beta",
              "1.0.0-rc", "1.0.0-rc.1", "1.0.0-2", "1.0.0-11", "1.0.0-11.0", "1.0.0=1.0.0+x.01",
              "1.0.1-Z", "1.0.1-a"]),
    ("heron", ["2.0.dev1", "2.0a1", "2.0b1", "2.0rc1", "2.0rc2",
               "2=2.0=2.0.0.0.0=0!2.0", "2.0.post0", "2.0.post3", "2.0.0.0.1", "10.0",
               "1!0.1"]),
    ("crane", ["1.0~~", "1.0~", "1.0~rc1-1", "1.0~rc1-2", "1.0=1.0-0=0:1.0=1.00=01.0-00",
               "1.0-1", "1.0A", "1.0a", "1.0.", "1.0.1", "1.0+1", "1.2", "1.10", "1:0.1"]),
    ("crane", ["1.a~", "1.a", "1.aa", "1.b", "1..", "1.+"]),
]

VALID = {
    "plain": ["1.2.3", "0.0.0"],
    "wren": ["1.0.0--", "1.0.0-0a.-.9", "1.0.0+001.0000000000", "1.0.0-rc.0+b-1",
             "1.0.0-0", "1.0.0-" + "a" * 58],
    "heron": ["1", "1.2.3.4.5", "0!0", "3.1.dev0", "1rc0", "999999999!1.post999999999"],
    "crane": ["1", "0", "1a", "1:2:3" [:3], "007", "1.000000000", "1-a", "1-~", "1-.+",
              "0:0~-0~", "1" + ".1" * 31 + "a"],
}
INVALID = {
    "plain": ["1.2", "1.2.3.4", "1.2.3-rc", "01.2.3", "1.2.3 ", "1.2.3\n", "١.0.0"],
    "wren": ["1.0", "1.0.0-", "1.0.0+", "1.0.0-01", "1.0.0-1234567890", "1.0.0-a..b",
             "1.0.0-a_b", "01.0.0", "v1.0.0", "1.0.0-rc+", "1.0.0+a+b", "1.0.0-é",
             "1.0.0-" + "a" * 59, "1.0.0\n"],
    "heron": ["1.2.3.4.5.6", "1.0rc", "1.0.rc1", "1.0post1", "1.0-post1", "1.0a1.post1",
              "1.0.post1.dev1", "v1.0", "!1", "01!1", "01.0", "1.", "1.0c1", "1.0RC1",
              "1000000000", "1.0 "],
    "crane": ["a1", "~1", "1-", "1-2-3", ":1", "01:1", "1:", "1:a", "1:2:3", "1_0", "1 ",
              "1.1234567890", "1-1234567890", "1-é", "1\n", "1" + "a" * 64],
}


def release(api, ecosystem, version):
    return api.post("/releases", {"ecosystem": ecosystem, "package": "g", "version": version,
                                  "day": 0}, token=FEED)


def older(api, ecosystem, a, b, count=[0]):
    """201 exactly when `a` is older than `b`, else 422 (a range needs introduced < fixed)."""
    count[0] += 1
    r = api.post("/advisories", {
        "advisory_id": f"o{count[0]}", "ecosystem": ecosystem, "package": "o",
        "ranges": [{"introduced": a, "fixed": b}], "severity": 1, "likelihood": 1, "day": 0},
        token=FEED)
    assert r.status in (201, 422), (ecosystem, a, b, r)
    if r.status == 201:
        assert r.body["advisory"]["ranges"] == [{"introduced": a, "fixed": b}]
    return r.status == 201


def test_the_reference_agrees_with_the_hand_written_ladders():
    for ecosystem, ladder in LADDERS:
        rungs = [rung.split("=") for rung in ladder]
        for i, rung in enumerate(rungs):
            for j, other in enumerate(rungs):
                for a in rung:
                    for b in other:
                        assert vv.compare(ecosystem, a, b) == vv.sign(i, j), (ecosystem, a, b)
    for ecosystem in ECOSYSTEMS:
        assert all(vv.valid(ecosystem, v) for v in VALID[ecosystem]), ecosystem
        assert not any(vv.valid(ecosystem, v) for v in INVALID[ecosystem]), ecosystem


@pytest.mark.parametrize("ecosystem,ladder", LADDERS)
def test_ladder(api, ecosystem, ladder):
    api.reset()
    rungs = [rung.split("=") for rung in ladder]
    for i, rung in enumerate(rungs):
        for j, other in enumerate(rungs):
            for a in rung:
                for b in other:
                    assert older(api, ecosystem, a, b) == (i < j), (ecosystem, a, b)


@pytest.mark.parametrize("ecosystem", ECOSYSTEMS)
def test_grammar_examples(api, ecosystem):
    api.reset()
    for text in VALID[ecosystem]:
        r = release(api, ecosystem, text)
        assert r.status in (201, 409), (text, r)
        if r.status == 201:
            assert r.body["release"] == {"ecosystem": ecosystem, "package": "g",
                                         "version": text, "day": 0,
                                         "requires": []}
    for text in INVALID[ecosystem] + [None, 1, 1.0, "", ["1.0.0"]]:
        r = release(api, ecosystem, text)
        assert (r.status, r.code) == (422, "validation_failed"), (ecosystem, text, r)


def mutate(rng, ecosystem):
    """A random string near the ecosystem's grammar; about half are versions."""
    number = lambda: rng.choice(["0", "1", "2", "10", "00", "01", "999999999", "1000000000"]
                                if rng.random() < .15 else ["0", "1", "2", "10"])
    ident = lambda: rng.choice(["0", "1", "10", "01", "a", "A", "rc", "-", "a1", "1a"])
    dotted = lambda make, n: ".".join(make() for _ in range(n))
    if ecosystem in ("plain", "wren"):
        text = dotted(number, rng.choice([3, 3, 3, 3, 2, 4]))
        if rng.random() < .5:
            text += "-" + dotted(ident, rng.randint(1, 3))
        if rng.random() < .25:
            text += "+" + dotted(ident, rng.randint(1, 2))
    elif ecosystem == "heron":
        text = (number() + "!" if rng.random() < .2 else "") + dotted(number, rng.randint(1, 3))
        if rng.random() < .6:
            text += rng.choice(["a", "b", "rc", ".post", ".dev"]) + number()
    else:
        part = lambda: "".join(rng.choice(["0", "1", "2", "9", "00", "a", "A", "z", ".", "+",
                                           "~"]) for _ in range(rng.randint(0, 4)))
        text = (rng.choice(["0:", "1:", "2:"]) if rng.random() < .15 else "") \
            + rng.choice("012") + part()
        if rng.random() < .4:
            text += "-" + part()
    if rng.random() < .08:
        at = rng.randrange(len(text) + 1)
        text = text[:at] + rng.choice(" -_!:~+.x") + text[at:]
    return text


@pytest.mark.parametrize("ecosystem", ECOSYSTEMS)
def test_random_grammar_and_order(api, ecosystem):
    api.reset()
    rng = random.Random(ecosystem)
    good, released = [], []
    for _ in range(700):
        text = mutate(rng, ecosystem)
        r = release(api, ecosystem, text)
        if not vv.valid(ecosystem, text):
            assert r.status == 422, (ecosystem, text, r)
            continue
        good.append(text)
        if any(vv.compare(ecosystem, text, other) == 0 for other in released):
            assert (r.status, r.code) == (409, "already_released"), (ecosystem, text, r)
        else:
            assert r.status == 201, (ecosystem, text, r)
            released.append(text)
    for _ in range(1500):
        a, b = rng.choice(good), rng.choice(good)
        assert older(api, ecosystem, a, b) == (vv.compare(ecosystem, a, b) < 0), (ecosystem, a, b)
