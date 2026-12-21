"""Version grammar and order per ecosystem, from the stage-2 specification's examples and rules."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from exposure.versions import key  # pylint: disable=wrong-import-position

VALID = {
    "plain": ["0.0.0", "1.10.0", "999999999.0.1"],
    "wren": ["1.4.0", "1.4.0-rc.2", "1.4.0+exp.7", "1.4.0-rc.2+exp.7", "1.0.0-x-y.0", "1.0.0+001"],
    "heron": ["2.0", "1.4.2", "1!0.3", "2.0rc1", "2.0.post3", "3.1.dev0", "1.2.3.4.5", "0"],
    "crane": ["1.2", "1.2-3", "2:0.9~rc1-1", "1.10+dfsg.1", "007", "1.0~", "1a"],
}
INVALID = {
    "plain": ["1.0", "01.0.0", "1.0.0-rc", "1.0.0 ", "１.0.0", "1.0.1234567890"],
    "wren": ["1.0", "1.0.0-", "1.0.0-01", "1.0.0-a..b", "1.0.0+", "01.0.0", "1.0.0-a_b"],
    "heron": ["", "1.2.3.4.5.6", "2.0rc", "2.0-post1", "2.0.post", "2.0a1.post1", "01.0", "1!", "v1",
              "2.0RC1"],
    "crane": ["", "a1", "1-", "1:2:3", "1-2-3", "01:1", "1.1234567890", "1 2", "1_0"],
}


@pytest.mark.parametrize("ecosystem,text", [(e, t) for e, ts in VALID.items() for t in ts])
def test_valid(ecosystem, text):
    assert key(ecosystem, text) is not None


@pytest.mark.parametrize("ecosystem,text", [(e, t) for e, ts in INVALID.items() for t in ts])
def test_invalid(ecosystem, text):
    assert key(ecosystem, text) is None


def test_too_long_is_invalid():
    assert key("crane", "1" + "." * 64) is None and key("crane", "1" + "." * 63) is not None


ASCENDING = {
    "plain": ["1.9.0", "1.10.0", "2.0.0"],
    # numeric identifiers are NEWER than alphanumeric ones in wren; shorter prefix older
    "wren": ["1.0.0-alpha", "1.0.0-alpha.beta", "1.0.0-alpha.1", "1.0.0-beta", "1.0.0-beta.2",
             "1.0.0-beta.11", "1.0.0-rc.1", "1.0.0-1", "1.0.0", "1.0.1"],
    "heron": ["1.0.dev0", "1.0a1", "1.0a2", "1.0b1", "1.0rc1", "1.0", "1.0.post1", "1.0.1",
              "2.0", "1!0.1"],
    "crane": ["1.0~rc1", "1.0", "1.0-1", "1.0a", "1.0.1", "1.0+b", "1.00001-2", "1:0.1"],
}


@pytest.mark.parametrize("ecosystem", ASCENDING)
def test_order(ecosystem):
    keys = [key(ecosystem, t) for t in ASCENDING[ecosystem]]
    assert all(a < b for a, b in zip(keys, keys[1:])), ASCENDING[ecosystem]


@pytest.mark.parametrize("ecosystem,a,b", [
    ("wren", "1.0.0+a", "1.0.0+b"), ("wren", "1.0.0-rc.1+x", "1.0.0-rc.1"),
    ("heron", "2", "2.0.0"), ("heron", "0!1.0", "1.0"), ("heron", "1.0.post0", "1.0.post0"),
    ("crane", "1.01", "1.1"), ("crane", "1.0", "0:1.0-0"), ("crane", "1.0-00", "1.0"),
])
def test_same_version(ecosystem, a, b):
    assert key(ecosystem, a) == key(ecosystem, b)


def test_crane_tilde_and_end_rules():
    assert key("crane", "1~") < key("crane", "1") < key("crane", "1a") < key("crane", "1.") \
        < key("crane", "1+")
    assert key("crane", "1.0~~") < key("crane", "1.0~") < key("crane", "1.0~a")
    assert key("crane", "0~-~2z") < key("crane", "0") == key("crane", "00-0")
