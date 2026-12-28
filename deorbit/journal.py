"""Reading the systemd journal files that robots upload among their log files.

The format is systemd's own, which it documents publicly ("Journal File
Format"), and nothing here comes from a robot's software. A file is a header,
then objects of a type and a size each. An entry is the time it was written and
the offsets of its fields, a field being "NAME=value"; the entries are found
through a chain of arrays of their offsets, in the order they were written.

Only what the web UI shows is read. A file comes from outside, so every offset
in it is checked before it is followed.
"""

import lzma
import mmap
import re
import struct
from bisect import bisect_right
from datetime import datetime, timedelta, timezone
from typing import BinaryIO

_SIGNATURE = b"LPKSHHRH"
# The part of the header that every version of the format has.
_HEADER_SIZE = 208
# The one feature that a file may have which changes how it is read: fields compressed with XZ. Files of later versions
# of systemd have others (LZ4, Zstandard, other hashes, shorter offsets), and are refused.
_COMPRESSED_XZ = 1

# The types of the objects read here.
_DATA, _ENTRY, _ENTRY_ARRAY = 1, 3, 6
# Where the offsets of an entry and of an array of entries start in it, and the value of a field.
_ENTRY_ITEMS, _ARRAY_ITEMS, _DATA_PAYLOAD = 64, 24, 64

# The most entries given at once, and the most looked at for them: a search that finds little would otherwise read a
# whole file, and whoever asks can go on from where it stopped.
ENTRIES = 200
_SCAN_MAX = 20_000
# The most bytes read of a field, and characters given of a message.
_FIELD_MAX = 64 * 1024
_MESSAGE_MAX = 10_000
# What unpacking a field may take. systemd's own need less than 10 MB.
_XZ_MEMORY = 64 * 1024 * 1024

_FIELDS = frozenset({b"MESSAGE", b"PRIORITY", b"SYSLOG_IDENTIFIER", b"_COMM", b"_SYSTEMD_UNIT", b"_PID", b"SYSLOG_PID"})
# What programs colour their lines with on a terminal.
_COLOUR = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


class JournalError(ValueError):
    """The file is no journal that can be read; the message says why."""


class _Damaged(Exception):
    """An object is not what the file says is there."""


class _Journal:
    def __init__(self, data: mmap.mmap | bytes) -> None:
        if len(data) < _HEADER_SIZE or data[:8] != _SIGNATURE:
            raise JournalError("the file is not a systemd journal")
        if struct.unpack_from("<I", data, 12)[0] & ~_COMPRESSED_XZ:
            raise JournalError("the file is a systemd journal of a version that this server does not read")
        self._data = data
        # The fields read so far, by offset: most are shared by many entries. ``None`` is one that is not shown.
        self._fields: dict[int, tuple[bytes, str] | None] = {}
        # Each array of entries by where its offsets start, and how many entries come before it.
        self._arrays: list[int] = []
        self._before: list[int] = []
        written, = struct.unpack_from("<Q", data, 152)
        offset, = struct.unpack_from("<Q", data, 176)
        self.total, last = 0, 0
        while offset and self.total < written:
            try:
                # They are written one after the other, so one that is not further on would be a circle.
                if offset <= last:
                    break
                size = self._object(offset, _ENTRY_ARRAY, _ARRAY_ITEMS)
            except _Damaged:
                break
            self._arrays.append(offset + _ARRAY_ITEMS)
            self._before.append(self.total)
            # The last array has room for entries to come.
            self.total = min(self.total + (size - _ARRAY_ITEMS) // 8, written)
            last, offset = offset, struct.unpack_from("<Q", data, offset + 16)[0]
        # Those that the header counts and no array leads to.
        self.lost = written - self.total

    def entry(self, number: int) -> dict[str, object]:
        """The entry of that number, counted from 0 for the oldest, with what is shown of it."""
        array = bisect_right(self._before, number) - 1
        offset, = struct.unpack_from("<Q", self._data, self._arrays[array] + 8 * (number - self._before[array]))
        size = self._object(offset, _ENTRY, _ENTRY_ITEMS)
        micros, = struct.unpack_from("<Q", self._data, offset + 24)
        fields: dict[bytes, str] = {}
        for item in range(offset + _ENTRY_ITEMS, offset + size - 15, 16):
            field = self._field(struct.unpack_from("<Q", self._data, item)[0])
            if field is not None:
                fields.setdefault(*field)
        try:
            at = (_EPOCH + timedelta(microseconds=micros)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        except OverflowError:
            raise _Damaged from None
        level = fields.get(b"PRIORITY", "")
        message = _COLOUR.sub("", fields.get(b"MESSAGE", "")).rstrip()
        return {
            "at": at,
            "priority": int(level) if re.fullmatch("[0-7]", level) else None,
            "source": fields.get(b"SYSLOG_IDENTIFIER") or fields.get(b"_COMM"),
            "unit": fields.get(b"_SYSTEMD_UNIT"),
            "pid": fields.get(b"_PID") or fields.get(b"SYSLOG_PID"),
            "message": message if len(message) <= _MESSAGE_MAX else message[:_MESSAGE_MAX] + "…",
        }

    def _object(self, offset: int, kind: int, least: int) -> int:
        """The size of the object at ``offset``, which is of that kind, at least so large and whole."""
        if offset % 8 or not _HEADER_SIZE <= offset <= len(self._data) - 16:
            raise _Damaged
        size, = struct.unpack_from("<Q", self._data, offset + 8)
        if self._data[offset] != kind or not least <= size <= len(self._data) - offset:
            raise _Damaged
        return size

    def _field(self, offset: int) -> tuple[bytes, str] | None:
        if offset not in self._fields:
            size = self._object(offset, _DATA, _DATA_PAYLOAD)
            held = self._data[offset + _DATA_PAYLOAD : offset + size]
            packed = self._data[offset + 1]
            if packed == _COMPRESSED_XZ:
                try:
                    held = lzma.LZMADecompressor(lzma.FORMAT_XZ, _XZ_MEMORY).decompress(held, _FIELD_MAX)
                except lzma.LZMAError:
                    raise _Damaged from None
            elif packed:
                raise _Damaged
            name, _, value = held[:_FIELD_MAX].partition(b"=")
            self._fields[offset] = (name, value.decode("utf-8", "replace")) if name in _FIELDS else None
        return self._fields[offset]


def read(file: BinaryIO, *, before: int | None = None, priority: int | None = None, search: str = "") -> dict[str, object]:
    """The last entries of a journal, oldest first, or the last of those ``before`` an entry of that number.

    With a ``priority``, only those at least that urgent, 0 being the most and
    7 the least; with a ``search``, only those whose message, source or unit
    has that text, in either case. ``before`` in the answer is what to give to
    go on from, and ``None`` at the start of the file. ``total`` is how many
    entries the file has, and ``unread`` how many of those looked at, or lost
    altogether, could not be read.
    """
    if not file.seek(0, 2):
        raise JournalError("the file is empty")
    with mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
        return _read(data, before, priority, search)


def _read(data: mmap.mmap | bytes, before: int | None = None, priority: int | None = None, search: str = "") -> dict[str, object]:
    """``read``, of what the file holds."""
    journal = _Journal(data)
    wanted = search.casefold()
    found: list[dict[str, object]] = []
    unread = journal.lost if before is None else 0
    at = journal.total if before is None else min(before, journal.total)
    stop = max(0, at - _SCAN_MAX)
    while at > stop and len(found) < ENTRIES:
        at -= 1
        try:
            entry = journal.entry(at)
        except _Damaged:
            unread += 1
            continue
        if priority is not None and (entry["priority"] is None or entry["priority"] > priority):
            continue
        if wanted and not any(wanted in (entry[name] or "").casefold() for name in ("message", "source", "unit")):
            continue
        found.append(entry)
    return {"entries": found[::-1], "before": at or None, "total": journal.total + journal.lost, "unread": unread}
