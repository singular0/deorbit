"""The log files robots upload: which are expected, the URL each is sent to, and the files that arrived.

A robot asked for its logs lists the files it has, is given a URL for each,
and sends each to its URL by HTTP ``PUT``, one after the other, telling the
server how each went (section 7.4 of the spec). The web listener takes those
requests and hands them on to ``LogUploads.receive``.
"""

import asyncio
import contextlib
import logging
import os
import secrets
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from .auth import RobotId
from .store import Store, StoreError

log = logging.getLogger(__name__)

# How long after it was asked a robot may still list its files, in seconds.
_LIST_TIMEOUT = 5 * 60.0
# How long the URLs of a list are good for after the robot last did something about one of them. It sends the files
# one after the other, so the last of a long list may be sent long after the first.
_URL_LIFETIME = 60 * 60.0
# How long a robot may send nothing of a file it has begun to send.
_STALL_TIMEOUT = 30.0
# The largest file taken. The spec gives no limit, and this is only there to keep a disk from being filled by one.
SIZE_MAX = 256 * 1024 * 1024
# The most files taken of one list, and the most characters kept of why one was not sent.
_FILES_MAX = 1000
_ERROR_MAX = 500
_CHUNK = 64 * 1024


class _Broken(Exception):
    """A file stopped coming before its end; the message says why."""


@dataclass(eq=False)
class _Upload:
    """A file that a robot was given a URL for."""

    robot: RobotId
    log_id: str
    path: str  # as the robot has it, which nothing here is ever opened by
    until: float
    busy: bool = False


async def _chunk(reader: asyncio.StreamReader, most: int) -> bytes:
    try:
        async with asyncio.timeout(_STALL_TIMEOUT):
            chunk = await reader.read(most)
    except TimeoutError:
        raise _Broken(f"nothing came for {_STALL_TIMEOUT:g} s") from None
    except OSError as exc:
        raise _Broken(str(exc) or type(exc).__name__) from None
    if not chunk:
        raise _Broken("the connection was closed")
    return chunk


class LogUploads:
    """What is expected is kept in memory only: a restart ends the uploads under way, and the files that arrived stay."""

    def __init__(self, store: Store, directory: Path) -> None:
        self._store = store
        self._directory = directory
        # The requests for logs that a robot has not answered with a list yet, oldest first: for each, what the URLs
        # are to start with, and until when.
        self._asked: dict[RobotId, list[tuple[str, float]]] = {}
        # The files that may still be sent, by the secret at the end of their URL.
        self._open: dict[str, _Upload] = {}
        # What a server that was stopped in the middle of a file left of it.
        with contextlib.suppress(OSError):
            for part in directory.glob("*.part"):
                part.unlink()

    def expect(self, robot: RobotId, base: str) -> Callable[[], None]:
        """Have the next list of files from the robot answered with URLs that start with ``base``, and return what undoes that.

        This is done before the robot is asked, since its list may follow its
        answer at once. Undone, a list that was expected before still is: a
        robot refuses to be asked again while it is at an earlier request.
        """
        asked = (base, time.monotonic() + _LIST_TIMEOUT)
        self._asked.setdefault(robot, []).append(asked)

        def undo() -> None:
            # By identity, as two may be equal. None is left of one that was answered, or has run out.
            self._asked[robot] = [other for other in self._asked.get(robot, []) if other is not asked]

        return undo

    def offer(self, robot: RobotId, files: object) -> list[dict[str, str]] | None:
        """The URLs for the ``files`` a robot lists, each with its ``path`` and ``log_id``, or ``None`` when it was not asked for any."""
        self._expire()
        if not self._asked.get(robot):
            return None
        base, _ = self._asked[robot].pop(0)
        rows: dict[str, dict[str, object]] = {}
        for file in files if isinstance(files, list) else []:
            row = self._row(file)
            if row is None or len(rows) >= _FILES_MAX:
                log.warning("[%s] a log file is not taken: %.200r", robot, file)
            else:
                rows.setdefault(row["path"], row)
        if not rows or not self._store.add_logs(robot, list(rows.values())):
            return []
        until, urls = time.monotonic() + _URL_LIFETIME, []
        for row in rows.values():
            if row["error"]:
                continue
            token = secrets.token_urlsafe(32)
            self._open[token] = _Upload(robot, row["log_id"], row["path"], until)
            urls.append({"path": row["path"], "url": base + token, "log_id": row["log_id"]})
        return urls

    def report(self, robot: RobotId, log_id: object, state: object, errors: object) -> None:
        """Note what a robot says of a file. It may say so more than once, and may take one that arrived for one that failed."""
        if state != "failed" or not isinstance(log_id, str):
            return
        self._shut(robot, log_id)
        self._extend(robot)
        said = errors[0] if isinstance(errors, list) and errors else None
        # What UTF-8 cannot carry would fail to be written.
        why = said[:_ERROR_MAX].encode("utf-8", "replace").decode() if isinstance(said, str) and said else "no reason given"
        self._store.fail_log(robot, log_id, why)

    async def receive(self, token: str, length: int, reader: asyncio.StreamReader, begin: Callable[[], None]) -> int:
        """Take the file of ``length`` bytes that follows from ``reader``, and return the HTTP status to answer with: 200 once it is kept.

        ``begin`` is called once the file is to be read, and not for one that is refused.
        """
        self._expire()
        upload = self._open.get(token)
        if upload is None:
            return 404
        if upload.busy:
            return 409
        if length > SIZE_MAX:
            log.warning("[%s] log file %r is not taken: %d bytes", upload.robot, upload.path, length)
            return 413
        part = self._directory / f"{upload.log_id}.part"
        left, upload.busy = length, True
        try:
            self._directory.mkdir(parents=True, exist_ok=True)
            with part.open("wb") as file:
                begin()
                while left:
                    chunk = await _chunk(reader, min(left, _CHUNK))
                    file.write(chunk)
                    left -= len(chunk)
                    # It may have been deleted meanwhile, or its robot, or the robot may have given it up.
                    if self._open.get(token) is not upload:
                        return 404
                # On the disk before the database says that it is. Not inline, as this may take a while.
                file.flush()
                await asyncio.to_thread(os.fsync, file.fileno())
            if self._open.get(token) is not upload:
                return 404
            kept = part.replace(self._file(upload.log_id))
            if not self._store.receive_log(upload.robot, upload.log_id, length):
                kept.unlink()
                return 500
            del self._open[token]
            return 200
        except _Broken as exc:
            log.warning("[%s] log file %r broke off with %d of %d bytes to come: %s", upload.robot, upload.path, left, length, exc)
            return 400
        except OSError as exc:
            log.error("[%s] log file %r not saved: %s", upload.robot, upload.path, exc)
            return 500
        finally:
            upload.busy = False
            self._extend(upload.robot)
            with contextlib.suppress(OSError):
                part.unlink(missing_ok=True)

    def listed(self, robot: RobotId, limit: int) -> list[dict[str, object]]:
        """The robot's last ``limit`` log files, newest first, each with its ``state``.

        That is ``received``; ``failed``, as the robot said; ``waiting``, while
        its URL is good; or ``missing``, for one that never came.
        """
        self._expire()
        waiting = {upload.log_id for upload in self._open.values() if upload.robot == robot}
        return [
            {**row, "state": "received" if row["received_at"] else "failed" if row["error"] else
             "waiting" if row["log_id"] in waiting else "missing"}
            for row in self._store.logs(robot, limit)
        ]

    def open(self, robot: RobotId, log_id: str) -> tuple[str, BinaryIO] | None:
        """The path that the robot has a file under, and the file itself, open to be read, or ``None`` when it is not here."""
        row = self._store.log(robot, log_id)
        if row is None or not row["received_at"]:
            return None
        try:
            return row["path"], self._file(row["log_id"]).open("rb")
        except OSError as exc:
            log.error("[%s] log file %r cannot be read: %s", robot, row["path"], exc)
            return None

    def delete(self, robot: RobotId, log_id: str | None = None) -> bool:
        """Delete that log file of the robot's, or all of them, and say whether they are gone, as they are when it never had any."""
        rows = self._store.logs(robot) if log_id is None else [self._store.log(robot, log_id)]
        try:
            for row in filter(None, rows):
                # A file that is on its way is not kept when it is here.
                self._shut(robot, row["log_id"])
                self._file(row["log_id"]).unlink(missing_ok=True)
        except OSError as exc:
            # The rows stay, so that what is left can be asked for again.
            log.error("[%s] a log file could not be deleted: %s", robot, exc)
            return False
        return self._store.delete_logs(robot, log_id)

    def forget(self, robot: RobotId) -> bool:
        """Expect nothing more of the robot, delete its log files, and say whether they are gone."""
        self._asked.pop(robot, None)
        try:
            return self.delete(robot)
        except StoreError as exc:
            log.error("[%s] its log files could not be deleted: %s", robot, exc)
            return False

    @staticmethod
    def _row(file: object) -> dict[str, object] | None:
        """What is kept of a file as a robot lists it, or ``None`` when it cannot be asked for."""
        given = file if isinstance(file, dict) else {}
        path, kind, modified, size = (given.get(name) for name in ("path", "type", "last_mtime", "size"))
        if not isinstance(path, str) or not path:
            return None
        texts = [text if isinstance(text, str) else None for text in (path, kind, modified)]
        try:
            "".join(filter(None, texts)).encode()  # a lone surrogate would fail the whole list when it is written
        except UnicodeError:
            return None
        size = size if type(size) is int and size >= 0 else None
        # One that is too large is listed as failed, so that whoever asked for it sees why it is not here.
        error = f"larger than the {SIZE_MAX} bytes this server takes" if size is not None and size > SIZE_MAX else None
        return {"log_id": str(uuid.uuid4()), "path": path, "type": texts[1], "modified": texts[2], "size": size, "error": error}

    def _file(self, log_id: str) -> Path:
        # By an id made here, never by a path or a name off the wire.
        return self._directory / f"{log_id}.log"

    def _shut(self, robot: RobotId, log_id: str) -> None:
        """Take the file at its URL no more."""
        for token, upload in list(self._open.items()):
            if upload.log_id == log_id and upload.robot == robot:
                del self._open[token]

    def _extend(self, robot: RobotId) -> None:
        """Keep the URLs of the files that the robot has yet to come to."""
        until = time.monotonic() + _URL_LIFETIME
        for upload in self._open.values():
            if upload.robot == robot:
                upload.until = until

    def _expire(self) -> None:
        """Let go of what has not come in time, but for a file that is coming."""
        at = time.monotonic()
        self._asked = {robot: left for robot, asked in self._asked.items() if (left := [each for each in asked if each[1] > at])}
        self._open = {token: upload for token, upload in self._open.items() if upload.until > at or upload.busy}
