"""An append-only file of JSON lines, each made durable before the call returns (§2).

A line that a crash cut short was never acknowledged, so loading drops it.
"""

import json
import os


class Journal:
    def __init__(self, path: str):
        self.path = path
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._file = None

    def load(self) -> list[str]:
        """The complete lines on disk; a torn last line is cut off the file."""
        if not os.path.exists(self.path):
            return []
        with open(self.path, "rb") as handle:
            data = handle.read()
        lines = []
        good = 0
        for raw in data.split(b"\n")[:-1]:  # what follows the last newline is incomplete
            try:
                line = raw.decode("utf-8")
                json.loads(line)
            except ValueError:
                break
            lines.append(line)
            good += len(raw) + 1
        if good != len(data):
            self.rewrite(lines)
        return lines

    def append(self, line: str) -> None:
        if self._file is None:
            self._file = open(self.path, "ab")  # pylint: disable=consider-using-with
        self._file.write(line.encode("utf-8") + b"\n")
        self._file.flush()
        os.fsync(self._file.fileno())

    def rewrite(self, lines: list[str]) -> None:
        """Atomically replace the whole journal with `lines`."""
        self.close()
        temporary = self.path + ".tmp"
        with open(temporary, "wb") as handle:
            for line in lines:
                handle.write(line.encode("utf-8") + b"\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, self.path)
        directory = os.open(os.path.dirname(os.path.abspath(self.path)), os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None
