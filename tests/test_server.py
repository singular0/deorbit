"""End-to-end tests: a scripted robot talks to a real server over TLS."""

import asyncio
import base64
import contextlib
import json
import logging
import shutil
import socket
import sqlite3
import ssl
import struct
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from deorbit import certs
from deorbit import server as server_module
from deorbit.auth import RobotId, model
from deorbit.config import TRACE, Config
from deorbit.server import Server
from deorbit.session import Session
from deorbit.store import Store, now

HEARTBEAT = b"\x06"
CLOSE = b"\x00"


def frame(payload: bytes) -> bytes:
    return struct.pack(">I", len(payload)) + payload


def signed_login(key: rsa.RSAPrivateKey, vendor: str = "N", serial: str = "BOARD1", when: datetime | None = None) -> dict:
    stamp = (when or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    message = f"{vendor.lower()}\n{serial.lower()}\n{stamp}".encode()
    signature = key.sign(message, padding.PKCS1v15(), hashes.SHA256())
    return {
        "vendor": vendor,
        "datetime": stamp,
        "serial": serial,
        "signature": base64.b64encode(signature).decode(),
        "firmware": "4.5.3-189",
    }


class Robot:
    """The robot's end of the connection, scripted by the tests."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader = reader
        self.writer = writer

    async def send_bytes(self, payload: bytes) -> None:
        self.writer.write(frame(payload))
        await self.writer.drain()

    async def send(self, message: dict) -> None:
        await self.send_bytes(json.dumps(message).encode())

    async def recv_bytes(self) -> bytes:
        async with asyncio.timeout(5):
            (size,) = struct.unpack(">I", await self.reader.readexactly(4))
            return await self.reader.readexactly(size)

    async def recv(self) -> dict:
        """The next JSON message, skipping heartbeats."""
        while (payload := await self.recv_bytes()) == HEARTBEAT:
            pass
        return json.loads(payload)

    async def request(self, service: str, body: object, request_id: str = "r1") -> dict:
        await self.send({"type": "request", "id": request_id, "to": {"service": service}, "body": body})
        return await self.recv()

    async def wait_closed(self) -> None:
        """Return once the server has closed the connection; time out if it never does."""
        async with asyncio.timeout(5):
            with contextlib.suppress(OSError):
                await self.reader.read()


class ServerTestCase(unittest.IsolatedAsyncioTestCase):
    ROBOT = RobotId("n", "board1")
    # Whether the server asks a robot for its serial after a login, as it does outside the tests. Only the tests of
    # that have it do so: in any other, the call would be in the way of what the test has the robot be sent.
    IDENTIFY = False

    @classmethod
    def setUpClass(cls) -> None:
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.dir = Path(tmp.name)
        certs.generate(cls.dir / "certs" / "server.crt", cls.dir / "certs" / "server.key", ["localhost"])
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        registry = cls.dir / "keys" / "N"
        registry.mkdir(parents=True)
        (registry / "BOARD1.pem").write_bytes(
            cls.key.public_key().public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
            )
        )

    async def start(self, **overrides: object) -> Server:
        settings = {
            "keys": self.dir / "keys",
            "timezone": "Europe/London",
            # One database per test; the directory lasts as long as the class.
            "database": self.dir / "db" / f"{self.id()}.db",
            **overrides,
        }
        if not self.IDENTIFY:
            silent = mock.patch.object(Session, "_identify", mock.AsyncMock())
            silent.start()
            self.addCleanup(silent.stop)
        config = Config(
            cert=self.dir / "certs" / "server.crt",
            key=self.dir / "certs" / "server.key",
            host="127.0.0.1",
            port=0,
            **settings,
        )
        self.server = Server(config)
        self.server.start()
        serving = asyncio.create_task(self.server.serve_forever())

        async def stop() -> None:
            serving.cancel()
            await self.server.stop()

        self.addAsyncCleanup(stop)
        return self.server

    def registry(self) -> Path:
        """A copy of the class's directory of keys for this test alone, since deleting a robot takes its key out of one."""
        keys = self.dir / "registries" / self.id()
        shutil.copytree(self.dir / "keys", keys)
        return keys

    async def connect(self, context: ssl.SSLContext | None = None) -> Robot:
        if context is None:
            context = ssl.create_default_context(cafile=self.dir / "certs" / "ca.crt")
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", self.server.port, ssl=context, server_hostname="localhost"
        )
        self.addCleanup(writer.close)
        return Robot(reader, writer)

    async def login(self) -> tuple[Robot, Session]:
        robot = await self.connect()
        await robot.send(signed_login(self.key))
        self.assertEqual((await robot.recv())["code"], 200)
        return robot, self.server.sessions[self.ROBOT]

    async def gone(self) -> None:
        """Return once no robot has a session, by when each disconnect is in the log."""
        async with asyncio.timeout(5):
            while self.server.sessions:
                await asyncio.sleep(0.01)


class LoginTests(ServerTestCase):
    async def test_login_response(self) -> None:
        await self.start()
        robot = await self.connect()
        await robot.send(signed_login(self.key))
        self.assertEqual(
            await robot.recv(),
            {"code": 200, "body": {"ip_address": "127.0.0.1", "timezone": "Europe/London"}},
        )

    async def test_login_frame_split_across_writes(self) -> None:
        await self.start()
        robot = await self.connect()
        data = frame(json.dumps(signed_login(self.key)).encode())
        for chunk in (data[:2], data[2:5], data[5:40], data[40:]):
            robot.writer.write(chunk)
            await robot.writer.drain()
            await asyncio.sleep(0.01)
        self.assertEqual((await robot.recv())["code"], 200)

    async def test_tampered_login_is_rejected(self) -> None:
        await self.start()
        login = signed_login(self.key)
        later = datetime.now(timezone.utc) + timedelta(seconds=1)
        forged = bytearray(base64.b64decode(login["signature"]))
        forged[-1] ^= 1
        tampered = {
            "vendor": "3",
            "serial": "BOARD2",
            "datetime": later.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "signature": base64.b64encode(forged).decode(),
        }
        for field, value in tampered.items():
            with self.subTest(field=field):
                robot = await self.connect()
                await robot.send({**login, field: value})
                self.assertEqual(await robot.recv(), {"code": 401})
                await robot.wait_closed()
        self.assertEqual(self.server.sessions, {})

    async def test_replayed_login_is_rejected(self) -> None:
        await self.start()
        login = signed_login(self.key)
        first = await self.connect()
        await first.send(login)
        self.assertEqual((await first.recv())["code"], 200)
        second = await self.connect()
        await second.send(login)
        self.assertEqual(await second.recv(), {"code": 401})

    async def test_stale_login_is_rejected(self) -> None:
        await self.start()
        robot = await self.connect()
        await robot.send(signed_login(self.key, when=datetime.now(timezone.utc) - timedelta(hours=1)))
        self.assertEqual(await robot.recv(), {"code": 401})

    async def test_malformed_login_is_rejected(self) -> None:
        await self.start()
        robot = await self.connect()
        await robot.send({"vendor": "N"})
        self.assertEqual(await robot.recv(), {"code": 400})
        await robot.wait_closed()

    async def test_without_keys_any_robot_may_log_in(self) -> None:
        await self.start(keys=None)
        robot = await self.connect()
        await robot.send({"vendor": "N", "serial": "UNKNOWN", "datetime": "whenever", "signature": "none"})
        self.assertEqual((await robot.recv())["code"], 200)
        self.assertIn(RobotId("n", "unknown"), self.server.sessions)

    async def test_newer_login_replaces_the_older_session(self) -> None:
        await self.start()
        first, older = await self.login()
        second, newer = await self.login()
        await first.wait_closed()
        self.assertIsNot(newer, older)
        self.assertEqual((await second.request("firmware.check", {}))["id"], "r1")
        self.assertIs(self.server.sessions[self.ROBOT], newer)

    async def test_rejected_certificate_is_logged(self) -> None:
        await self.start()
        with self.assertLogs("deorbit", "WARNING") as logs:
            with self.assertRaises(ssl.SSLError):
                await self.connect(ssl.create_default_context())
            async with asyncio.timeout(5):
                while not logs.output:
                    await asyncio.sleep(0.01)
        self.assertIn("TLS handshake failed", logs.output[0])


class ModelTests(unittest.TestCase):
    def test_model_of_a_robot_serial(self) -> None:
        for serial, expected in {
            "XXXXN2AB12XXXXXXX": ("D10", "N212"),  # the spec's own example
            "XXXXN1AB34XXXXXXX": ("D9", "N134"),
            "XXXXN3AB56XXXXXXX": ("D8", "N356"),
            "XXXXN4AB78XXXXXXX": ("D20", "N478"),
            "xxxxn2ab12xxxxxxx": ("D10", "N212"),
            "XXXXN9AB12XXXXXXX": (None, "N912"),  # an appliance the spec does not list
            "XXXXV2AB12XXXXXXX": (None, None),  # not Neato's
            "XXXXN2AB12XXXXXX": (None, None),
            "XXXXN2AB12XXXXXXXX": (None, None),
            "XXXXN2AB12XXXXXX\n": (None, None),
            "": (None, None),
            None: (None, None),
        }.items():
            with self.subTest(serial):
                self.assertEqual(model(serial), expected)


class IdentityTests(ServerTestCase):
    """What a robot says of itself when the server asks, which it does after each login."""

    IDENTIFY = True
    SERIAL = "XXXXN2AB12XXXXXXX"

    def identity(self) -> tuple | None:
        with contextlib.closing(sqlite3.connect(self.server.config.database)) as db:
            return db.execute("SELECT vendor, serial, robot_serial, firmware FROM identities").fetchone()

    async def asked(self) -> tuple[Robot, dict]:
        """A robot that has logged in, and what it was asked."""
        robot, _ = await self.login()
        request = await robot.recv()
        self.assertEqual((request["type"], request["body"]), ("request", {"ability": "info.robot"}))
        return robot, request

    async def answer(self, code: int, body: object) -> None:
        robot, request = await self.asked()
        await robot.send({"type": "response", "id": request["id"], "code": code, "body": body})
        # The session goes on whatever the answer was.
        self.assertEqual((await robot.request("firmware.check", {}))["id"], "r1")
        await robot.send_bytes(CLOSE)
        await robot.wait_closed()
        await self.gone()

    async def test_answer_is_kept_and_replaced_at_the_next_login(self) -> None:
        await self.start()
        await self.answer(200, {"serial_number": self.SERIAL, "firmware": "1.7.0-2933"})
        self.assertEqual(self.identity(), ("n", "board1", self.SERIAL, "1.7.0-2933"))
        await self.answer(200, {"serial_number": self.SERIAL})
        self.assertEqual(self.identity(), ("n", "board1", self.SERIAL, None))

    async def test_answer_that_says_nothing_leaves_what_is_known(self) -> None:
        await self.start()
        await self.answer(200, {"serial_number": self.SERIAL, "firmware": "1.7.0-2933"})
        for code, body in ((200, {}), (200, None), (200, []), (200, {"serial_number": 7}), (200, {"serial_number": ""}),
                           (422, {"errors": {"ability": ["invalid"]}}), (503, {"serial_number": "other"})):
            with self.subTest(code=code, body=body), self.assertLogs("deorbit", "WARNING") as logs:
                await self.answer(code, body)
            self.assertEqual(len(logs.output), 1)
            self.assertIn("info.robot", logs.output[0])
            self.assertEqual(self.identity(), ("n", "board1", self.SERIAL, "1.7.0-2933"))

    async def test_robot_that_leaves_without_an_answer(self) -> None:
        await self.start()
        with self.assertLogs("deorbit", "INFO") as logs:
            robot, _ = await self.asked()
            await robot.send_bytes(CLOSE)
            await robot.wait_closed()
            await self.gone()
        # The disconnect says it all: there is no line about the call.
        self.assertEqual(logs.output[-1], "INFO:deorbit.session:[n/board1] disconnected: closed by robot")
        self.assertFalse([line for line in logs.output if "info.robot" in line])
        self.assertIsNone(self.identity())

    async def test_robot_deleted_while_it_is_asked(self) -> None:
        await self.start(keys=self.registry())
        await self.asked()
        self.assertTrue(await self.server.delete(self.ROBOT))
        await asyncio.sleep(0.05)
        with contextlib.closing(sqlite3.connect(self.server.config.database)) as db:
            for table in ("identities", "events"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone(), (0,))


class RobotServiceTests(ServerTestCase):
    async def test_services_that_get_a_reply(self) -> None:
        await self.start()
        robot, _ = await self.login()
        link = await robot.request("robots.link", {"user_id": "u1", "timezone": "Europe/London"}, "a")
        self.assertEqual((link["type"], link["id"], link["code"]), ("response", "a", 201))
        firmware = await robot.request("firmware.check", {"version": "4.5.3", "only_mandatory": False}, "b")
        self.assertEqual(firmware["id"], "b")
        self.assertNotEqual(firmware["code"], 200)
        created = await robot.request("maps.create", {"map": {"rank_binary": "AAAA", "real_binary": "AAAA"}}, "c")
        self.assertEqual((created["id"], created["code"], created["body"]), ("c", 201, {"floorplan": False}))

    async def test_fire_and_forget_services_get_no_reply(self) -> None:
        await self.start()
        robot, _ = await self.login()
        await robot.send({"type": "event", "id": "e1", "to": {"service": "peer.state"},
                          "body": {"ability": "state.show", "state": "idle"}})
        await robot.send({"type": "event", "id": "e2", "to": {"service": "robots.error_codes"},
                          "body": {"code": "dustbin_missing", "severity": "warning", "created": "2026-10-06_12-34-56"}})
        await robot.send({"type": "request", "id": "n1", "to": {"service": "robots.notify"},
                          "body": {"message_code": "fuel_less_than_10", "payload": None}})
        # Messages are handled in order, so the first thing to come back is
        # the answer to this last request.
        self.assertEqual((await robot.request("firmware.check", {}, "last"))["id"], "last")

    async def test_log_upload_reuses_the_job_id(self) -> None:
        await self.start()
        robot, _ = await self.login()
        files = {"files": [{"path": "/user/black_box/power.csv", "last_mtime": 0, "size": 10, "type": "robot"}]}
        listed = await robot.request("logs.list_files", files, "job")
        self.assertEqual(listed["code"], 200)
        self.assertIsInstance(listed["body"]["urls"], list)
        for state in ("completed", "failed"):
            status = await robot.request("logs.update_status", {"log_id": "x", "state": state, "errors": []}, "job")
            self.assertEqual((status["id"], status["code"]), ("job", 200))

    async def test_unknown_service(self) -> None:
        await self.start()
        robot, _ = await self.login()
        self.assertEqual((await robot.request("no.such_service", {}))["code"], 404)

    async def test_several_frames_in_one_write(self) -> None:
        await self.start()
        robot, _ = await self.login()
        requests = [
            {"type": "request", "id": request_id, "to": {"service": "firmware.check"}, "body": {}}
            for request_id in ("x", "y")
        ]
        robot.writer.write(b"".join(frame(json.dumps(request).encode()) for request in requests))
        self.assertEqual([(await robot.recv())["id"], (await robot.recv())["id"]], ["x", "y"])


class StorageTests(ServerTestCase):
    def stored(self) -> dict | None:
        """The robot's row in the database file, read the way another process would."""
        with contextlib.closing(sqlite3.connect(self.server.config.database)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute("SELECT * FROM robots WHERE vendor = 'n' AND serial = 'board1'").fetchone()
        return dict(row) if row else None

    def maps(self) -> list[tuple[str, str, object]]:
        """Every map in the database file, oldest first: whose it is, and the body as stored."""
        with contextlib.closing(sqlite3.connect(self.server.config.database)) as db:
            rows = db.execute("SELECT vendor, serial, map_json FROM maps ORDER BY id").fetchall()
        return [(vendor, serial, json.loads(body)) for vendor, serial, body in rows]

    async def send_state(self, robot: Robot, body: object) -> None:
        await robot.send({"type": "event", "id": "e1", "to": {"service": "peer.state"}, "body": body})

    async def handled(self, robot: Robot) -> None:
        """Return once the server has dealt with everything sent so far, which it does in order."""
        self.assertEqual((await robot.request("firmware.check", {}, "last"))["id"], "last")

    async def test_latest_state_is_stored_as_sent(self) -> None:
        await self.start()
        robot, _ = await self.login()
        self.assertIsNone(self.stored())
        # Firmware may add fields, and those are kept too.
        state = {"ability": "state.show", "state": "busy", "action": "cleaning", "errors": None,
                 "details": {"charge": 80, "is_docked": False}, "added_by_newer_firmware": ["caf\u00e9"]}
        await self.send_state(robot, {"ability": "state.show", "state": "idle"})
        await self.send_state(robot, state)
        await self.handled(robot)
        row = self.stored()
        self.assertEqual(json.loads(row["state_json"]), state)
        self.assertIsNotNone(row["state_at"])
        self.assertIsNone(row["heartbeat_at"])

    async def test_heartbeat_time_is_stored(self) -> None:
        await self.start()
        robot, _ = await self.login()
        await self.send_state(robot, {"state": "idle"})
        await self.handled(robot)
        before = self.stored()
        await robot.send_bytes(HEARTBEAT)
        await self.handled(robot)
        after = self.stored()
        self.assertIsNotNone(after.pop("heartbeat_at"))
        self.assertIsNone(before.pop("heartbeat_at"))
        self.assertEqual(after, before)

    async def test_state_that_is_not_an_object_is_not_stored(self) -> None:
        await self.start()
        robot, _ = await self.login()
        await self.send_state(robot, {"state": "idle"})
        with self.assertLogs("deorbit", "WARNING") as logs:
            for body in (None, "idle", ["idle"]):
                await self.send_state(robot, body)
            await self.handled(robot)
        self.assertEqual(len(logs.output), 3)
        self.assertEqual(self.stored()["state_json"], '{"state":"idle"}')

    async def test_failing_database_does_not_drop_the_robot(self) -> None:
        await self.start()
        robot, _ = await self.login()
        with contextlib.closing(sqlite3.connect(self.server.config.database)) as db:
            db.execute("DROP TABLE robots")
        with self.assertLogs("deorbit", "ERROR") as logs:
            await self.send_state(robot, {"state": "idle"})
            await robot.send_bytes(HEARTBEAT)
            await self.handled(robot)
        self.assertEqual(len(logs.output), 2)
        self.assertIn("[n/board1] not saved to the database: no such table", logs.output[0])

    async def test_state_that_cannot_be_stored_does_not_drop_the_robot(self) -> None:
        await self.start()
        robot, _ = await self.login()
        await self.send_state(robot, {"state": "idle"})
        with self.assertLogs("deorbit", "ERROR") as logs:
            await self.send_state(robot, {"state": "\ud800"})  # not text that UTF-8 can carry
            await self.send_state(robot, {"details": {"charge": float("inf")}})  # not a number JSON has
            await self.handled(robot)
        self.assertEqual(len(logs.output), 2)
        self.assertEqual(self.stored()["state_json"], '{"state":"idle"}')

    async def test_each_map_is_stored_as_sent(self) -> None:
        await self.start()
        robot, _ = await self.login()
        # Firmware may add fields, and those are kept too.
        paused = {"rank_uuid": "r1", "cleaning_complete": False, "added_by_newer_firmware": ["caf\u00e9"],
                  "map": {"origin": {"x": -120, "y": 85}, "rank_binary": "cmFuaw==", "real_binary": "cmVhbA=="}}
        done = {**paused, "rank_uuid": "r2", "cleaning_complete": True}
        for body in (paused, done):
            created = await robot.request("maps.create", body)
            self.assertEqual((created["code"], created["body"]), (201, {"floorplan": False}))
        # With the binaries, which the event log leaves out.
        self.assertEqual(self.maps(), [("n", "board1", paused), ("n", "board1", done)])

    async def test_multi_megabyte_map(self) -> None:
        await self.start()
        robot, _ = await self.login()
        binary = "A" * (2 * 1024 * 1024)
        body = {"map": {"rank_binary": binary, "real_binary": binary}}
        self.assertEqual((await robot.request("maps.create", body))["code"], 201)
        self.assertEqual(self.maps(), [("n", "board1", body)])

    async def test_map_that_is_not_an_object_is_refused(self) -> None:
        await self.start()
        robot, _ = await self.login()
        with self.assertLogs("deorbit", "WARNING") as logs:
            for body in (None, "map", ["map"]):
                refused = await robot.request("maps.create", body)
                self.assertEqual((refused["id"], refused["code"]), ("r1", 400))
        self.assertEqual(len(logs.output), 3)
        self.assertEqual(self.maps(), [])

    async def test_map_that_is_not_stored_is_not_acknowledged(self) -> None:
        await self.start()
        robot, _ = await self.login()
        with self.assertLogs("deorbit", "ERROR") as logs:
            # Not a number JSON has, so neither the event log nor the maps take it.
            unreadable = await robot.request("maps.create", {"battery_consumed": float("inf")})
            self.assertEqual(self.maps(), [])
            with contextlib.closing(sqlite3.connect(self.server.config.database)) as db:
                db.execute("DROP TABLE maps")
            unwritten = await robot.request("maps.create", {"rank_uuid": "r1"})
            # Anything but 201 tells the robot that its upload failed, and it stays connected.
            self.assertEqual((unreadable["code"], unwritten["code"]), (500, 500))
            await self.handled(robot)
        self.assertEqual(len(logs.output), 4)
        # Whether it was stored already could not be read either, so it was to be stored.
        self.assertIn("[n/board1] cannot read the database: no such table: maps", logs.output[2])
        self.assertIn("[n/board1] not saved to the database: no such table: maps", logs.output[3])

    async def test_map_sent_again_is_stored_once(self) -> None:
        await self.start(keys=None)
        robot, _ = await self.login()
        other = await self.connect()
        await other.send(signed_login(self.key, serial="BOARD2"))
        self.assertEqual((await other.recv())["code"], 200)
        first = {"rank_uuid": "r1", "cleaning_complete": True, "map": {"rank_binary": "cmFuaw==", "real_binary": "cmVhbA=="}}
        # The robot sends an upload again under its rank_uuid when its connection dropped before the answer, and it
        # is answered as it was the first time, whatever it holds. Another robot's of that rank_uuid is its own.
        for sender, body in ((robot, first), (robot, {**first, "cleaning_complete": False}), (other, first)):
            created = await sender.request("maps.create", body)
            self.assertEqual((created["code"], created["body"]), (201, {"floorplan": False}))
        # One without a rank_uuid, or with one that is no text, cannot be told from another, and is stored each time.
        for body in ({"map": {}}, {"map": {}}, {"rank_uuid": 1}, {"rank_uuid": 1}):
            self.assertEqual((await robot.request("maps.create", body))["code"], 201)
        self.assertEqual(self.maps(), [("n", "board1", first), ("n", "board2", first), ("n", "board1", {"map": {}}),
                                       ("n", "board1", {"map": {}}), ("n", "board1", {"rank_uuid": 1}),
                                       ("n", "board1", {"rank_uuid": 1})])


class EventLogTests(ServerTestCase):
    def logged(self) -> list[tuple[str, str | None, object]]:
        """Every event in the database file, oldest first: its kind, its service and its body."""
        with contextlib.closing(sqlite3.connect(self.server.config.database)) as db:
            rows = db.execute("SELECT vendor, serial, kind, service, body_json FROM events ORDER BY id").fetchall()
        self.assertEqual({row[:2] for row in rows} - {("n", "board1")}, set())
        return [(kind, service, body if body is None else json.loads(body)) for _, _, kind, service, body in rows]

    async def test_login_and_disconnect(self) -> None:
        await self.start()
        robot, _ = await self.login()
        login = ("login", None, {"address": "127.0.0.1", "firmware": "4.5.3-189", "verified": True})
        self.assertEqual(self.logged(), [login])
        await robot.send_bytes(CLOSE)
        await robot.wait_closed()
        await self.gone()
        self.assertEqual(self.logged(), [login, ("disconnect", None, {"reason": "closed by robot"})])

    async def test_each_way_a_session_ends(self) -> None:
        await self.start(idle_timeout=0.2)
        first, _ = await self.login()
        second, _ = await self.login()
        await first.wait_closed()
        second.writer.transport.abort()
        await self.gone()
        third, _ = await self.login()
        await third.wait_closed()
        await self.gone()
        self.assertEqual(
            [(kind, body.get("reason")) for kind, _, body in self.logged()],
            [
                ("login", None),
                ("login", None),
                # The older session ends after the login that replaced it.
                ("disconnect", "replaced by a newer login"),
                ("disconnect", "connection closed by robot"),
                ("login", None),
                ("disconnect", "no frame received for 0.2s"),
            ],
        )

    async def test_server_that_stops_ends_the_session_in_the_log(self) -> None:
        def check() -> None:
            self.assertEqual(self.logged()[-1], ("disconnect", None, {"reason": "server shutting down"}))

        self.addCleanup(check)  # cleanups run last one first, so this follows the one that stops the server
        await self.start()
        await self.login()

    async def test_login_that_is_not_verified(self) -> None:
        await self.start(keys=None)
        robot = await self.connect()
        await robot.send({"vendor": "N", "serial": "BOARD1", "datetime": "now", "signature": "x", "firmware": 7})
        self.assertEqual((await robot.recv())["code"], 200)
        self.assertEqual(self.logged(), [("login", None, {"address": "127.0.0.1", "firmware": None, "verified": False})])

    async def test_rejected_login_is_not_logged(self) -> None:
        await self.start()
        for login in ({**signed_login(self.key), "signature": "AAAA"}, {"vendor": "N"}):
            with self.subTest(login=login):
                robot = await self.connect()
                await robot.send(login)
                self.assertNotEqual((await robot.recv())["code"], 200)
                await robot.wait_closed()
        self.assertEqual(self.logged(), [])

    async def test_messages_but_not_states_or_heartbeats(self) -> None:
        await self.start()
        robot, _ = await self.login()
        error = {"code": "dustbin_missing", "severity": "warning", "created": "2026-10-06_12-34-56"}
        notice = {"message_code": "fuel_less_than_10", "payload": None}
        binary = "A" * 1000
        # Signatures and map binaries stay out of the log even when the console is given them.
        with self.assertLogs("deorbit", TRACE) as logs:
            await robot.send({"type": "event", "id": "e1", "to": {"service": "peer.state"},
                              "body": {"ability": "state.show", "state": "idle"}})
            await robot.send_bytes(HEARTBEAT)
            await robot.send({"type": "event", "id": "e2", "to": {"service": "robots.error_codes"}, "body": error})
            await robot.send({"type": "request", "id": "n1", "to": {"service": "robots.notify"}, "body": notice})
            await robot.request("robots.link", {"user_id": "u1", "timezone": "Europe/London"})
            await robot.request("maps.create", {"rank_uuid": "r1", "signature": "c2lnbmVk",
                                                "map": {"origin": [0, 0], "rank_binary": binary, "real_binary": binary}})
            await robot.send({"type": "request", "id": "x1", "to": {"service": "firmware.check"}})
            self.assertEqual((await robot.recv())["id"], "x1")
        self.assertIn(f'"rank_binary":"{binary}"', "\n".join(logs.output))
        self.assertEqual(
            self.logged()[1:],
            [
                ("event", "robots.error_codes", error),
                ("request", "robots.notify", notice),
                ("request", "robots.link", {"user_id": "u1", "timezone": "Europe/London"}),
                ("request", "maps.create", {"rank_uuid": "r1", "signature": "<8 chars>", "map": {
                    "origin": [0, 0], "rank_binary": "<1000 chars>", "real_binary": "<1000 chars>"}}),
                ("request", "firmware.check", None),
            ],
        )

    async def test_message_for_a_service_the_server_does_not_have(self) -> None:
        await self.start()
        robot, _ = await self.login()
        with self.assertLogs("deorbit", "WARNING"):
            # A robot may name a service after an event of the server's own; the kind still tells them apart.
            self.assertEqual((await robot.request("login", {"address": "10.9.9.9"}))["code"], 404)
            self.assertEqual((await robot.request({"not": "a name"}, "text"))["code"], 404)
            await robot.send({"type": "event", "id": "e1", "body": [1, 2]})
            self.assertEqual((await robot.request("no.such_service", {}))["code"], 404)
        self.assertEqual(
            self.logged()[1:],
            [
                ("request", "login", {"address": "10.9.9.9"}),
                ("request", None, "text"),
                ("event", None, [1, 2]),
                ("request", "no.such_service", {}),
            ],
        )

    async def test_call_and_the_response_to_it(self) -> None:
        await self.start()
        robot, session = await self.login()
        asked = asyncio.create_task(session.call("debug.echo_body", {"signature": "c2lnbmVk"}))
        request = await robot.recv()
        # The call is logged as it is made, before there is an answer to it.
        call = ("call", None, {"ability": "debug.echo_body", "signature": "<8 chars>"})
        self.assertEqual(self.logged()[1:], [call])
        await robot.send({"type": "response", "id": request["id"], "code": 200, "body": request["body"]})
        await asked
        # A response names only the ID of its call, so the ability is noted with what it said.
        response = ("response", None, {"ability": "debug.echo_body", "code": 200, "body": call[2]})
        self.assertEqual(self.logged()[1:], [call, response])

    async def test_call_that_gets_no_response(self) -> None:
        await self.start()
        robot, session = await self.login()
        with self.assertRaises(TimeoutError):
            await session.call("cleaning.pause", timeout=0.05)
        request = await robot.recv()
        with self.assertLogs("deorbit", "WARNING"):
            # An answer that comes too late is one to no call, as is an answer to nothing at all.
            await robot.send({"type": "response", "id": request["id"], "code": 200})
            await robot.send({"type": "response", "id": "nobody-asked", "code": 200})
            self.assertEqual((await robot.request("firmware.check", {}))["id"], "r1")
        self.assertEqual(self.logged()[1:], [("call", None, {"ability": "cleaning.pause"}),
                                             ("request", "firmware.check", {})])

    async def test_failing_event_log_does_not_drop_the_robot(self) -> None:
        await self.start()
        robot, _ = await self.login()
        with contextlib.closing(sqlite3.connect(self.server.config.database)) as db:
            db.execute("DROP TABLE events")
        with self.assertLogs("deorbit", "ERROR") as logs:
            self.assertEqual((await robot.request("firmware.check", {}))["id"], "r1")
            await robot.send_bytes(CLOSE)
            await robot.wait_closed()
            await self.gone()
        self.assertEqual(len(logs.output), 2)
        self.assertIn("[n/board1] not saved to the database: no such table: events", logs.output[0])


class PruneTests(ServerTestCase):
    """The events that are too old are deleted, at startup and from time to time."""

    def aged(self, store: Store, days: float) -> None:
        with mock.patch("deorbit.store.now", return_value=now(timedelta(days=days))):
            store.add_event(self.ROBOT, "old")

    def database(self) -> Path:
        """A file that holds an event of two years ago and one of now."""
        path = self.dir / "db" / f"{self.id()}.db"
        store = Store(path)
        self.aged(store, 730)
        store.add_event(self.ROBOT, "new")
        store.close()
        return path

    def kinds(self) -> list[str]:
        return [event["kind"] for event in self.server.store.events(self.ROBOT, 10)]

    async def until_pruned(self) -> None:
        async with asyncio.timeout(5):
            while "old" in self.kinds():
                await asyncio.sleep(0.01)

    async def test_at_startup_and_again(self) -> None:
        path = self.database()
        with mock.patch.object(server_module, "_PRUNE_INTERVAL", 0.05), self.assertLogs("deorbit.server", "INFO") as logs:
            await self.start(database=path)
            await self.until_pruned()
            self.aged(self.server.store, 366)
            await self.until_pruned()
        self.assertEqual(self.kinds(), ["new"])
        # Said only when there were any.
        said = [line for line in logs.output if "deleted" in line]
        self.assertEqual(said, ["INFO:deorbit.server:deleted 1 event(s) more than 365 day(s) old"] * 2)

    async def test_all_are_kept(self) -> None:
        await self.start(database=self.database(), keep_events_days=0)
        await self.login()  # by when a task begun at startup has run
        self.assertEqual(self.kinds(), ["login", "new", "old"])


class ConsoleTests(ServerTestCase):
    """What the console says of robots, as much of it as the log level asks for."""

    async def test_what_each_level_shows(self) -> None:
        await self.start()
        binary = "A" * 1000
        said, ports = {}, {}
        for level in (logging.INFO, logging.DEBUG, TRACE):
            with self.assertLogs("deorbit", level) as logs:
                robot, _ = await self.login()
                await robot.send({"type": "event", "id": "e1", "to": {"service": "peer.state"}, "body": {"state": "idle"}})
                await robot.send_bytes(HEARTBEAT)
                await robot.request("maps.create", {"rank_uuid": f"r{level}", "map": {"rank_binary": binary}}, "m1")
                await robot.send_bytes(CLOSE)
                await robot.wait_closed()
                await self.gone()
            ports[level] = robot.writer.get_extra_info("sockname")[1]
            said[level] = logs.output
            # A line to each entry, whatever it carries.
            self.assertFalse([line for line in logs.output if "\n" in line])
        # What is news, and nothing of any message itself.
        self.assertEqual(said[logging.INFO], [
            f"INFO:deorbit.session:[n/board1] logged in from 127.0.0.1:{ports[logging.INFO]}, firmware 4.5.3-189",
            f"INFO:deorbit.services:[n/board1] map 'r{logging.INFO}' uploaded: saved",
            "INFO:deorbit.session:[n/board1] disconnected: closed by robot",
        ])
        # Every message besides, with heartbeats, and signatures and binaries by their length.
        debug, port = said[logging.DEBUG], ports[logging.DEBUG]
        self.assertTrue(debug[0].startswith(f"DEBUG:deorbit.server:[127.0.0.1:{port}] connected, TLSv1."))
        self.assertRegex(debug[1], rf'^DEBUG:deorbit.session:\[127.0.0.1:{port}\] <- login {{.*"signature":"<\d+ chars>"')
        self.assertIn(f"INFO:deorbit.session:[n/board1] logged in from 127.0.0.1:{port}, firmware 4.5.3-189", debug)
        self.assertIn('DEBUG:deorbit.session:[n/board1] <- event peer.state id=e1 '
                      '{"type":"event","id":"e1","to":{"service":"peer.state"},"body":{"state":"idle"}}', debug)
        self.assertIn("DEBUG:deorbit.session:[n/board1] <- heartbeat", debug)
        self.assertIn('DEBUG:deorbit.session:[n/board1] <- request maps.create id=m1 {"type":"request","id":"m1",'
                      '"to":{"service":"maps.create"},"body":{"rank_uuid":"r10","map":{"rank_binary":"<1000 chars>"}}}', debug)
        self.assertIn('DEBUG:deorbit.session:[n/board1] -> response 201 id=m1 '
                      '{"type":"response","id":"m1","code":201,"body":{"floorplan":false}}', debug)
        # The same again, with signatures and binaries in full.
        self.assertEqual(len(said[TRACE]), len(debug))
        self.assertIn(f'"rank_binary":"{binary}"', "\n".join(said[TRACE]))
        self.assertNotIn(" chars>", "\n".join(said[TRACE]))

    async def test_disconnect_for_a_fault_is_a_warning(self) -> None:
        await self.start(idle_timeout=0.2, max_frame_size=1024)

        async def oversized(robot: Robot) -> None:
            robot.writer.write(struct.pack(">I", 1025))  # the length alone, which is past the limit

        cases = {
            "INFO:deorbit.session:[n/board1] disconnected: closed by robot": lambda robot: robot.send_bytes(CLOSE),
            "INFO:deorbit.session:[n/board1] disconnected: no frame received for 0.2s": lambda robot: asyncio.sleep(0),
            "WARNING:deorbit.session:[n/board1] disconnected: invalid JSON in a 9 byte frame: b'{not json'":
                lambda robot: robot.send_bytes(b"{not json"),
            "WARNING:deorbit.session:[n/board1] disconnected: frame is not a JSON object":
                lambda robot: robot.send_bytes(b"[1, 2]"),
            "WARNING:deorbit.session:[n/board1] disconnected: 1025 byte frame exceeds the 1024 byte limit": oversized,
        }
        for expected, end in cases.items():
            with self.subTest(expected), self.assertLogs("deorbit", "INFO") as logs:
                robot, _ = await self.login()
                await end(robot)
                await robot.wait_closed()
                await self.gone()
            self.assertEqual(logs.output[-1], expected)
        with self.assertLogs("deorbit", "INFO") as logs:
            robot = await self.connect()
            await robot.send({**signed_login(self.key), "signature": "AAAA"})
            await robot.wait_closed()
            async with asyncio.timeout(5):
                while not logs.output:
                    await asyncio.sleep(0.01)
        port = robot.writer.get_extra_info("sockname")[1]
        self.assertRegex(logs.output[0], rf"^WARNING:deorbit.session:\[127.0.0.1:{port}\] disconnected: login rejected: ")

    async def test_answer_to_a_call(self) -> None:
        await self.start()
        robot, session = await self.login()
        with self.assertLogs("deorbit", "INFO") as logs:
            for code in (200, 422):
                call = asyncio.create_task(session.call("cleaning.pause", origin="the web UI"))
                request = await robot.recv()
                await robot.send({"type": "response", "id": request["id"], "code": code, "body": {}})
                await call
            with self.assertRaises(TimeoutError):
                await session.call("cleaning.pause", timeout=0.05)
            late = await robot.recv()
            await robot.send({"type": "response", "id": late["id"], "code": 200})
            call = asyncio.create_task(session.call("cleaning.resume", origin="Home Assistant"))
            await robot.recv()
            robot.writer.transport.abort()
            with self.assertRaises(ConnectionError):
                await call
            await self.gone()
        self.assertRegex(logs.output[0], r"^INFO:deorbit.session:\[n/board1\] cleaning.pause from the web UI: 200 after \d+ ms$")
        # Anything but 200, and no answer at all, is the robot not doing what it was asked.
        self.assertRegex(logs.output[1], r"^WARNING:deorbit.session:\[n/board1\] cleaning.pause from the web UI: 422 after \d+ ms$")
        self.assertEqual(logs.output[2], "WARNING:deorbit.session:[n/board1] cleaning.pause: no answer within 0.05 s")
        self.assertEqual(logs.output[3], f"WARNING:deorbit.session:[n/board1] <- response 200 id={late['id']!r} (no such call pending)")
        self.assertCountEqual(logs.output[4:], [
            "WARNING:deorbit.session:[n/board1] cleaning.resume from Home Assistant: no answer: "
            "session closed: connection closed by robot",
            "INFO:deorbit.session:[n/board1] disconnected: connection closed by robot",
        ])

    async def test_what_the_robot_tells(self) -> None:
        await self.start()
        robot, _ = await self.login()
        with self.assertLogs("deorbit", "INFO") as logs:
            await robot.send({"type": "event", "id": "e1", "to": {"service": "robots.error_codes"},
                              "body": {"code": "pm_load_fail", "severity": "error", "created": None}})
            await robot.send({"type": "request", "id": "n1", "to": {"service": "robots.notify"},
                              "body": {"message_code": "pm_load_fail", "payload": None}})
            await robot.request("robots.link", {"user_id": "u1", "timezone": "Europe/London"})
            await robot.request("firmware.check", {"version": "1.7.0", "only_mandatory": False})
            await robot.request("logs.list_files", {"files": [{"path": "/a"}, {"path": "/b"}]})
            await robot.request("logs.update_status", {"log_id": "log-1", "state": "failed", "errors": ["x"]})
            await robot.request("maps.create", {"rank_uuid": "r1"})
            await robot.request("maps.create", {"rank_uuid": "r1"})
            await robot.send({"type": "event", "id": "e2", "to": {"service": "peer.state"}, "body": {"state": "idle"}})
            await robot.request("firmware.check", "not an object")
            await robot.request("no.such_service", {})
        self.assertEqual(logs.output, [
            # A warning whatever the robot's severity, an error being this server's own.
            "WARNING:deorbit.services:[n/board1] alert 'pm_load_fail', severity 'error'",
            "INFO:deorbit.services:[n/board1] notification 'pm_load_fail'",
            "INFO:deorbit.services:[n/board1] linked to user 'u1'",
            "INFO:deorbit.services:[n/board1] firmware check from version '1.7.0': no update offered",
            "INFO:deorbit.services:[n/board1] offers 2 log file(s) to upload: none asked for",
            "INFO:deorbit.services:[n/board1] log upload 'log-1': 'failed': ['x']",
            "INFO:deorbit.services:[n/board1] map 'r1' uploaded: saved",
            "INFO:deorbit.services:[n/board1] map 'r1' uploaded again: already saved",
            # Nothing of the state, which a robot sends at every change.
            "INFO:deorbit.services:[n/board1] firmware check from version None: no update offered",
            "WARNING:deorbit.session:[n/board1] no such service: 'no.such_service'",
        ])


class DeleteTests(ServerTestCase):
    """``Server.delete``, which is what deleting a robot in the web UI comes to."""

    NOTHING = {"robots": 0, "events": 0, "maps": 0, "names": 0, "floorplans": 0, "tracks": 0}

    def held(self, serial: str = "board1") -> dict[str, int]:
        """How many rows of a robot each table of the database file has."""
        with contextlib.closing(sqlite3.connect(self.server.config.database)) as db:
            return {
                table: db.execute(f"SELECT count(*) FROM {table} WHERE vendor = 'n' AND serial = ?", (serial,)).fetchone()[0]
                for table in self.NOTHING
            }

    async def test_connected_robot_is_dropped_and_all_of_it_deleted(self) -> None:
        keys = self.registry()
        shutil.copy(keys / "N" / "BOARD1.pem", keys / "N" / "BOARD2.pem")
        await self.start(keys=keys)
        robot, _ = await self.login()
        await robot.send({"type": "event", "id": "e1", "to": {"service": "peer.state"}, "body": {"state": "idle"}})
        await robot.send_bytes(HEARTBEAT)
        self.assertEqual((await robot.request("maps.create", {"rank_uuid": "r1"}))["code"], 201)
        self.server.store.save_name(self.ROBOT, "Rosie")
        self.server.store.save_floorplan(self.ROBOT, "r1", 1)
        self.server.store.save_track(self.ROBOT, "r1", "t1", "cleaning", "Hall", "eco", [0, 0, 1, 1])
        self.server.store.save_heartbeat(RobotId("n", "board2"))
        self.assertEqual(self.held(), {"robots": 1, "events": 2, "maps": 1, "names": 1, "floorplans": 1, "tracks": 1})
        with self.assertLogs("deorbit", "INFO") as logs:
            self.assertTrue(await self.server.delete(self.ROBOT))
        self.assertIn("[n/board1] disconnected: robot deleted", logs.output[-1])
        # The session has ended by now, so the disconnect it left in the log went with the rest.
        self.assertEqual(self.held(), self.NOTHING)
        self.assertEqual(self.server.sessions, {})
        await robot.wait_closed()
        # Its key is gone from the directory and from the server, so it is not let in again.
        self.assertEqual([path.name for path in keys.glob("*/*")], ["BOARD2.pem"])
        again = await self.connect()
        await again.send(signed_login(self.key))
        self.assertEqual(await again.recv(), {"code": 401})
        await again.wait_closed()
        self.assertEqual(self.held(), self.NOTHING)
        # The other robot has what it had, and its key.
        self.assertEqual(self.held("board2"), {**self.NOTHING, "robots": 1})
        other = await self.connect()
        await other.send(signed_login(self.key, serial="BOARD2"))
        self.assertEqual((await other.recv())["code"], 200)

    async def test_without_keys_a_deleted_robot_comes_back_as_a_new_one(self) -> None:
        await self.start(keys=None)
        robot, _ = await self.login()
        await robot.send_bytes(HEARTBEAT)
        self.assertEqual((await robot.request("firmware.check", {}))["id"], "r1")
        self.assertEqual(self.held(), {**self.NOTHING, "robots": 1, "events": 2})
        self.assertTrue(await self.server.delete(self.ROBOT))
        await robot.wait_closed()
        self.assertEqual(self.held(), self.NOTHING)
        # Nothing keeps it out, and nothing is known of it but this login.
        await self.login()
        self.assertEqual(self.held(), {**self.NOTHING, "events": 1})

    async def test_robot_that_is_not_connected(self) -> None:
        keys = self.registry()
        await self.start(keys=keys)
        self.server.store.save_heartbeat(self.ROBOT)
        self.server.store.add_event(self.ROBOT, "login")
        self.assertTrue(await self.server.delete(self.ROBOT))
        self.assertEqual(self.held(), self.NOTHING)
        self.assertEqual(list(keys.glob("*/*")), [])
        # One the server has nothing of at all is deleted as well as any.
        self.assertTrue(await self.server.delete(RobotId("n", "board2")))

    async def test_session_on_its_way_out_is_waited_for(self) -> None:
        await self.start(keys=None)
        _, session = await self.login()
        # As ``register`` leaves the session that a newer login replaced: no longer the robot's, and not ended yet.
        del self.server.sessions[self.ROBOT]
        session.close("replaced by a newer login")
        with self.assertLogs("deorbit", "INFO") as logs:
            self.assertTrue(await self.server.delete(self.ROBOT))
        # It had ended by then, so its disconnect was in the log before the log was gone through.
        self.assertIn("[n/board1] disconnected: ", logs.output[-1])
        self.assertEqual(self.held(), self.NOTHING)

    async def test_key_that_cannot_be_removed_leaves_the_robot_as_it_was(self) -> None:
        keys = self.registry()
        await self.start(keys=keys)
        robot, _ = await self.login()
        await robot.send_bytes(HEARTBEAT)
        self.assertEqual((await robot.request("firmware.check", {}))["id"], "r1")
        before = self.held()
        with mock.patch.object(Path, "unlink", side_effect=PermissionError(13, "Permission denied")):
            with self.assertRaises(PermissionError):
                await self.server.delete(self.ROBOT)
        # Still connected, still in the database, and still let in.
        self.assertEqual((await robot.request("firmware.check", {}))["id"], "r1")
        self.assertEqual(self.held(), {**before, "events": before["events"] + 1})
        self.assertEqual([path.name for path in keys.glob("*/*")], ["BOARD1.pem"])
        await self.login()


class AbilityCallTests(ServerTestCase):
    async def test_concurrent_calls_answered_out_of_order(self) -> None:
        await self.start()
        robot, session = await self.login()
        calls = [asyncio.create_task(session.call("debug.echo_body", {"n": n})) for n in range(3)]
        requests = [await robot.recv() for _ in calls]
        for request in reversed(requests):
            self.assertEqual(request["type"], "request")
            await robot.send({"type": "response", "id": request["id"], "code": 200, "body": request["body"]})
        for n, call in enumerate(calls):
            response = await call
            self.assertEqual((response["code"], response["body"]), (200, {"ability": "debug.echo_body", "n": n}))

    async def test_error_response_reaches_the_caller(self) -> None:
        await self.start()
        robot, session = await self.login()
        call = asyncio.create_task(session.call("no.such_ability"))
        request = await robot.recv()
        errors = {"errors": {"ability": ["invalid"]}}
        await robot.send({"type": "response", "id": request["id"], "code": 422, "body": errors})
        self.assertEqual((await call)["code"], 422)

    async def test_call_times_out(self) -> None:
        await self.start()
        _, session = await self.login()
        with self.assertRaises(TimeoutError):
            await session.call("cleaning.pause", timeout=0.05)

    async def test_disconnect_fails_pending_calls(self) -> None:
        await self.start()
        robot, session = await self.login()
        call = asyncio.create_task(session.call("cleaning.pause"))
        await robot.recv()
        robot.writer.transport.abort()
        with self.assertRaises(ConnectionError):
            await call
        self.assertEqual(self.server.sessions, {})

    async def test_stray_response_is_ignored(self) -> None:
        await self.start()
        robot, _ = await self.login()
        await robot.send({"type": "response", "id": "nobody-asked", "code": 200})
        self.assertEqual((await robot.request("firmware.check", {}))["id"], "r1")


class ConnectionTests(ServerTestCase):
    async def test_frames_are_not_held_back(self) -> None:
        await self.start()
        _, session = await self.login()
        sock = session._writer.get_extra_info("socket")
        self.assertTrue(sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY))

    async def test_heartbeats_while_idle(self) -> None:
        await self.start(heartbeat_interval=0.05)
        robot, _ = await self.login()
        self.assertEqual([await robot.recv_bytes(), await robot.recv_bytes()], [HEARTBEAT, HEARTBEAT])

    async def test_robot_heartbeats_keep_the_session_alive(self) -> None:
        await self.start(idle_timeout=0.3)
        robot, _ = await self.login()
        for _ in range(6):
            await asyncio.sleep(0.1)
            await robot.send_bytes(HEARTBEAT)
        self.assertEqual((await robot.request("firmware.check", {}))["id"], "r1")

    async def test_silent_robot_is_dropped(self) -> None:
        await self.start(idle_timeout=0.1)
        robot, _ = await self.login()
        await robot.wait_closed()
        self.assertEqual(self.server.sessions, {})

    async def test_silent_connection_is_dropped_before_login(self) -> None:
        await self.start(login_timeout=0.1)
        robot = await self.connect()
        await robot.wait_closed()

    async def test_graceful_close(self) -> None:
        await self.start()
        robot, _ = await self.login()
        await robot.send_bytes(CLOSE)
        self.assertEqual(await robot.reader.read(), b"")
        self.assertEqual(self.server.sessions, {})

    async def test_invalid_json_closes_the_session(self) -> None:
        await self.start()
        for payload in (b"{not json", b"\xff\xfe", b"[1, 2]"):
            with self.subTest(payload=payload):
                robot, _ = await self.login()
                await robot.send_bytes(payload)
                await robot.wait_closed()

    async def test_oversized_frame_closes_the_session(self) -> None:
        await self.start(max_frame_size=1024)
        robot, _ = await self.login()
        robot.writer.write(struct.pack(">I", 1025))
        await robot.wait_closed()

    async def test_robot_can_log_in_again(self) -> None:
        await self.start()
        robot, first = await self.login()
        robot.writer.transport.abort()
        async with asyncio.timeout(5):
            while self.server.sessions:
                await asyncio.sleep(0.01)
        _, second = await self.login()
        self.assertEqual(second.robot, first.robot)


if __name__ == "__main__":
    unittest.main()
