"""The reading of systemd journals, from files made here: no robot's own is in the repository."""

import lzma
import struct
import tempfile
import unittest
from unittest import mock

from deorbit import journal
from deorbit.journal import JournalError, read

START = 1_798_330_573_104_958  # 2026-12-27T00:16:13.104Z, in microseconds
HEADER = 240


def written(*entries: dict[str, str | bytes], packed: bool = False, room: int = 4, flags: int = 1) -> bytes:
    """A journal of ``entries``, a second apart, each its fields by name; ``room`` is how many the first array of them has."""
    body = bytearray(HEADER)
    known: dict[bytes, int] = {}

    def add(kind: int, content: bytes, flag: int = 0) -> int:
        body.extend(bytes(-len(body) % 8))
        offset = len(body)
        body.extend(struct.pack("<BB6xQ", kind, flag, 16 + len(content)) + content)
        return offset

    def field(name: str, value: str | bytes) -> int:
        held = name.encode() + b"=" + (value if isinstance(value, bytes) else value.encode())
        if held not in known:
            payload = lzma.compress(held, check=lzma.CHECK_NONE) if packed else held
            known[held] = add(1, bytes(48) + payload, int(packed))
        return known[held]

    offsets = []
    for number, fields in enumerate(entries):
        items = b"".join(struct.pack("<QQ", field(*each), 0) for each in fields.items())
        offsets.append(add(3, struct.pack("<QQQ24x", number + 1, START + number * 1_000_000, number) + items))
    first = last = 0
    left = offsets
    while left:
        # Each array is twice the one before it, and the last is not full, as systemd has them.
        array = add(6, struct.pack(f"<Q{room}Q", 0, *left[:room], *[0] * (room - len(left[:room]))))
        if last:
            struct.pack_into("<Q", body, last + 16, array)
        first, last, left, room = first or array, array, left[room:], room * 2
    struct.pack_into("<8sII", body, 0, b"LPKSHHRH", 0, flags)
    struct.pack_into("<Q", body, 88, HEADER)
    struct.pack_into("<Q", body, 152, len(offsets))
    struct.pack_into("<Q", body, 176, first)
    return bytes(body)


def numbered(count: int) -> list[dict[str, str]]:
    return [{"MESSAGE": f"line {n}", "PRIORITY": str(n % 8), "SYSLOG_IDENTIFIER": "even" if n % 2 == 0 else "odd"} for n in range(count)]


class JournalTests(unittest.TestCase):
    def read(self, data: bytes, **asked: object) -> dict[str, object]:
        with tempfile.TemporaryFile() as file:
            file.write(data)
            file.flush()
            return read(file, **asked)

    def messages(self, data: bytes, **asked: object) -> list[str]:
        return [entry["message"] for entry in self.read(data, **asked)["entries"]]

    def test_entries_and_their_fields(self) -> None:
        full = {"MESSAGE": "Started.", "PRIORITY": "6", "SYSLOG_IDENTIFIER": "systemd", "_COMM": "init", "_PID": "1",
                "_SYSTEMD_UNIT": "init.scope", "_HOSTNAME": "robot"}
        for packed in (False, True):
            with self.subTest(packed=packed):
                answer = self.read(written(full, {"MESSAGE": "bare"}, {"_COMM": "sh", "SYSLOG_PID": "7", "PRIORITY": "x"}, packed=packed))
                self.assertEqual((answer["before"], answer["total"], answer["unread"]), (None, 3, 0))
                self.assertEqual(answer["entries"], [
                    {"at": "2026-12-27T00:16:13.104Z", "priority": 6, "source": "systemd", "unit": "init.scope", "pid": "1", "message": "Started."},
                    {"at": "2026-12-27T00:16:14.104Z", "priority": None, "source": None, "unit": None, "pid": None, "message": "bare"},
                    {"at": "2026-12-27T00:16:15.104Z", "priority": None, "source": "sh", "unit": None, "pid": "7", "message": ""},
                ])

    def test_pages_from_the_end(self) -> None:
        data = written(*numbered(500))
        whole, before, sizes = [], None, []
        while True:
            answer = self.read(data, before=before)
            whole = answer["entries"] + whole
            sizes.append(len(answer["entries"]))
            before = answer["before"]
            if before is None:
                break
        self.assertEqual([entry["message"] for entry in whole], [f"line {n}" for n in range(500)])
        self.assertEqual(sizes, [200, 200, 100])
        self.assertEqual(self.messages(data, before=10**15)[-1], "line 499")

    def test_only_what_is_asked_for(self) -> None:
        data = written(*numbered(16))
        self.assertEqual(self.messages(data, priority=1), ["line 0", "line 1", "line 8", "line 9"])
        self.assertEqual(self.messages(data, search="LINE 1"), ["line 1", *(f"line {n}" for n in range(10, 16))])
        self.assertEqual(self.messages(data, search="odd", priority=1), ["line 1", "line 9"])
        # One without a priority is not known to be urgent.
        self.assertEqual(self.messages(written({"MESSAGE": "bare"}), priority=7), [])

    def test_search_that_stops_and_goes_on(self) -> None:
        data = written({"MESSAGE": "needle"}, *numbered(30))
        with mock.patch.object(journal, "_SCAN_MAX", 20):
            answer = self.read(data, search="needle")
            self.assertEqual((answer["entries"], answer["before"]), ([], 11))
            answer = self.read(data, search="needle", before=11)
        self.assertEqual(([entry["message"] for entry in answer["entries"]], answer["before"]), (["needle"], None))

    def test_text_of_any_kind(self) -> None:
        data = written({"MESSAGE": b"\x1b[31mred\x1b[0m a=b \xff\n"}, {"MESSAGE": "x" * 200_000})
        first, long = self.messages(data)
        self.assertEqual(first, "red a=b \ufffd")
        self.assertEqual(long, "x" * journal._MESSAGE_MAX + "…")
        # However much a field unpacks to, no more of it is taken.
        self.assertEqual(self.messages(written({"MESSAGE": "y" * 5_000_000}, packed=True)), ["y" * journal._MESSAGE_MAX + "…"])

    def test_files_that_are_no_journal(self) -> None:
        for data, said in ((b"", "empty"), (b"LPKSHHRH", "not a systemd journal"), (b"x" * 1000, "not a systemd journal"),
                           (written(flags=0b1001), "version")):
            with self.subTest(said), self.assertRaisesRegex(JournalError, said):
                self.read(data)
        self.assertEqual(self.read(written()), {"entries": [], "before": None, "total": 0, "unread": 0})

    def test_damaged_file(self) -> None:
        whole = written(*numbered(20))
        # Not from files, of which there would be thousands, each slow to map on macOS.
        # Cut off, or with any of its numbers other than they were, it gives what can be read and never fails or hangs.
        for size in range(HEADER, len(whole), 97):
            answer = journal._read(whole[:size])
            self.assertEqual(len(answer["entries"]) + answer["unread"], 20)
        for offset in range(HEADER, len(whole) - 8, 8):
            for number in (0, 8, HEADER, 2**64 - 1):
                data = bytearray(whole)
                struct.pack_into("<Q", data, offset, number)
                answer = journal._read(bytes(data))
                self.assertLessEqual(len(answer["entries"]), 20)

    def test_chain_that_goes_round(self) -> None:
        data = bytearray(written(*numbered(20)))
        first, = struct.unpack_from("<Q", data, 176)
        struct.pack_into("<Q", data, first + 16, first)
        struct.pack_into("<Q", data, 152, 10**12)
        answer = self.read(bytes(data))
        self.assertEqual(([entry["message"] for entry in answer["entries"]], answer["unread"]), ([f"line {n}" for n in range(4)], 10**12 - 4))


if __name__ == "__main__":
    unittest.main()
