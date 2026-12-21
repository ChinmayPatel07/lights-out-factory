"""Odd input still gets an answer in the error shape (spec §4, D-9), never a dropped connection."""
import pytest

from contract_api import OPS, call, get, invalid, ok, refused


@pytest.mark.parametrize("body", [
    {"format": "exposure-export/1", "lines": [], "digest": "é"},
    {"format": "exposure-export/1", "lines": ["\ud800"], "digest": "x"},
], ids=["non-ascii digest", "lone surrogate"])
def test_odd_import_document(body):
    invalid(call("POST", "/_test/import", body=body, key=None))


def test_very_long_limit():
    invalid(get("/exposures?limit=" + "1" * 5000, OPS))


@pytest.mark.parametrize("method", ["PUT", "DELETE", "OPTIONS"])
def test_unknown_method(method):
    refused(call(method, "/releases", OPS, key=None), 404, "not_found")


def test_head_is_404():
    ok(call("HEAD", "/releases", OPS, key=None), 404)
