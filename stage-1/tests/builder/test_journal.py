"""A crash mid-write leaves a torn last line; loading drops it and keeps every complete line."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from exposure.journal import Journal  # pylint: disable=wrong-import-position


def test_torn_last_line_is_dropped(tmp_path):
    path = tmp_path / "journal.jsonl"
    journal = Journal(str(path))
    journal.append('{"a":1}')
    journal.append('{"b":2}')
    journal.close()
    with open(path, "ab") as handle:
        handle.write(b'{"c":')
    assert Journal(str(path)).load() == ['{"a":1}', '{"b":2}']
    assert path.read_bytes() == b'{"a":1}\n{"b":2}\n'


def test_missing_journal_is_empty(tmp_path):
    assert Journal(str(tmp_path / "none.jsonl")).load() == []
