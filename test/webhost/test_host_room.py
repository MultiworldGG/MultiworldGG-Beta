import logging
import os
from uuid import UUID, uuid4, uuid5

from flask import url_for

import MultiServer
from WebHostLib.customserver import set_up_logging, tear_down_logging
from . import TestBase


def _cleanup_logger(room_id: UUID) -> None:
    from WebHostLib import app
    tear_down_logging(room_id)
    try:
        os.unlink(os.path.join(app.config["LOGS_FOLDER"], f"{room_id}.txt"))
    except OSError:
        pass


class TestHostFakeRoom(TestBase):
    room_id: UUID
    seed_id: UUID
    log_filename: str

    def setUp(self) -> None:
        from WebHostLib.models import db, commit, Room, Seed

        super().setUp()

        with self.client.session_transaction() as session:
            session["_id"] = uuid4()
            with self.app.app_context():
                # create an empty seed and a room from it
                seed = Seed(multidata=b"", owner=session["_id"])
                db.session.flush()
                room = Room(seed_id=seed.id, owner=session["_id"], tracker=uuid4())
                db.session.flush()
                self.room_id = room.id
                self.seed_id = seed.id
                commit()
                self.log_filename = os.path.join(self.app.config["LOGS_FOLDER"], f"{self.room_id}.txt")

    def tearDown(self) -> None:
        from sqlalchemy import select
        from WebHostLib.models import db, commit, Command, Room, Seed

        with self.app.app_context():
            room: Room = Room.get(id=self.room_id)
            if room:
                for command in db.session.scalars(
                    select(Command).where(Command.room_id == self.room_id)
                ).all():
                    db.session.delete(command)
                seed_id = room.seed_id
                db.session.delete(room)
                if seed_id:
                    seed = Seed.get(id=seed_id)
                    if seed:
                        db.session.delete(seed)
                commit()

        try:
            os.unlink(self.log_filename)
        except OSError:
            pass

    def test_display_log_missing_full(self) -> None:
        """
        Verify that we get a 200 response even if log is missing.
        This is required to not get an error for fetch.
        """
        with self.app.app_context(), self.app.test_request_context():
            response = self.client.get(url_for("display_log", room=self.room_id))
            self.assertEqual(response.status_code, 200)

    def test_display_log_missing_range(self) -> None:
        """
        Verify that a missing log returns a full (non-range) error response even when a Range was asked for.
        The 200 (not 206) status plus the "does not exist" body is what lets the JS logic differentiate
        between a partial log update and a log error message.
        """
        with self.app.app_context(), self.app.test_request_context():
            response = self.client.get(url_for("display_log", room=self.room_id), headers={
                "Range": "bytes=100-"
            })
            # A present log + Range yields 206 (see test_display_log_range); a missing log must NOT,
            # so the client treats it as an error message rather than a partial update.
            self.assertEqual(response.status_code, 200)
            self.assertNotEqual(response.status_code, 206)
            self.assertIn("does not exist", response.get_data(True))

    def test_display_log_denied(self) -> None:
        """Verify that only the owner can see the log."""
        other_client = self.app.test_client()
        with self.app.app_context(), self.app.test_request_context():
            response = other_client.get(url_for("display_log", room=self.room_id))
            self.assertEqual(response.status_code, 403)

    def test_display_log_missing_room(self) -> None:
        """Verify log for missing room gives an error as opposed to missing log for existing room."""
        missing_room_id = uuid5(uuid4(), "")  # rooms are always uuid4, so this can't exist
        other_client = self.app.test_client()
        with self.app.app_context(), self.app.test_request_context():
            response = other_client.get(url_for("display_log", room=missing_room_id))
            self.assertEqual(response.status_code, 404)

    def test_display_log_full(self) -> None:
        """Verify full log response."""
        with open(self.log_filename, "w", encoding="utf-8") as f:
            text = "x" * 200
            f.write(text)

        with self.app.app_context(), self.app.test_request_context():
            response = self.client.get(url_for("display_log", room=self.room_id))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_data(True), text)

    def test_display_log_range(self) -> None:
        """Verify that Range header in request gives a range in response."""
        with open(self.log_filename, "w", encoding="utf-8") as f:
            f.write(" " * 100)
            text = "x" * 100
            f.write(text)

        with self.app.app_context(), self.app.test_request_context():
            response = self.client.get(url_for("display_log", room=self.room_id), headers={
                "Range": "bytes=100-"
            })
            self.assertEqual(response.status_code, 206)
            self.assertEqual(response.get_data(True), text)

    def test_display_log_range_bom(self) -> None:
        """Verify that a BOM in the log file is skipped for range."""
        with open(self.log_filename, "w", encoding="utf-8-sig") as f:
            f.write(" " * 100)
            text = "x" * 100
            f.write(text)
            self.assertEqual(f.tell(), 203)  # including BOM

        with self.app.app_context(), self.app.test_request_context():
            response = self.client.get(url_for("display_log", room=self.room_id), headers={
                "Range": "bytes=100-"
            })
            self.assertEqual(response.status_code, 206)
            self.assertEqual(response.get_data(True), text)

    def test_host_room_missing(self) -> None:
        """Verify that missing room gives a 404 response."""
        missing_room_id = uuid5(uuid4(), "")  # rooms are always uuid4, so this can't exist
        with self.app.app_context(), self.app.test_request_context():
            response = self.client.get(url_for("host_room", seed=uuid4(), room=missing_room_id))
            self.assertEqual(response.status_code, 404)

    def test_host_room_own(self) -> None:
        """Verify that own room gives the full output."""
        with open(self.log_filename, "w", encoding="utf-8-sig") as f:
            text = "* should be visible *"
            f.write(text)

        with self.app.app_context(), self.app.test_request_context():
            response = self.client.get(url_for("host_room", seed=self.seed_id, room=self.room_id),
                                       headers={"User-Agent": "Mozilla/5.0"})
            response_text = response.get_data(True)
            self.assertEqual(response.status_code, 200)
            self.assertIn("href=\"/play/seed/", response_text)
            self.assertIn(text, response_text)

    def _give_seed_a_slot(self, multidata: bytes) -> None:
        from WebHostLib.models import db, commit, Seed, Slot

        with self.app.app_context():
            seed: Seed = Seed.get(id=self.seed_id)
            seed.multidata = multidata
            db.session.add(Slot(player_id=1, player_name="Player1", game="Archipelago", seed_id=self.seed_id))
            commit()

    def _slots_table(self) -> str:
        with self.app.app_context(), self.app.test_request_context():
            response = self.client.get(url_for("host_room", seed=self.seed_id, room=self.room_id))
        self.assertEqual(response.status_code, 200)
        text = response.get_data(True)
        return text[text.index('id="slots-table"'):]

    def test_host_room_shows_world_versions(self) -> None:
        import zlib
        from Utils import restricted_dumps
        self._give_seed_a_slot(bytes([3]) + zlib.compress(restricted_dumps({"world_versions": {"Archipelago": "1.2.3"}})))
        self.assertIn("1.2.3", self._slots_table())

    def test_host_room_survives_unreadable_multidata(self) -> None:
        """test/hosting destroys a seed's multidata to check the room refuses to start."""
        self._give_seed_a_slot(bytes([0]))
        self.assertIn("Unknown", self._slots_table())

    def test_host_room_other(self) -> None:
        """Verify that non-own room gives the reduced output."""
        from WebHostLib.models import db, commit, Room

        with self.app.app_context():
            room: Room = Room.get(id=self.room_id)
            room.last_port = 12345
            commit()

        with open(self.log_filename, "w", encoding="utf-8-sig") as f:
            text = "* should not be visible *"
            f.write(text)

        other_client = self.app.test_client()
        with self.app.app_context(), self.app.test_request_context():
            response = other_client.get(url_for("host_room", seed=self.seed_id, room=self.room_id))
            response_text = response.get_data(True)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("href=\"/play/seed/", response_text)
            self.assertNotIn(text, response_text)
            self.assertIn("/connect ", response_text)
            self.assertIn(":12345", response_text)

    def test_host_room_own_post(self) -> None:
        """Verify command from owner gets queued for the server and response is redirect."""
        from sqlalchemy import select
        from WebHostLib.models import db, Command

        with self.app.app_context(), self.app.test_request_context():
            response = self.client.post(url_for("host_room", seed=self.seed_id, room=self.room_id), data={
                "cmd": "/help"
            })
            self.assertEqual(response.status_code, 302, response.text)

        with self.app.app_context():
            commands = db.session.scalars(
                select(Command).where(Command.room_id == self.room_id)
            ).all()
            self.assertIn("/help", (command.commandtext for command in commands))

    def test_host_room_post_keeps_quoted_names(self) -> None:
        """A quoted slot name survives both form encodings the room page can send and
        reaches the room's command processor as one argument."""
        from sqlalchemy import select
        from WebHostLib.customserver import DBCommandProcessor
        from WebHostLib.models import db, Command
        from test.programs.test_process_client_cmd import build_context, run_sync

        lines = ['/release "Player One"', "/release \u201cPlayer One\u201d", "/send \"Player One\" Link's Bow"]
        with self.app.app_context(), self.app.test_request_context():
            url = url_for("host_room", seed=self.seed_id, room=self.room_id)
            for line in lines:
                self.assertEqual(self.client.post(url, data={"cmd": line}).status_code, 302)
                self.assertEqual(self.client.post(url, data={"cmd": line},
                                                  content_type="multipart/form-data").status_code, 302)

        with self.app.app_context():
            stored = [command.commandtext for command in db.session.scalars(
                select(Command).where(Command.room_id == self.room_id)).all()]
        self.assertEqual(sorted(stored), sorted(lines * 2))

        ctx = build_context()
        ctx.player_names = {(0, 1): "Player One", (0, 2): "Player Two"}
        ctx.player_name_lookup = {"Player One": (0, 1), "Player Two": (0, 2)}
        ctx.release_mode = "enabled"
        ctx.logger = logging.getLogger("test-host-room")
        proc = DBCommandProcessor(ctx)
        for line in stored:
            ctx.received_items = {}
            ctx.location_checks.clear()
            with self.subTest(line=line):
                self.assertTrue(run_sync(lambda: proc(line)), line)
                received = {slot: [i.item for i in MultiServer.get_received_items(ctx, 0, slot, False)]
                            for slot in (1, 2)}
                if line.startswith("/release"):
                    self.assertEqual(received, {1: [], 2: [101]})  # slot 2's Shield; own-world finds are not received
                else:
                    self.assertEqual(received, {1: [103], 2: []})

    def test_host_room_other_post(self) -> None:
        """Verify command from non-owner does not get queued for the server."""
        from sqlalchemy import select
        from WebHostLib.models import db, Command

        other_client = self.app.test_client()
        with self.app.app_context(), self.app.test_request_context():
            response = other_client.post(url_for("host_room", seed=self.seed_id, room=self.room_id), data={
                "cmd": "/help"
            })
            self.assertLess(response.status_code, 500)

        with self.app.app_context():
            commands = db.session.scalars(
                select(Command).where(Command.room_id == self.room_id)
            ).all()
            self.assertNotIn("/help", (command.commandtext for command in commands))

    def test_logger_teardown(self) -> None:
        """Verify that room loggers are removed from the global logging manager."""
        from WebHostLib.customserver import tear_down_logging
        room_id = uuid4()
        self.addCleanup(_cleanup_logger, room_id)
        set_up_logging(room_id)
        self.assertIn(f"RoomLogger {room_id}", logging.Logger.manager.loggerDict)
        tear_down_logging(room_id)
        self.assertNotIn(f"RoomLogger {room_id}", logging.Logger.manager.loggerDict)

    def test_handler_teardown(self) -> None:
        """Verify that handlers for room loggers are closed by tear_down_logging."""
        from WebHostLib.customserver import tear_down_logging
        room_id = uuid4()
        self.addCleanup(_cleanup_logger, room_id)
        logger = set_up_logging(room_id)
        handlers = logger.handlers[:]
        self.assertGreater(len(handlers), 0)

        tear_down_logging(room_id)
        for handler in handlers:
            if isinstance(handler, logging.FileHandler):
                self.assertTrue(handler.stream is None or handler.stream.closed)


class TestDownloadRoomMultidata(TestBase):
    def setUp(self) -> None:
        import pickle
        import zlib
        from WebHostLib.models import db, commit, GameDataPackage, Room, Seed

        super().setUp()
        self.owner = uuid4()
        self.stranger = uuid4()
        self.checksum = "dl-test-checksum"
        self.package = {"item_name_to_id": {"Item": 1}, "location_name_to_id": {"Loc": 2}}
        multidata = {"datapackage": {"Game": {"checksum": self.checksum}}, "marker": "placements"}
        with self.app.app_context():
            if GameDataPackage.get(checksum=self.checksum) is None:
                db.session.add(GameDataPackage(checksum=self.checksum, data=pickle.dumps(self.package)))
            seed = Seed(multidata=bytes([3]) + zlib.compress(pickle.dumps(multidata)), owner=self.owner)
            db.session.flush()
            room = Room(seed_id=seed.id, owner=self.owner, tracker=uuid4())
            db.session.flush()
            self.room_id, self.seed_id = room.id, seed.id
            commit()

    def tearDown(self) -> None:
        from sqlalchemy import delete
        from WebHostLib.models import db, commit, GameDataPackage, Room, RoomCoOwner, Seed

        with self.app.app_context():
            db.session.execute(delete(RoomCoOwner).where(RoomCoOwner.room_id == self.room_id))
            db.session.execute(delete(Room).where(Room.id == self.room_id))
            db.session.execute(delete(Seed).where(Seed.id == self.seed_id))
            db.session.execute(delete(GameDataPackage).where(GameDataPackage.checksum == self.checksum))
            commit()

    def _client_as(self, session_id: UUID):
        client = self.app.test_client()
        with client.session_transaction() as session:
            session["_id"] = session_id
        return client

    def _url(self, room_id: UUID) -> str:
        with self.app.test_request_context():
            return url_for("download_room_multidata", room_id=room_id)

    def test_owner_gets_multidata_with_restored_datapackage(self) -> None:
        import pickle
        import zlib

        response = self._client_as(self.owner).get(self._url(self.room_id))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "private, no-store")
        self.assertIn(".archipelago", response.headers["Content-Disposition"])
        data = response.get_data()
        multidata = MultiServer.Context.decompress(data)
        self.assertEqual(multidata["marker"], "placements")
        self.assertEqual(multidata["datapackage"]["Game"], self.package)
        self.assertEqual(data[0], 3)
        self.assertEqual(pickle.loads(zlib.decompress(data[1:])), multidata)

    def test_co_owner_allowed(self) -> None:
        from WebHostLib.models import db, commit, RoomCoOwner

        with self.app.app_context():
            db.session.add(RoomCoOwner(room_id=self.room_id, session_id=self.stranger, granted_by=self.owner))
            commit()
        self.assertEqual(self._client_as(self.stranger).get(self._url(self.room_id)).status_code, 200)

    def test_non_owner_refused(self) -> None:
        self.assertEqual(self._client_as(self.stranger).get(self._url(self.room_id)).status_code, 403)

    def test_anonymous_refused(self) -> None:
        self.assertEqual(self.app.test_client().get(self._url(self.room_id)).status_code, 403)

    def test_room_from_foreign_seed_refused(self) -> None:
        """A room created from someone else's shared seed link must not expose that seed's multidata."""
        from WebHostLib.models import db, commit, Room

        with self.app.app_context():
            room = Room(seed_id=self.seed_id, owner=self.stranger, tracker=uuid4())
            db.session.flush()
            foreign_room_id = room.id
            commit()
        try:
            self.assertEqual(self._client_as(self.stranger).get(self._url(foreign_room_id)).status_code, 403)
        finally:
            from sqlalchemy import delete
            with self.app.app_context():
                db.session.execute(delete(Room).where(Room.id == foreign_room_id))
                commit()

    def test_missing_room(self) -> None:
        missing = uuid5(uuid4(), "")
        self.assertEqual(self._client_as(self.owner).get(self._url(missing)).status_code, 404)

    def test_unavailable_datapackage(self) -> None:
        from sqlalchemy import delete
        from WebHostLib.models import db, commit, GameDataPackage

        with self.app.app_context():
            db.session.execute(delete(GameDataPackage).where(GameDataPackage.checksum == self.checksum))
            commit()
        self.assertEqual(self._client_as(self.owner).get(self._url(self.room_id)).status_code, 409)


class TestSaveDeletedRoom(TestBase):
    def test_save_without_room_stops_saving_and_exits(self) -> None:
        from unittest.mock import MagicMock
        from WebHostLib.customserver import WebHostContext

        ctx = MagicMock(spec=["room_id", "saving", "logger", "main_loop", "exit_event"])
        ctx.room_id = uuid4()
        ctx.saving = True
        with self.app.app_context():
            from WebHostLib.models import db
            previous = WebHostContext._db_engine
            WebHostContext._db_engine = db.engine
            try:
                self.assertTrue(WebHostContext._save(ctx))
                self.assertTrue(WebHostContext._save(ctx, True))
            finally:
                WebHostContext._db_engine = previous
        self.assertFalse(ctx.saving)
        ctx.main_loop.call_soon_threadsafe.assert_called_once_with(ctx.exit_event.set)
        ctx.logger.warning.assert_called_once()
