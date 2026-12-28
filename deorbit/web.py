"""Web UI: a plain HTTP listener that shows the robots in the database with their events and maps, names a robot and its maps, sends it commands, reads and changes its schedule and its settings, asks it what it says of itself, has it keep and drop floor plans and their zones and no-go lines, has it upload its log files, which it takes and of which it shows the journals, and deletes it, one of its maps or its log files."""

import asyncio
import hashlib
import ipaddress
import json
import logging
import math
import re
import socket
import time
import unicodedata
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from http import HTTPStatus
from importlib import resources
from typing import TYPE_CHECKING, BinaryIO
from urllib.parse import parse_qs

from .auth import RobotId, model
from .commands import ZONES_MAX, command, floorplan, log_upload, question, restored, scheduled, scheduling, settings, track
from .journal import JournalError, read
from .session import Session, describe
from .store import StoreError, now

if TYPE_CHECKING:
    from .mqtt import Mqtt
    from .server import Server

log = logging.getLogger(__name__)

# What a browser loads, by request path: the file in static/ and its content
# type. The files are read once at startup, so no file name is ever built from
# a request.
_PAGES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/map.js": ("map.js", "text/javascript; charset=utf-8"),
    "/theme.js": ("theme.js", "text/javascript; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
    # The browser-side helpers that "Bind a robot" loads to talk to a robot over WebUSB.
    "/neato-config.js": ("neato-config.js", "text/javascript; charset=utf-8"),
    "/mtp-client.js": ("mtp-client.js", "text/javascript; charset=utf-8"),
    "/webusb-transport.js": ("webusb-transport.js", "text/javascript; charset=utf-8"),
    "/mtp-fs.js": ("mtp-fs.js", "text/javascript; charset=utf-8"),
}
# What index.html holds where the server writes the version of the page into it.
_VERSION_MARK = b"{version}"
_JSON = "application/json"
_TEXT = "text/plain; charset=utf-8"

# How long a connection has to send its request, and then to take the response.
_TIMEOUT = 10.0
# How long a robot has to answer a command. The page waits a little longer for
# the answer to its request.
_COMMAND_TIMEOUT = 10.0
# How long the robot has to give its schedule before a zone of it is changed, and then again to have the modes
# of its events put back after that. Both come on top of the time it has for the change itself.
_SCHEDULE_TIMEOUT = 5.0
# The longest request line and headers read. A browser sends every cookie it
# holds for the host, whichever port set it, so this is not kept tight.
_MAX_HEAD = 64 * 1024

# How many of its latest events come with a robot when the request names no
# number, and the most that do.
_EVENTS = 25
_MAX_EVENTS = 1000
# The same for its maps. Each comes without its binaries, but is read whole to
# leave them out, so these are kept lower.
_MAPS = 10
_MAX_MAPS = 100
# The same for its log files.
_LOGS = 25
_MAX_LOGS = 1000
# The largest number a row of a table can have, which is the most the ``id`` of a map can be.
_MAX_ID = 2**63 - 1
# The most characters the name given to a robot, or to a map, may have.
_MAX_NAME = 64

# What only the Logs and Debug tabs ask for, which are there with the ``diagnostics`` setting on.
_DIAGNOSTICS = frozenset({"/api/ask", "/api/logs", "/api/log", "/api/log_delete", "/api/journal"})

# What the path of a URL that a robot is given for a log file starts with. The rest is the secret that lets it send one there.
_UPLOADS = "/logs/"
# How much of a log file is read at once to be sent to a browser.
_CHUNK = 64 * 1024

# Sent with every response. Each connection carries one request. Nothing is
# cached, so a state on screen is never a stale one and an upgraded server is
# never shown through the old page. The page shows text that robots sent: it
# adds that as text, and the policy keeps it from running even if it did not.
_HEADERS = (
    "Connection: close\r\n"
    "Cache-Control: no-store\r\n"
    "X-Content-Type-Options: nosniff\r\n"
    "Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'\r\n"
)


class WebError(Exception):
    """The web UI cannot listen on its address."""


class _Early(bytes):
    """A response given before all that the request has was read."""


@dataclass
class _Download:
    """A response whose body is a file: what comes before that, and the file, which whoever sends it closes."""

    head: bytes
    file: BinaryIO


def _finite(value: object) -> object:
    """``value``, or its text when it is an infinity, which SQLite reads out of a number beyond its range and JSON cannot write."""
    return str(value) if isinstance(value, float) and not math.isfinite(value) else value


def _json(value: object) -> bytes:
    return json.dumps(value, separators=(",", ":"), allow_nan=False).encode()


def _named(asked: dict[str, list[str]]) -> RobotId:
    """The robot a query names, which is none in the database when it names none."""
    # In the query, not the path: a vendor or serial may hold "/" or be "..",
    # which a browser would not leave in a path.
    return RobotId(*(asked.get(name, [""])[0].lower() for name in ("vendor", "serial")))


def _number(asked: dict[str, list[str]], name: str, most: int, default: int | None = None) -> int | None:
    """The number from 1 to ``most`` that a query gives as ``name``, or ``None`` when what it gives is not one."""
    try:
        number = int(asked.get(name, [default])[0])
    except (TypeError, ValueError):  # no number at all and no default, or not a number
        return None
    return number if 1 <= number <= most else None


def _name(asked: dict[str, list[str]]) -> str | None:
    """The name a query gives a robot or a map, as it is kept, or ``None`` when it gives none; one that is refused is a ``ValueError`` that says why."""
    # A name is one line: whatever white space it came with, its words end up a space apart.
    name = " ".join(asked.get("name", [""])[0].split())
    if len(name) > _MAX_NAME:
        raise ValueError(f"name must be at most {_MAX_NAME} characters")
    if any(unicodedata.category(character) == "Cc" for character in name):
        raise ValueError("name must not hold control characters")
    return name or None


def _version(pages: dict[str, tuple[str, bytes]]) -> str:
    """The version of the page that is made of ``pages``: a digest of every file, which any change to one of them changes."""
    digest = hashlib.sha256()
    for path, (_, body) in pages.items():
        # Each file with its length before it, so that bytes moved from one file to the next are a change too.
        digest.update(f"{path}\n{len(body)}\n".encode())
        digest.update(body)
    return digest.hexdigest()[:16]


def _response(status: int, kind: str, body: bytes, *, extra: str = "", bodiless: bool = False, size: int | None = None) -> bytes:
    """A whole response, or with the ``size`` of a body that follows by itself, the head of one."""
    head = (
        f"HTTP/1.1 {status} {HTTPStatus(status).phrase}\r\n"
        f"Content-Type: {kind}\r\n"
        f"Content-Length: {len(body) if size is None else size}\r\n"
        f"{_HEADERS}{extra}\r\n"
    )
    return head.encode("ascii") + (b"" if bodiless else body)


def _refusal(status: int, extra: str = "") -> bytes:
    return _response(status, _TEXT, f"{HTTPStatus(status).phrase}\n".encode(), extra=extra)


def _headers(head: bytes) -> dict[str, list[str]]:
    """What a request gives for each header, by its name in lowercase."""
    said: dict[str, list[str]] = {}
    for line in head.decode("latin-1").split("\r\n")[1:]:
        name, _, value = line.partition(":")
        said.setdefault(name.lower(), []).append(value.strip())
    return said


def _file_name(path: str) -> str:
    """The name a browser is to save a file under that a robot has at ``path``, which is of the robot's making."""
    return re.sub(r"[^A-Za-z0-9._-]", "_", path.rpartition("/")[2]).lstrip(".") or "log"


def _own_page(head: bytes) -> bool:
    """Whether a request comes from a page that this server served.

    A browser names the site a request comes from in ``Origin``, and for the
    UI's own page that is the host the request was sent to. A request from any
    other site fails this, and so does one that names no origin at all.
    """
    said = _headers(head)
    hosts, origins = ([value.lower() for value in said.get(name, [])] for name in ("host", "origin"))
    if len(hosts) != 1 or len(origins) != 1:
        return False
    scheme, _, origin = origins[0].partition("://")
    return scheme in ("http", "https") and hosts[0] != "" and origin == hosts[0]


def _loopback(host: str) -> bool:
    """Whether ``host`` is an address that only this machine reaches."""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:  # a name
        return host.lower() == "localhost"


class Web:
    def __init__(self, server: "Server", mqtt: "Mqtt | None" = None) -> None:
        self._config = server.config
        self._store = server.store
        self._sessions = server.sessions
        self._delete_robot = server.delete
        self._uploads = server.uploads
        self._mqtt = mqtt  # Home Assistant, where the server is set to put the robots there
        static = resources.files(__package__) / "static"
        self._pages = {path: (kind, (static / name).read_bytes()) for path, (name, kind) in _PAGES.items()}
        # The files are read once, so a page that a server started with other files gave is out of date. The page
        # is given the version it is of in index.html, and the answers it polls for give the one the server has.
        self._version = _version(self._pages)
        kind, page = self._pages["/"]
        self._pages["/"] = kind, page.replace(_VERSION_MARK, self._version.encode())
        # What is sent on to a robot, and what changes the database. Reading a
        # schedule or a setting is the first of those, so that is no GET either.
        self._posts = {
            "/api/command": self._command,
            "/api/schedule": self._schedule,
            "/api/settings": self._settings,
            "/api/ask": self._ask,
            "/api/run": self._run,
            "/api/floorplan": self._floorplan,
            "/api/track": self._track,
            "/api/name": self._rename,
            "/api/map_name": self._rename_map,
            "/api/map_delete": self._delete_map,
            "/api/logs": self._request_logs,
            "/api/log_delete": self._delete_logs,
            "/api/delete": self._delete,
        }
        self._listener: asyncio.Server | None = None
        self._connections: set[asyncio.Task] = set()
        # The maps a robot is being asked to keep as a floor plan, by robot and id, once for each time it is.
        self._making: list[tuple[RobotId, int]] = []
        # The UUID of a new zone that a robot may keep though it did not say so, by robot and floor plan.
        self._unsure_zones: dict[tuple[RobotId, str], str] = {}

    @property
    def port(self) -> int:
        return self._listener.sockets[0].getsockname()[1]

    async def start(self) -> None:
        host, port = self._config.web_host, self._config.web_port
        try:
            listener = socket.create_server((host, port))
        except OSError as exc:
            raise WebError(f"cannot serve the web UI on {host}:{port}: {exc.strerror or exc}") from exc
        self._listener = await asyncio.start_server(self._handle, sock=listener, limit=_MAX_HEAD)
        log.info("web UI on http://%s:%d, open to anyone who can reach it", host, self.port)

    async def stop(self) -> None:
        if self._listener is None:
            return
        self._listener.close()
        for task in self._connections:
            task.cancel()
        await asyncio.gather(*self._connections, return_exceptions=True)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        self._connections.add(task)
        try:
            # Not under a timeout as a whole: a command waits for its robot, which has a limit of its own.
            peer = writer.get_extra_info("peername")
            answer = await self._respond(reader, writer, peer[0] if peer else "?")
            if isinstance(answer, _Download):
                answer = await self._send_file(writer, answer)
            async with asyncio.timeout(_TIMEOUT):
                writer.write(answer)
                if isinstance(answer, _Early):
                    # Closed with something left to read, the connection would be reset, and the answer lost with it.
                    # So it is closed at this end only, and what still comes is read and dropped.
                    writer.write_eof()
                    while await reader.read(_CHUNK):
                        await asyncio.sleep(0)
                writer.close()  # once what was just written has gone out
                await writer.wait_closed()
        except (TimeoutError, OSError):
            pass  # a browser that stalls or goes away is nothing to report
        finally:
            self._connections.discard(task)
            # Not a connection closing with nothing left to send, which ends by itself. Where the last of an answer
            # went out after close(), asyncio has ended it already, and in a way that makes abort fail.
            if not writer.transport.is_closing() or writer.transport.get_write_buffer_size():
                writer.transport.abort()

    async def _send_file(self, writer: asyncio.StreamWriter, answer: _Download) -> bytes:
        """Send all of a response whose body is a file but the end of it, which is returned."""
        with answer.file as file:
            rest = answer.head
            while chunk := file.read(_CHUNK):
                # A limit to each part, not to the whole, which may be large.
                async with asyncio.timeout(_TIMEOUT):
                    writer.write(rest)
                    await writer.drain()
                # drain returns at once where the browser keeps up, which would leave nothing else a turn.
                await asyncio.sleep(0)
                rest = chunk
        return rest

    async def _respond(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, client: str) -> bytes | _Download:
        """Read one request and return the whole response to it."""
        try:
            async with asyncio.timeout(_TIMEOUT):
                head = await reader.readuntil(b"\r\n\r\n")
        except asyncio.IncompleteReadError:
            return b""  # closed without asking, as a browser does with a connection it opened in advance
        except asyncio.LimitOverrunError:
            head, answer, took = b"", _refusal(431), 0.0
        else:
            started = time.monotonic()
            answer = await self._answer(head, reader, writer)
            took = time.monotonic() - started
        if log.isEnabledFor(logging.DEBUG):
            # The request line as given, quoted since anyone may send anything, and the status that _response wrote.
            line = head.split(b"\r\n", 1)[0].decode("latin-1")
            status = (answer.head if isinstance(answer, _Download) else answer)[9:12].decode()
            log.debug("web UI: %s %r: %s in %.0f ms", client, line, status, took * 1000)
        return answer

    async def _answer(self, head: bytes, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> bytes | _Download:
        """The whole response to a request of this head. Only a log file that a robot sends has a body, which is read here."""
        try:
            method, target, version = head.split(b"\r\n", 1)[0].decode("ascii").split(" ")
        except ValueError:  # not three parts, or not ASCII
            return _refusal(400)
        if not version.startswith("HTTP/1.") or not target.startswith("/"):
            return _refusal(400)
        path, _, query = target.partition("?")
        if path.startswith(_UPLOADS):
            # From a robot and from no page, so what lets it in is the secret in the path.
            if method != "PUT":
                return _refusal(405, "Allow: PUT\r\n")
            return await self._receive(path.removeprefix(_UPLOADS), _headers(head), reader, writer)
        if path in _DIAGNOSTICS and not self._config.diagnostics:
            return _response(404, _JSON, _json({"error": "the diagnostics setting of the server is off"}), bodiless=method == "HEAD")
        try:
            if path in self._posts:
                if method != "POST":
                    return _refusal(405, "Allow: POST\r\n")
                # The UI has no login, so this is all that keeps another site, open in the
                # same browser, from commanding, naming or deleting a robot through it.
                if not _own_page(head):
                    return _response(403, _JSON, _json({"error": "a command is taken only from this server's own page"}))
                status, kind, body = await self._posts[path](query)
            elif method not in ("GET", "HEAD"):
                return _refusal(405, "Allow: GET, HEAD\r\n")
            elif path == "/api/log" and (found := self._open_log(query)):
                name, file = found
                size = file.seek(0, 2)
                file.seek(0)
                extra = f'Content-Disposition: attachment; filename="{_file_name(name)}"\r\n'
                # Its head has the size of the file and not of the body it is made with, which is none.
                start = _response(200, "application/octet-stream", b"", extra=extra, size=size)
                if method == "HEAD":
                    file.close()
                    return start
                return _Download(start, file)
            elif path == "/api/journal":
                status, kind, body = await self._journal(query)
            else:
                status, kind, body = self._route(path, query)
        except StoreError as exc:
            log.error("web UI: %s", exc)
            status, kind, body = 503, _JSON, _json({"error": str(exc)})
        return _response(status, kind, body, bodiless=method == "HEAD")

    def _route(self, path: str, query: str) -> tuple[int, str, bytes]:
        if path in self._pages:
            return 200, *self._pages[path]
        if path == "/api/setup":
            # What "Bind a robot" needs to point a robot at this server: the address
            # to write into its hosts file, and the CA it must trust. Both are
            # public; the CA private key beside the cert is never read here.
            return 200, _JSON, _json({"address": self._config.public_address, "ca": self._ca()})
        if path == "/api/robots":
            robots = [self._robot(row) for row in self._store.robots()]
            answer = {"now": now(), "version": self._version, "home_assistant": self._home_assistant(), "robots": robots}
            return 200, _JSON, _json(answer)
        if path == "/api/robot":
            asked = parse_qs(query)
            limits = {}
            for name, given, most in (("events", _EVENTS, _MAX_EVENTS), ("maps", _MAPS, _MAX_MAPS), ("logs", _LOGS, _MAX_LOGS)):
                limits[name] = _number(asked, name, most, given)
                if limits[name] is None:
                    return 400, _JSON, _json({"error": f"{name} must be a number from 1 to {most}"})
            robot = _named(asked)
            row = self._store.robot(robot)
            if row is None:
                return 404, _JSON, _json({"error": "no such robot in the database"})
            # One more of each than was asked for tells whether there are older ones.
            events = self._store.events(robot, limits["events"] + 1)
            maps = self._store.maps(robot, limits["maps"] + 1)
            logs = self._uploads.listed(robot, limits["logs"] + 1) if self._config.diagnostics else []
            listed, older = maps[: limits["maps"]], len(maps) > limits["maps"]
            answer = {
                "now": now(),
                "version": self._version,
                "home_assistant": self._home_assistant(),
                "diagnostics": self._config.diagnostics,
                "robot": self._robot(row),
                "events": events[: limits["events"]],
                "more": len(events) > limits["events"],
                "maps": listed,
                "more_maps": older,
                "floorplans": self._store.floorplans(robot),
                # The page shows a floor plan as the map it was made of, so such a map comes with the
                # robot however old it is: here if it is older than the maps that were asked for.
                "floorplan_maps": self._store.floorplan_maps(robot, listed[-1]["id"]) if older else [],
                "tracks": self._store.tracks(robot),
                # The event of an upload names its map by what the robot knows it by, and the map may be one of any age.
                "map_names": self._store.map_names(robot),
                "logs": logs[: limits["logs"]],
                "more_logs": len(logs) > limits["logs"],
            }
            return 200, _JSON, _json(answer)
        if path == "/api/map":
            # A map is named by its number and its robot, as the robot's page lists it.
            asked = parse_qs(query)
            number = _number(asked, "id", _MAX_ID)
            row = None if number is None else self._store.map(_named(asked), number)
            if row is None:
                return 404, _JSON, _json({"error": "no such map in the database"})
            return 200, _JSON, _json({"map": row})
        if path == "/api/log":  # one that was found is answered with the file itself
            return 404, _JSON, _json({"error": "no such log file on the server"})
        return 404, _TEXT, b"Not Found\n"

    async def _command(self, query: str) -> tuple[int, str, bytes]:
        """Send a robot the command the query names, and answer with what the robot said or why it said nothing."""
        asked = parse_qs(query)
        try:
            # A start may name the runs it is to clean, as JSON in the query as an event of a schedule is, and
            # checked whole before anything is sent: a robot may drop a body it cannot read without a word.
            ability, params = command(*(asked.get(key, [""])[0] for key in ("command", "runs")))
        except ValueError as exc:
            return 400, _JSON, _json({"error": str(exc)})
        # Whether the robot's last state said it would accept the command is not
        # looked at: that state may be out of date, and the robot answers for itself.
        # Of ``find_me`` it says nothing at all.
        return await self._call(_named(asked), ability, params)

    async def _schedule(self, query: str) -> tuple[int, str, bytes]:
        """Ask a robot for its schedule or for a change to it, as the query says, and answer as for a command."""
        asked = parse_qs(query)
        try:
            # The event comes as JSON in the query, so that here too no request body is read.
            # It is checked whole before anything is sent: a robot may drop a body it cannot read without a word.
            ability, params = scheduling(*(asked.get(key, [""])[0] for key in ("action", "id", "event")))
        except ValueError as exc:
            return 400, _JSON, _json({"error": str(exc)})
        return await self._call(_named(asked), ability, params)

    async def _settings(self, query: str) -> tuple[int, str, bytes]:
        """Ask a robot for one of its settings or for a change to one, as the query says, and answer as for a command."""
        asked = parse_qs(query)
        try:
            # As an event of a schedule: the value comes as JSON in the query, and is checked whole before anything is sent.
            ability, params = settings(*(asked.get(key, [""])[0] for key in ("action", "value")))
        except ValueError as exc:
            return 400, _JSON, _json({"error": str(exc)})
        return await self._call(_named(asked), ability, params)

    async def _ask(self, query: str) -> tuple[int, str, bytes]:
        """Ask a robot something of itself, as the query says, and answer as for a command. Nothing of what it says is kept but the event."""
        asked = parse_qs(query)
        try:
            ability, params = question(asked.get("ability", [""])[0])
        except ValueError as exc:
            return 400, _JSON, _json({"error": str(exc)})
        return await self._call(_named(asked), ability, params)

    async def _run(self, query: str) -> tuple[int, str, bytes]:
        """Ask a robot for the run under way, and answer as for a command.

        An open page asks this every few seconds of a run, so nothing of it is
        kept, not even the event. A robot with no run answers 503 (section 6.1 of the spec).
        """
        return await self._call(_named(parse_qs(query)), "cleaning.show", {}, quiet=True)

    async def _floorplan(self, query: str) -> tuple[int, str, bytes]:
        """Have a robot keep a map it uploaded as a floor plan, or drop a floor plan, as the query says, and answer as for a command."""
        asked = parse_qs(query)
        robot = _named(asked)
        action, rank_uuid, old = (asked.get(key, [""])[0] for key in ("action", "rank_uuid", "old_rank_uuid"))
        number, uploaded, nogo = None, None, None
        if action in ("promote", "update"):
            # A floor plan is made of a map in the database, which is named as ``/api/map`` has it named.
            number = _number(asked, "map", _MAX_ID)
            row = None if number is None else self._store.map(robot, number)
            if row is None:
                return 404, _JSON, _json({"error": "no such map in the database"})
            uploaded = row["map_json"]
        if action == "update":
            # The robot hands the zones on to the floor plan that takes the place of theirs, but drops the no-go lines it
            # is not sent again. They go as a new track, so that dropping the old one cannot take them with it.
            tracks = self._store.tracks(robot)
            lines = next((each for each in tracks if each["rank_uuid"] == old and each["type"] == "no-go"), None)
            nogo = None if lines is None else (str(uuid.uuid4()), json.loads(lines["shape_json"]))
        try:
            # The map is checked whole, as an event of a schedule is, before anything is sent.
            ability, params = floorplan(action, rank_uuid, old, uploaded, nogo)
        except ValueError as exc:
            return 400, _JSON, _json({"error": str(exc)})
        # A robot cannot be asked which floor plans it has, so what it accepts here is all the server knows of them.
        if action == "demote":
            noted = partial(self._store.delete_floorplan, robot, params["rank_uuid"])
        else:
            again = None if nogo is None else nogo[0]
            noted = partial(self._store.save_floorplan, robot, params["rank_uuid"], number, params["old_rank_uuid"], again)
        if number is None:
            return await self._call(robot, ability, params, noted)
        # The map is not deleted until the robot has answered, so that the floor plan is noted of the map it was
        # sent, and not of none, or of a later one that was given its id.
        self._making.append((robot, number))
        try:
            return await self._call(robot, ability, params, noted)
        finally:
            self._making.remove((robot, number))

    async def _track(self, query: str) -> tuple[int, str, bytes]:
        """Have a robot keep a zone of a floor plan or its no-go lines, or drop either, as the query says, and answer as for a command."""
        asked = parse_qs(query)
        robot = _named(asked)
        action, rank_uuid, track_uuid = (asked.get(key, [""])[0] for key in ("action", "rank_uuid", "track_uuid"))
        uploaded, was, new = None, None, False
        if action in ("zone", "nogo"):
            # A track is drawn on the map its floor plan was made of, so the floor plan has to be one the
            # server had the robot keep, and the map one the database still has.
            plan = next((row for row in self._store.floorplans(robot) if row["rank_uuid"] == rank_uuid), None)
            row = None if plan is None else self._store.map(robot, plan["map_id"])
            if row is None:
                return 404, _JSON, _json({"error": "no such floor plan in the database"})
            uploaded = row["map_json"]
            kind = "cleaning" if action == "zone" else "no-go"
            tracks = self._store.tracks(robot)
            known = [each["track_uuid"] for each in tracks if each["rank_uuid"] == rank_uuid and each["type"] == kind]
            if action == "nogo":
                # A floor plan has one track of no-go lines, which a change replaces.
                track_uuid = known[0] if known else str(uuid.uuid4())
            elif not track_uuid:
                # Each zone the page shows has a colour of its own, of which there are as many as a floor plan may have zones.
                if len(known) >= ZONES_MAX:
                    return 400, _JSON, _json({"error": f"the floor plan has {ZONES_MAX} zones, the most it may have"})
                new = True
            elif track_uuid not in known:
                return 404, _JSON, _json({"error": "no such zone of that floor plan in the database"})
            else:
                was = next(each["mode"] for each in tracks if each["track_uuid"] == track_uuid)
        try:
            # The zone or the lines come as JSON in the query, as an event of a schedule does, and are checked whole before anything is sent.
            given = asked.get("zone" if action == "zone" else "lines", [""])[0]
            if new:
                # One that the robot may keep unknown to the server is replaced by the next, which has its UUID.
                track_uuid = self._unsure_zones.get((robot, rank_uuid)) or str(uuid.uuid4())
            ability, params, kept = track(action, rank_uuid, track_uuid, given, uploaded)
        except ValueError as exc:
            return 400, _JSON, _json({"error": str(exc)})
        # As with a floor plan, what the robot accepts here is all the server knows of the tracks it has.
        if kept is None:
            # A robot answers 422 for a track it does not have, as when it dropped it and its answer was lost, so
            # that one is gone too.
            noted = partial(self._store.delete_tracks, robot, params["tracks"])
            return await self._call(robot, ability, params, noted, done=(200, 422))
        noted = partial(self._store.save_track, robot, rank_uuid, track_uuid, *kept)
        session = self._sessions.get(robot)
        if session is None:
            return await self._call(robot, ability, params, noted)
        if new:
            return await self._add_zone(robot, rank_uuid, track_uuid, ability, params, noted)
        if was is None:
            return await self._call(robot, ability, params, noted)
        # A zone that is changed may take the modes of its scheduled runs with it, so the schedule is read before and
        # what was lost of it is put back after (section 6.3 of the spec).
        try:
            async with asyncio.timeout(_SCHEDULE_TIMEOUT):
                before = await self._shown(session)
        except TimeoutError:
            before = None

        async def then(code: object) -> dict[str, object]:
            # With a 500 the zone stays as it was in the database, and so do its runs, for the change to be asked for again.
            kept_modes = await self._restore(session, before, track_uuid, was, kept[2] if code == 200 else was)
            if not kept_modes:
                log.warning("[%s] the modes of the scheduled runs of zone %s may have changed", robot, track_uuid)
            return {"modes_kept": kept_modes}

        return await self._call(robot, ability, params, noted, then)

    async def _add_zone(
        self, robot: RobotId, rank_uuid: str, track_uuid: str, ability: str, params: dict, noted: Callable[[], bool]
    ) -> tuple[int, str, bytes]:
        """Have a robot keep a new zone, and remember its UUID for the next one of the floor plan until the robot is known to have it.

        A robot that did not say so may keep it all the same (section 6.3 of
        the spec), and nothing would ever name it again.
        """
        plan, added = (robot, rank_uuid), False
        # Taken out meanwhile, so that two zones added at once are two.
        self._unsure_zones.pop(plan, None)

        def note() -> bool:
            nonlocal added
            added = noted()
            return added

        try:
            return await self._call(robot, ability, params, note)
        finally:
            if not added:
                self._unsure_zones[plan] = track_uuid

    async def _shown(self, session: Session) -> dict | None:
        """The schedule as the robot gives it, or ``None`` when it does not."""
        try:
            answer = await session.call("scheduling.show", origin="the web UI")
        except OSError:  # no answer, which ``call`` has logged
            return None
        body = answer.get("body")
        return body if answer.get("code") == 200 and isinstance(body, dict) else None

    async def _restore(self, session: Session, before: dict | None, track_uuid: str, was: str, mode: str) -> bool:
        """Put back the modes of the scheduled runs of a zone that saving it changed, and say whether each is known to be as it should."""
        if before is None:
            return False
        if not scheduled(before, track_uuid):
            return True
        try:
            async with asyncio.timeout(_SCHEDULE_TIMEOUT):
                after = await self._shown(session)
                if after is None:
                    return False
                answers = [await session.call(*change, origin="the web UI") for change in restored(before, after, track_uuid, was, mode)]
        except (OSError, ValueError):  # no answer in time, or an event that cannot be sent back
            return False
        return all(answer.get("code") == 200 for answer in answers)

    async def _rename(self, query: str) -> tuple[int, str, bytes]:
        """Give a robot the name in the query, or take away the one it has when the query has none."""
        asked = parse_qs(query)
        try:
            name = _name(asked)
        except ValueError as exc:
            return 400, _JSON, _json({"error": str(exc)})
        robot = _named(asked)
        # A name is the server's own, so the robot need not be connected. It has to be one
        # the UI shows, though: a name for any other would be a row that nothing reads.
        if self._store.robot(robot) is None:
            return 404, _JSON, _json({"error": "no such robot in the database"})
        if not self._store.save_name(robot, name):
            return 503, _JSON, _json({"error": "the name could not be saved to the database"})
        log.info("[%s] %s", robot, "goes by its serial again" if name is None else f"named {name!r}")
        return 200, _JSON, _json({"name": name})

    async def _rename_map(self, query: str) -> tuple[int, str, bytes]:
        """Give a robot's map the name in the query, or take away the one it has when the query has none."""
        asked = parse_qs(query)
        try:
            name = _name(asked)
        except ValueError as exc:
            return 400, _JSON, _json({"error": str(exc)})
        robot = _named(asked)
        # The server's own, as a robot's name is, and of a map in the database, which is named as ``/api/map`` has it named.
        number = _number(asked, "id", _MAX_ID)
        if number is None or self._store.map(robot, number) is None:
            return 404, _JSON, _json({"error": "no such map in the database"})
        if not self._store.save_map_name(robot, number, name):
            return 503, _JSON, _json({"error": "the name could not be saved to the database"})
        log.info("[%s] map %d %s", robot, number, "goes by its start time again" if name is None else f"named {name!r}")
        return 200, _JSON, _json({"name": name})

    async def _delete_map(self, query: str) -> tuple[int, str, bytes]:
        """Delete the robot's map that the query names, with its name."""
        asked = parse_qs(query)
        robot = _named(asked)
        # Of a map in the database, which is named as ``/api/map`` has it named. No ability has a robot delete
        # a map it uploaded, so the robot is sent nothing and need not be connected.
        number = _number(asked, "id", _MAX_ID)
        if number is None or self._store.map(robot, number) is None:
            return 404, _JSON, _json({"error": "no such map in the database"})
        # A floor plan is shown as the map it was made of, and its zones and no-go lines are drawn on that map.
        if any(plan["map_id"] == number for plan in self._store.floorplans(robot)):
            return 409, _JSON, _json({"error": "a floor plan was made of the map: demote it first"})
        if (robot, number) in self._making:
            return 409, _JSON, _json({"error": "the robot is being asked to keep the map as a floor plan"})
        if not self._store.delete_map(robot, number):
            return 503, _JSON, _json({"error": "the map could not be deleted from the database"})
        log.info("[%s] map %d deleted", robot, number)
        return 200, _JSON, _json({})

    async def _request_logs(self, query: str) -> tuple[int, str, bytes]:
        """Have a robot upload its log files of the days the query names, and answer as for a command.

        The files come after the answer: the robot lists them to the server,
        which gives it a URL of this listener for each (section 7.4 of the spec).
        """
        asked = parse_qs(query)
        try:
            ability, params = log_upload(*(asked.get(key, [""])[0] for key in ("from", "to", "type")))
        except ValueError as exc:
            return 400, _JSON, _json({"error": str(exc)})
        robot = _named(asked)
        if (why := self._unreachable()) is not None:
            return 409, _JSON, _json({"error": why})
        address = self._config.public_address
        host = f"[{address}]" if ":" in address else address
        # Plain HTTP, as this listener speaks nothing else. The spec leaves open whether every robot takes such a URL.
        undo = self._uploads.expect(robot, f"http://{host}:{self.port}{_UPLOADS}")
        accepted = False

        def note() -> bool:
            nonlocal accepted
            accepted = True
            return True

        answer = await self._call(robot, ability, params, note)
        # A robot that refused, or was never asked, lists nothing. One that did not answer may yet.
        if not accepted and answer[0] in (200, 409):
            undo()
        return answer

    def _unreachable(self) -> str | None:
        """Why a robot could not send a file to this listener, as far as the settings tell, or ``None``."""
        address, host = self._config.public_address, self._config.web_host
        if not address:
            return "the server does not know the address robots reach it at: set public_address in deorbit.yml"
        if _loopback(host) and not _loopback(address):
            return f"robots cannot send files to the web page's address, {host}: set web_host to 0.0.0.0 in deorbit.yml"
        return None

    async def _receive(
        self, token: str, said: dict[str, list[str]], reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> bytes:
        """Take a log file that a robot sends, and answer 200, which is all it takes for success, once it is kept."""
        lengths = said.get("content-length", [])
        if not lengths or "transfer-encoding" in said:
            return _Early(_refusal(411))
        if len(lengths) > 1 or not re.fullmatch(r"[0-9]{1,18}", lengths[0]):
            return _Early(_refusal(400))

        def begin() -> None:
            if [value.lower() for value in said.get("expect", [])] == ["100-continue"]:
                writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")

        status = await self._uploads.receive(token, int(lengths[0]), reader, begin)
        return _response(200, _TEXT, b"") if status == 200 else _Early(_refusal(status))

    def _open_log(self, query: str) -> tuple[str, BinaryIO] | None:
        """The log file the query names, by the path the robot has it under, or ``None`` when it is not here."""
        asked = parse_qs(query)
        return self._uploads.open(_named(asked), asked.get("log_id", [""])[0])

    async def _journal(self, query: str) -> tuple[int, str, bytes]:
        """The last entries of the log file the query names, a systemd journal, or the last ``before`` some entry, of those it asks for."""
        asked = parse_qs(query)
        before = _number(asked, "before", _MAX_ID) if "before" in asked else None
        level = asked.get("priority", [None])[0]
        if ("before" in asked and before is None) or (level is not None and not re.fullmatch("[0-7]", level)):
            return 400, _JSON, _json({"error": "before must be the number of an entry, and priority 0 to 7"})
        found = self._open_log(query)
        if found is None:
            return 404, _JSON, _json({"error": "no such log file on the server"})

        def entries() -> dict[str, object]:
            with found[1] as file:
                return read(file, before=before, priority=None if level is None else int(level), search=asked.get("search", [""])[0])

        try:
            # Not inline: the robots would wait for a large file.
            return 200, _JSON, _json(await asyncio.to_thread(entries))
        except JournalError as exc:
            return 400, _JSON, _json({"error": str(exc)})
        except OSError as exc:
            log.error("web UI: a log file cannot be read: %s", describe(exc))
            return 503, _JSON, _json({"error": "the log file could not be read"})

    async def _delete_logs(self, query: str) -> tuple[int, str, bytes]:
        """Delete the robot's log file that the query names, or all of them where it says so. The robot keeps its own."""
        asked = parse_qs(query)
        robot, log_id = _named(asked), asked.get("log_id", [None])[0]
        if log_id is None and asked.get("all") != ["1"]:
            return 400, _JSON, _json({"error": "log_id must name a log file, or all be 1"})
        if log_id is not None and self._store.log(robot, log_id) is None:
            return 404, _JSON, _json({"error": "no such log file in the database"})
        if not self._uploads.delete(robot, log_id):
            return 503, _JSON, _json({"error": "not every log file could be deleted"})
        log.info("[%s] %s deleted", robot, "all log files" if log_id is None else f"log file {log_id}")
        return 200, _JSON, _json({})

    async def _delete(self, query: str) -> tuple[int, str, bytes]:
        """Delete the robot the query names: all that the database holds of it, its key, and the session it has."""
        robot = _named(parse_qs(query))
        # As for a name, only a robot the UI shows: a key is not taken from one that nobody can see there.
        if self._store.robot(robot) is None:
            return 404, _JSON, _json({"error": "no such robot in the database"})
        try:
            deleted = await self._delete_robot(robot)
        except OSError as exc:  # its key file is still there, and so is everything else of it
            log.error("[%s] not deleted: its key could not be removed: %s", robot, describe(exc))
            return 503, _JSON, _json({"error": f"the robot's key could not be deleted: {exc.strerror or exc}"})
        if not deleted:
            return 503, _JSON, _json({"error": "the robot could not be deleted from the server"})
        log.info("[%s] deleted", robot)
        return 200, _JSON, _json({})

    async def _call(
        self,
        robot: RobotId,
        ability: str,
        params: dict,
        noted: Callable[[], bool] | None = None,
        then: Callable[[object], Awaitable[dict[str, object]]] | None = None,
        done: tuple[int, ...] = (200,),
        quiet: bool = False,
    ) -> tuple[int, str, bytes]:
        """Invoke an ability on a robot's live session, and answer with what the robot said or why it said nothing.

        ``noted`` writes to the database what the robot has done once it answers with a code of ``done``, and says
        whether that was written. ``then`` is what else that takes of the robot, whether or not it was, and gives fields
        to add to the answer; it is given the robot's code, 200 or the 500 that may follow a change made in part.
        ``quiet`` is as ``Session.call`` has it.
        """
        session = self._sessions.get(robot)
        if session is None:
            return 409, _JSON, _json({"error": "the robot is not connected"})
        sent, started = now(), time.monotonic()
        try:
            answer = await session.call(ability, params, timeout=_COMMAND_TIMEOUT, origin="the web UI", quiet=quiet)
        except TimeoutError:
            return 504, _JSON, _json({"error": f"the robot did not answer within {_COMMAND_TIMEOUT:g} s"})
        except OSError as exc:  # the session ended first
            return 502, _JSON, _json({"error": f"no answer from the robot: {describe(exc)}"})
        took = round((time.monotonic() - started) * 1000)  # before anything else is asked of it
        code = answer.get("code")
        saved = noted is None or code not in done or noted()
        more = await then(code) if then is not None and code in (200, 500) else {}
        if not saved:
            return 503, _JSON, _json({"error": "the robot accepted it, but that could not be saved to the database"})
        try:
            # The robot's code is given as it is, whatever it is: what the status says is that the robot answered.
            # When the command was sent is for the page, which waits for a state that arrived after it.
            told = {"ability": ability, "sent": sent, "took": took, "code": answer.get("code"), "body": answer.get("body"), **more}
            return 200, _JSON, _json(told)
        except ValueError:  # Python reads NaN and Infinity out of a frame, and JSON has neither
            return 502, _JSON, _json({"error": "the robot's answer holds a number that JSON cannot carry"})

    def _ca(self) -> str | None:
        """The CA certificate robots must trust, as PEM text, or ``None`` when there is none to give.

        It is ``ca.crt`` beside the server certificate, as ``certs.generate``
        writes it. Read afresh each time, so a certificate regenerated while the
        server runs is picked up, and only the certificate: never ``ca.key``.
        """
        try:
            return self._config.cert.with_name("ca.crt").read_text()
        except OSError:
            return None

    def _home_assistant(self) -> dict[str, object] | None:
        """Whether the server is connected to Home Assistant's MQTT broker, which the page shows at the top, or ``None`` where it is set to have no broker."""
        return None if self._mqtt is None else self._mqtt.status()

    def _robot(self, row: dict[str, object]) -> dict[str, object]:
        """A robot from the store as the API gives it: with the model its robot serial tells, and its live session, or ``None`` when it has none."""
        session = self._sessions.get(RobotId(row["vendor"], row["serial"]))
        sold_as, code = model(row["robot_serial"])
        return {
            **{name: _finite(value) for name, value in row.items()},
            "model": sold_as,
            "model_code": code,
            "session": session and {"address": session.ip, "firmware": session.firmware, "since": session.since},
        }
